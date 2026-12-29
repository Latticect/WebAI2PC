"""Opt-in External Local Stdio MCP Aggregation Pack (`cosmos_mcp.packs.mcp_hub`).

Pure Python >=3.10 standard library implementation (`pack_id="mcp_hub"`, tool `mcp_hub`):
1. Reads host-owned local server definitions from `<state_root>/config/mcp_servers.json`
   (or `COSMOS_MCP_HUB_CONFIG`, with fallback to `service.json["mcp_servers"]`). Remote AI callers
   cannot supply arbitrary `command`/`args`.
2. Implements a thread-safe JSON-RPC 2.0 stdio transport supporting both newline-delimited JSON
   frames and `Content-Length` framing, with bounded stderr capture, MCP `initialize` handshake,
   paginated `tools/list`, and `tools/call`.
3. Windows child processes launch windowless (`CREATE_NO_WINDOW`) inside a kill-on-close Job Object
   and are strictly terminated on `disconnect`, `shutdown`, or `atexit`.
4. Secret hygiene: `${ENV_VAR}` placeholders are expanded ONLY in the child process environment;
   `env` values are never returned in any response (`env_keys` only), and tool outputs pass through
   `guard.redact_sensitive_output(...)` and `max_output_chars` truncation.
"""
from __future__ import annotations

import atexit
from collections import deque
import contextlib
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Sequence, Tuple, Union

from cosmos_mcp.core.contracts import PackPlugin, SafetyBand, ToolSpec
from cosmos_mcp.core.guard import (
    DEFAULT_GUARD,
    WorkspaceGuard,
    get_active_session_confinement,
)
from cosmos_mcp.core.proc import (
    OwnedJobHandle,
    assign_win32_job_kill_on_close,
    get_process_create_token,
    terminate_verified_pid_tree,
    win32_no_window_flags,
)
from cosmos_mcp.core.sys_inspect import _which_system_path
from cosmos_mcp.packs.browser import (
    build_single_pack_tool_tuple,
    resolve_pack_effective_prefix,
    resolve_pack_effective_state_root,
)

MCP_HUB_ACTIONS: Tuple[str, ...] = (
    "list_servers",
    "search",
    "call",
    "reconnect",
    "disconnect",
)

MCP_HUB_INPUT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": list(MCP_HUB_ACTIONS),
            "default": "list_servers",
            "description": "list_servers|search|call|reconnect|disconnect",
        },
        "server": {
            "type": "string",
            "default": "",
            "description": "Target configured MCP server name (optional for search/reconnect/disconnect; required for call)",
        },
        "tool": {
            "type": "string",
            "default": "",
            "description": "Target tool name on the external MCP server for action='call'",
        },
        "arguments": {
            "type": "object",
            "default": {},
            "description": "JSON arguments object passed to tools/call for action='call'",
        },
        "query": {
            "type": "string",
            "default": "",
            "description": "Case-insensitive keyword filter for action='search' (matches server, tool, description, parameter names)",
        },
        "include_tools": {
            "type": "boolean",
            "default": False,
            "description": "Include cached tool names for connected servers in action='list_servers'",
        },
        "limit": {
            "type": "integer",
            "default": 30,
            "description": "Max tools returned for action='search' (1..100, default 30)",
        },
        "timeout_seconds": {
            "type": "number",
            "default": 30.0,
            "description": "Per-call timeout in seconds (1..120, default 30)",
        },
        "max_output_chars": {
            "type": "integer",
            "default": 24000,
            "description": "Max output text characters for action='call' (1000..100000, default 24000)",
        },
        "caller": {
            "type": "string",
            "default": "",
            "description": "Optional caller identifier",
        },
    },
    "required": [],
}

_ENV_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_MAX_STDERR_LINES: int = 40
_MAX_TOOL_PAGES: int = 10
_MAX_TOOLS_PER_SERVER: int = 500
_DEFAULT_HANDSHAKE_TIMEOUT: float = 15.0


@dataclass(frozen=True)
class McpServerConfig:
    name: str
    command: str
    args: Tuple[str, ...] = ()
    env: Dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    enabled: bool = True
    timeout_seconds: float = 30.0
    description: str = ""


def _redact_text(guard: Optional[Any], text: str) -> str:
    if not text or guard is None:
        return text
    fn = getattr(guard, "redact_sensitive_output", None)
    if callable(fn):
        with contextlib.suppress(Exception):
            return str(fn(text))
    return text


def _expand_env_placeholders(raw_val: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        return os.environ.get(match.group(1), "")

    return _ENV_PLACEHOLDER_RE.sub(_repl, str(raw_val or ""))


def _scrub_env_secrets(text: str, env_map: Optional[Dict[str, str]]) -> str:
    """Replace any expanded literal env values (len >= 6) appearing in error/stderr text."""
    out = str(text or "")
    if not out or not env_map:
        return out
    for raw_v in env_map.values():
        expanded = _expand_env_placeholders(raw_v)
        if len(expanded) >= 6 and expanded in out:
            out = out.replace(expanded, "[REDACTED_MCP_ENV]")
    return out


def _compact_input_schema(schema: Any, guard: Optional[Any], max_chars: int = 2000) -> Dict[str, Any]:
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    try:
        raw_s = json.dumps(schema, ensure_ascii=False, default=str)
    except Exception:
        return {"type": "object", "properties": {}, "_schema_compacted": True}
    if len(raw_s) <= max_chars:
        return schema
    props_out: Dict[str, Any] = {}
    raw_props = schema.get("properties")
    if isinstance(raw_props, dict):
        for pk, pv in raw_props.items():
            if not isinstance(pv, dict):
                props_out[str(pk)] = {"type": "any"}
                continue
            item_s: Dict[str, Any] = {"type": pv.get("type", "any")}
            if pv.get("description"):
                item_s["description"] = _redact_text(guard, str(pv["description"]))[:120]
            props_out[str(pk)] = item_s
    return {
        "type": schema.get("type", "object"),
        "required": list(schema.get("required") or []) if isinstance(schema.get("required"), list) else [],
        "properties": props_out,
        "_schema_compacted": True,
    }


def _resolve_command_path(command: str) -> Optional[str]:
    clean = str(command or "").strip()
    if not clean:
        return None
    if os.path.isabs(clean):
        p = Path(clean)
        return str(p) if p.is_file() else None
    if "/" in clean or "\\" in clean:
        return None
    return _which_system_path(clean)


def resolve_mcp_hub_config_path(state_root: Path, explicit_config_path: Optional[Path] = None) -> Path:
    if explicit_config_path is not None:
        return Path(explicit_config_path).expanduser().resolve()
    env_p = str(os.environ.get("COSMOS_MCP_HUB_CONFIG") or "").strip()
    if env_p:
        return Path(env_p).expanduser().resolve()
    return (Path(state_root).resolve() / "config" / "mcp_servers.json").resolve()


def _parse_server_entries(raw_map: Any) -> Dict[str, McpServerConfig]:
    out: Dict[str, McpServerConfig] = {}
    if not isinstance(raw_map, dict):
        return out
    for raw_name, raw_cfg in raw_map.items():
        name = str(raw_name or "").strip()
        if not name or not isinstance(raw_cfg, dict):
            continue
        cmd = str(raw_cfg.get("command") or "").strip()
        if not cmd:
            continue
        raw_args = raw_cfg.get("args")
        args_tup = tuple(str(a) for a in raw_args) if isinstance(raw_args, (list, tuple)) else ()
        raw_env = raw_cfg.get("env")
        env_map: Dict[str, str] = {}
        if isinstance(raw_env, dict):
            for ek, ev in raw_env.items():
                k_s = str(ek or "").strip()
                if k_s:
                    env_map[k_s] = str(ev if ev is not None else "")
        raw_cwd = str(raw_cfg.get("cwd") or "").strip()
        raw_enabled = raw_cfg.get("enabled", True)
        if isinstance(raw_enabled, bool):
            enabled = raw_enabled
        else:
            enabled = str(raw_enabled).strip().lower() not in ("0", "false", "no", "off")
        try:
            t_sec = float(raw_cfg.get("timeout_seconds") or 30.0)
        except (TypeError, ValueError):
            t_sec = 30.0
        t_sec = max(1.0, min(120.0, t_sec))
        desc = str(raw_cfg.get("description") or "").strip()[:300]
        out[name] = McpServerConfig(
            name=name,
            command=cmd,
            args=args_tup,
            env=env_map,
            cwd=raw_cwd,
            enabled=enabled,
            timeout_seconds=t_sec,
            description=desc,
        )
    return out


def load_mcp_server_configs(
    state_root: Path,
    explicit_config_path: Optional[Path] = None,
) -> Tuple[Path, Dict[str, McpServerConfig], Optional[str]]:
    cfg_path = resolve_mcp_hub_config_path(state_root, explicit_config_path)
    if cfg_path.is_file():
        try:
            doc = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            return cfg_path, {}, f"Failed to parse MCP hub config `{cfg_path.name}`: {exc}"
        if not isinstance(doc, dict):
            return cfg_path, {}, f"Invalid MCP hub config `{cfg_path.name}`: top-level JSON must be an object."
        raw_map = doc.get("mcpServers")
        if not isinstance(raw_map, dict):
            raw_map = doc.get("mcp_servers")
        if not isinstance(raw_map, dict):
            raw_map = doc.get("servers")
        return cfg_path, _parse_server_entries(raw_map), None

    svc_path = Path(state_root).resolve() / "config" / "service.json"
    if explicit_config_path is None and not os.environ.get("COSMOS_MCP_HUB_CONFIG") and svc_path.is_file():
        with contextlib.suppress(Exception):
            svc_doc = json.loads(svc_path.read_text(encoding="utf-8-sig"))
            if isinstance(svc_doc, dict) and isinstance(svc_doc.get("mcp_servers"), dict):
                return svc_path, _parse_server_entries(svc_doc["mcp_servers"]), None

    return cfg_path, {}, None


class McpStdioClient:
    """Thread-safe pure-stdlib JSON-RPC 2.0 client over a local stdio MCP server subprocess."""

    def __init__(self, config: McpServerConfig) -> None:
        self.config = config
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._create_token: Optional[Any] = None
        self._job_handle: Optional[OwnedJobHandle] = None
        self._stdout_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._next_id: int = 1
        self._pending: Dict[int, Tuple[threading.Event, List[Any], List[BaseException]]] = {}
        self._stderr_tail: Deque[str] = deque(maxlen=_MAX_STDERR_LINES)
        self._connected: bool = False
        self._closed: bool = False
        self.tools: List[Dict[str, Any]] = []
        self.server_info: Dict[str, Any] = {}
        self.last_error: str = ""

    @property
    def pid(self) -> int:
        if self._proc is None:
            return 0
        return int(self._proc.pid or 0)

    def is_alive(self) -> bool:
        return bool(self._connected and not self._closed and self._proc is not None and self._proc.poll() is None)

    def stderr_excerpt(self, max_lines: int = 6) -> str:
        with self._state_lock:
            lines = list(self._stderr_tail)[-max(1, max_lines) :]
        return "\n".join(lines)[:600]

    def _send_json_raw(self, payload: Dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise ConnectionError(f"MCP server `{self.config.name}` stdin is not open.")
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            proc.stdin.write(raw)
            proc.stdin.flush()

    def _fail_all_pending(self, exc: BaseException) -> None:
        with self._state_lock:
            items = list(self._pending.values())
            self._pending.clear()
        for ev, _out, err_box in items:
            err_box.append(exc)
            ev.set()

    def _handle_incoming_message(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        if "method" in msg and "id" in msg and msg.get("id") is not None:
            # Server-initiated request (e.g. ping)
            if str(msg.get("method") or "") == "ping":
                with contextlib.suppress(Exception):
                    self._send_json_raw({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
            else:
                with contextlib.suppress(Exception):
                    self._send_json_raw(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {"code": -32601, "message": "Method not supported by mcp_hub client"},
                        }
                    )
            return
        if "id" not in msg or msg.get("id") is None:
            return
        try:
            rpc_id = int(msg["id"])
        except (TypeError, ValueError):
            return
        with self._state_lock:
            waiter = self._pending.pop(rpc_id, None)
        if waiter is None:
            return
        ev, out_box, err_box = waiter
        if "error" in msg and msg["error"] is not None:
            err_obj = msg["error"]
            err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
            err_box.append(RuntimeError(f"MCP RPC error from `{self.config.name}`: {err_msg}"))
        else:
            out_box.append(msg.get("result"))
        ev.set()

    def _stdout_reader(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        stream = proc.stdout
        try:
            while not self._closed:
                line = stream.readline()
                if not line:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                low = stripped.lower()
                if low.startswith(b"content-length:"):
                    try:
                        length = int(stripped.split(b":", 1)[1].strip())
                    except ValueError:
                        continue
                    while True:
                        hdr = stream.readline()
                        if not hdr or hdr in (b"\r\n", b"\n"):
                            break
                    if length <= 0 or length > 32 * 1024 * 1024:
                        continue
                    body = stream.read(length)
                    if not body:
                        break
                    try:
                        msg = json.loads(body.decode("utf-8", errors="replace"))
                    except ValueError:
                        continue
                    self._handle_incoming_message(msg)
                    continue
                if not stripped.startswith(b"{"):
                    continue
                try:
                    msg = json.loads(stripped.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                self._handle_incoming_message(msg)
        except Exception as exc:
            self._fail_all_pending(ConnectionError(f"MCP server `{self.config.name}` stdout error: {exc}"))
        finally:
            self._connected = False
            self._fail_all_pending(ConnectionError(f"MCP server `{self.config.name}` disconnected."))

    def _stderr_reader(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while not self._closed:
                line = proc.stderr.readline()
                if not line:
                    break
                txt = line.decode("utf-8", errors="replace").strip()
                if txt:
                    with self._state_lock:
                        self._stderr_tail.append(txt[:400])
        except Exception:
            return

    def connect(self, timeout: float = _DEFAULT_HANDSHAKE_TIMEOUT) -> None:
        if self.is_alive():
            return
        self.close()
        self._closed = False
        self.last_error = ""
        resolved_cmd = _resolve_command_path(self.config.command)
        if not resolved_cmd:
            self.last_error = f"Executable not found on system PATH: `{self.config.command}`"
            raise FileNotFoundError(self.last_error)

        cwd_val: Optional[str] = None
        if self.config.cwd:
            cwd_p = Path(self.config.cwd).expanduser()
            if not cwd_p.is_dir():
                self.last_error = f"Configured cwd does not exist: `{self.config.cwd}`"
                raise FileNotFoundError(self.last_error)
            cwd_val = str(cwd_p.resolve())

        child_env = os.environ.copy()
        for k, v in self.config.env.items():
            child_env[k] = _expand_env_placeholders(v)

        popen_kwargs: Dict[str, Any] = {}
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = win32_no_window_flags(new_process_group=True)
        else:
            popen_kwargs["start_new_session"] = True

        try:
            proc = subprocess.Popen(
                [resolved_cmd, *self.config.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd_val,
                env=child_env,
                **popen_kwargs,
            )
        except OSError as exc:
            self.last_error = f"Failed to spawn MCP server `{self.config.name}`: {exc}"
            raise

        self._proc = proc
        self._create_token = get_process_create_token(proc.pid)
        self._job_handle = OwnedJobHandle(assign_win32_job_kill_on_close(proc.pid))
        self._stdout_thread = threading.Thread(
            target=self._stdout_reader,
            name=f"mcphub-out-{self.config.name}",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._stderr_reader,
            name=f"mcphub-err-{self.config.name}",
            daemon=True,
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

        try:
            eff_t = max(2.0, min(60.0, float(timeout)))
            init_res = self.request(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "cosmos-mcp-hub", "version": "1.3.4"},
                },
                timeout=eff_t,
            )
            if isinstance(init_res, dict):
                self.server_info = dict(init_res.get("serverInfo") or {})
            self.notify("notifications/initialized", {})
            self._connected = True
            self.refresh_tools(timeout=eff_t)
        except Exception as exc:
            err_tail = self.stderr_excerpt()
            raw_err = f"{exc}" + (f" | stderr: {err_tail}" if err_tail else "")
            self.last_error = _scrub_env_secrets(raw_err, self.config.env)
            self.close()
            raise RuntimeError(self.last_error) from exc

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        self._send_json_raw({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 30.0) -> Any:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            raise ConnectionError(f"MCP server `{self.config.name}` is not running.")
        ev = threading.Event()
        out_box: List[Any] = []
        err_box: List[BaseException] = []
        with self._state_lock:
            rpc_id = self._next_id
            self._next_id += 1
            self._pending[rpc_id] = (ev, out_box, err_box)
        try:
            self._send_json_raw({"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params or {}})
        except Exception:
            with self._state_lock:
                self._pending.pop(rpc_id, None)
            raise
        if not ev.wait(timeout=max(0.5, float(timeout))):
            with self._state_lock:
                self._pending.pop(rpc_id, None)
            raise TimeoutError(f"MCP server `{self.config.name}` RPC `{method}` timed out after {timeout:.1f}s")
        if err_box:
            raise err_box[0]
        return out_box[0] if out_box else None

    def refresh_tools(self, timeout: float = 15.0) -> List[Dict[str, Any]]:
        collected: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        for _ in range(_MAX_TOOL_PAGES):
            params: Dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            res = self.request("tools/list", params, timeout=timeout)
            if not isinstance(res, dict):
                break
            page_tools = res.get("tools") or []
            if isinstance(page_tools, list):
                for item in page_tools:
                    if not isinstance(item, dict) or not item.get("name"):
                        continue
                    collected.append(
                        {
                            "name": str(item["name"]),
                            "description": str(item.get("description") or ""),
                            "inputSchema": item.get("inputSchema") if isinstance(item.get("inputSchema"), dict) else {"type": "object", "properties": {}},
                        }
                    )
                    if len(collected) >= _MAX_TOOLS_PER_SERVER:
                        break
            if len(collected) >= _MAX_TOOLS_PER_SERVER:
                break
            nxt = res.get("nextCursor")
            if not nxt:
                break
            cursor = str(nxt)
        self.tools = collected
        return collected

    def call_tool(self, tool_name: str, arguments: Dict[str, Any], timeout: float = 30.0) -> Any:
        return self.request(
            "tools/call",
            {"name": tool_name, "arguments": arguments if isinstance(arguments, dict) else {}},
            timeout=timeout,
        )

    def close(self) -> None:
        self._closed = True
        self._connected = False
        self._fail_all_pending(ConnectionError(f"MCP server `{self.config.name}` closed."))
        proc = self._proc
        self._proc = None
        if proc is not None:
            if proc.stdin is not None:
                with contextlib.suppress(Exception):
                    proc.stdin.close()
            if proc.poll() is None:
                terminate_verified_pid_tree(
                    proc.pid,
                    self._create_token,
                    job_handle=self._job_handle,
                )
                with contextlib.suppress(Exception):
                    proc.wait(timeout=2.0)
            if proc.stdout is not None:
                with contextlib.suppress(Exception):
                    proc.stdout.close()
            if proc.stderr is not None:
                with contextlib.suppress(Exception):
                    proc.stderr.close()
        if self._job_handle is not None:
            with contextlib.suppress(Exception):
                self._job_handle.close()
            self._job_handle = None
        if self._stdout_thread is not None and self._stdout_thread is not threading.current_thread():
            self._stdout_thread.join(timeout=1.5)
        if self._stderr_thread is not None and self._stderr_thread is not threading.current_thread():
            self._stderr_thread.join(timeout=1.5)
        self._stdout_thread = None
        self._stderr_thread = None


_GLOBAL_HUB_CLIENTS_LOCK = threading.Lock()
_GLOBAL_HUB_CLIENTS: Dict[Tuple[str, str], McpStdioClient] = {}
_GLOBAL_CONNECT_LOCKS: Dict[Tuple[str, str], threading.Lock] = {}


def _get_connect_lock(key: Tuple[str, str]) -> threading.Lock:
    with _GLOBAL_HUB_CLIENTS_LOCK:
        lk = _GLOBAL_CONNECT_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _GLOBAL_CONNECT_LOCKS[key] = lk
        return lk


def close_all_mcp_hub_sessions(state_root_filter: Optional[str] = None) -> List[str]:
    norm_filter = os.path.normcase(str(Path(state_root_filter).resolve())) if state_root_filter else ""
    to_close: List[Tuple[str, McpStdioClient]] = []
    with _GLOBAL_HUB_CLIENTS_LOCK:
        for key in list(_GLOBAL_HUB_CLIENTS.keys()):
            if not norm_filter or key[0] == norm_filter:
                to_close.append((key[1], _GLOBAL_HUB_CLIENTS.pop(key)))
    closed_names: List[str] = []
    for sname, client in to_close:
        with contextlib.suppress(Exception):
            client.close()
        closed_names.append(sname)
    return closed_names


atexit.register(close_all_mcp_hub_sessions)


def _extract_call_content(raw_result: Any, guard: Optional[Any], max_chars: int) -> Tuple[str, List[Dict[str, Any]], bool]:
    chunks: List[str] = []
    meta_blocks: List[Dict[str, Any]] = []
    if isinstance(raw_result, dict):
        content = raw_result.get("content")
        if isinstance(content, list):
            for blk in content:
                if not isinstance(blk, dict):
                    chunks.append(str(blk))
                    continue
                btype = str(blk.get("type") or "text")
                if btype == "text":
                    txt = _redact_text(guard, str(blk.get("text") or ""))
                    chunks.append(txt)
                    meta_blocks.append({"type": "text", "length": len(txt)})
                elif btype == "image":
                    mime = str(blk.get("mimeType") or "image/png")
                    data_len = len(str(blk.get("data") or ""))
                    summary = f"[image omitted: mime={mime}, b64_len={data_len}]"
                    chunks.append(summary)
                    meta_blocks.append({"type": "image", "mime": mime, "b64_len": data_len})
                elif btype == "resource":
                    res_obj = blk.get("resource") or {}
                    if isinstance(res_obj, dict):
                        if res_obj.get("text") is not None:
                            txt_r = _redact_text(guard, str(res_obj.get("text") or ""))
                            chunks.append(txt_r)
                        elif res_obj.get("uri"):
                            chunks.append(f"[resource: {_redact_text(guard, str(res_obj['uri']))}]")
                    meta_blocks.append({"type": "resource"})
                else:
                    raw_s = _redact_text(guard, json.dumps(blk, ensure_ascii=False, default=str))
                    chunks.append(raw_s)
                    meta_blocks.append({"type": btype})
        elif raw_result.get("structuredContent") is not None:
            chunks.append(_redact_text(guard, json.dumps(raw_result["structuredContent"], ensure_ascii=False, default=str)))
        else:
            chunks.append(_redact_text(guard, json.dumps(raw_result, ensure_ascii=False, default=str)))
    elif raw_result is not None:
        chunks.append(_redact_text(guard, str(raw_result)))

    combined = "\n".join(c for c in chunks if c)
    truncated = len(combined) > max_chars
    if truncated:
        combined = combined[:max_chars] + f"\n...[truncated at {max_chars} chars]"
    return combined, meta_blocks, truncated


class McpHubPackPlugin:
    """Layer 1 `PackPlugin` exposing `mcp_hub` (`pack_id='mcp_hub'`)."""

    pack_id: str = "mcp_hub"

    def __init__(
        self,
        *,
        guard: Optional[WorkspaceGuard] = None,
        proc_manager: Optional[Any] = None,
        state_root: Optional[Union[str, Path]] = None,
        policy: Optional[Any] = None,
        prefix: str = "",
        config_path: Optional[Union[str, Path]] = None,
    ) -> None:
        self.guard = guard or DEFAULT_GUARD
        self.proc_manager = proc_manager
        self._explicit_state_root = Path(state_root).resolve() if state_root else None
        self.policy = policy
        self._explicit_prefix = str(prefix or "").strip()
        self._explicit_config_path = Path(config_path).resolve() if config_path else None

    def _effective_state_root(self) -> Path:
        return resolve_pack_effective_state_root(self._explicit_state_root, self.policy, self.guard)

    def _effective_prefix(self) -> str:
        return resolve_pack_effective_prefix(self._explicit_prefix, self.policy, self.guard)

    def _client_key(self, state_root: Path, server_name: str) -> Tuple[str, str]:
        return (os.path.normcase(str(state_root.resolve())), server_name)

    def _get_existing_client(self, state_root: Path, server_name: str) -> Optional[McpStdioClient]:
        with _GLOBAL_HUB_CLIENTS_LOCK:
            return _GLOBAL_HUB_CLIENTS.get(self._client_key(state_root, server_name))

    def _ensure_connected_client(
        self,
        state_root: Path,
        cfg: McpServerConfig,
        *,
        timeout: float = _DEFAULT_HANDSHAKE_TIMEOUT,
    ) -> McpStdioClient:
        key = self._client_key(state_root, cfg.name)
        conn_lock = _get_connect_lock(key)
        with conn_lock:
            with _GLOBAL_HUB_CLIENTS_LOCK:
                client = _GLOBAL_HUB_CLIENTS.get(key)
                if client is not None and client.config == cfg and client.is_alive():
                    return client
                if client is not None:
                    _GLOBAL_HUB_CLIENTS.pop(key, None)
            if client is not None:
                client.close()
            new_client = McpStdioClient(cfg)
            with _GLOBAL_HUB_CLIENTS_LOCK:
                _GLOBAL_HUB_CLIENTS[key] = new_client
            new_client.connect(timeout=min(timeout, cfg.timeout_seconds))
            return new_client

    def _summarize_server(
        self,
        state_root: Path,
        cfg: McpServerConfig,
        *,
        include_tools: bool = False,
    ) -> Dict[str, Any]:
        client = self._get_existing_client(state_root, cfg.name)
        alive = bool(client is not None and client.is_alive())
        item: Dict[str, Any] = {
            "name": cfg.name,
            "enabled": cfg.enabled,
            "connected": alive,
            "pid": client.pid if (client is not None and alive) else 0,
            "tool_count": len(client.tools) if (client is not None and alive) else 0,
            "description": cfg.description,
            "command": Path(cfg.command).name if os.path.isabs(cfg.command) else cfg.command,
            "env_keys": sorted(cfg.env.keys()),
            "last_error": _redact_text(self.guard, _scrub_env_secrets(client.last_error, cfg.env)) if (client is not None and client.last_error) else "",
        }
        if include_tools and client is not None and alive:
            item["tools"] = [t["name"] for t in client.tools]
        return item

    def mcp_hub(
        self,
        action: str = "list_servers",
        server: str = "",
        tool: str = "",
        arguments: Optional[Dict[str, Any]] = None,
        query: str = "",
        include_tools: bool = False,
        limit: int = 30,
        timeout_seconds: Optional[float] = None,
        max_output_chars: int = 24000,
        caller: str = "",
    ) -> Dict[str, Any]:
        _ = caller
        eff_prefix = self._effective_prefix()
        act = (action or "list_servers").strip().lower()
        sess_conf = get_active_session_confinement()
        if (
            sess_conf is not None
            and str(sess_conf.get("lock_mode") or "").strip().lower() == "full_jail"
            and not bool(sess_conf.get("allow_native_shell", True))
        ):
            sid_lbl = str(sess_conf.get("session_id") or "current")
            return {
                "ok": False,
                "pack": "mcp_hub",
                "action": act,
                "blocked_by_guardrail": True,
                "blocked_by_session_lock": True,
                "error_code": "ERR_SESSION_DIRECTORY_LOCKED",
                "error": (
                    f"[SESSION DIRECTORY LOCK] (ERR_SESSION_DIRECTORY_LOCKED): `{eff_prefix}_mcp_hub` is disabled "
                    f"when session `{sid_lbl}` is confined in `full_jail` with `allow_native_shell=False`."
                ),
            }
        if act not in MCP_HUB_ACTIONS:
            return {
                "ok": False,
                "pack": "mcp_hub",
                "error": f"Unsupported action `{action}` for {eff_prefix}_mcp_hub (expected {', '.join(MCP_HUB_ACTIONS)}).",
            }

        sr = self._effective_state_root()
        cfg_path, configs, cfg_err = load_mcp_server_configs(sr, self._explicit_config_path)
        if cfg_err:
            return {
                "ok": False,
                "pack": "mcp_hub",
                "action": act,
                "config_path": str(cfg_path),
                "error": _redact_text(self.guard, cfg_err),
            }

        clean_server = str(server or "").strip()
        explicit_timeout: Optional[float] = None
        if timeout_seconds is not None and not isinstance(timeout_seconds, bool):
            try:
                explicit_timeout = max(1.0, min(120.0, float(timeout_seconds)))
            except (TypeError, ValueError):
                explicit_timeout = None

        if act == "list_servers":
            servers_out = [
                self._summarize_server(sr, cfg, include_tools=bool(include_tools))
                for cfg in configs.values()
            ]
            return {
                "ok": True,
                "pack": "mcp_hub",
                "action": "list_servers",
                "config_path": str(cfg_path),
                "config_exists": cfg_path.is_file(),
                "server_count": len(servers_out),
                "servers": servers_out,
            }

        if act == "disconnect":
            if clean_server:
                key = self._client_key(sr, clean_server)
                with _GLOBAL_HUB_CLIENTS_LOCK:
                    c_old = _GLOBAL_HUB_CLIENTS.pop(key, None)
                if c_old is not None:
                    c_old.close()
                return {
                    "ok": True,
                    "pack": "mcp_hub",
                    "action": "disconnect",
                    "disconnected": [clean_server] if c_old is not None else [],
                }
            closed = close_all_mcp_hub_sessions(str(sr))
            return {
                "ok": True,
                "pack": "mcp_hub",
                "action": "disconnect",
                "disconnected": closed,
            }

        if act == "reconnect":
            targets: List[McpServerConfig] = []
            if clean_server:
                cfg = configs.get(clean_server)
                if cfg is None:
                    return {
                        "ok": False,
                        "pack": "mcp_hub",
                        "action": "reconnect",
                        "error": f"Unknown MCP server `{clean_server}` in `{cfg_path.name}`.",
                    }
                if not cfg.enabled:
                    return {
                        "ok": False,
                        "pack": "mcp_hub",
                        "action": "reconnect",
                        "error": f"MCP server `{clean_server}` is disabled in `{cfg_path.name}`.",
                    }
                key = self._client_key(sr, clean_server)
                with _GLOBAL_HUB_CLIENTS_LOCK:
                    old_c = _GLOBAL_HUB_CLIENTS.pop(key, None)
                if old_c is not None:
                    old_c.close()
                targets = [cfg]
            else:
                close_all_mcp_hub_sessions(str(sr))
                targets = [c for c in configs.values() if c.enabled]

            reconnected: List[Dict[str, Any]] = []
            errors: Dict[str, str] = {}
            for cfg in targets:
                try:
                    t_rec = explicit_timeout if explicit_timeout is not None else cfg.timeout_seconds
                    self._ensure_connected_client(sr, cfg, timeout=t_rec)
                    reconnected.append(self._summarize_server(sr, cfg, include_tools=bool(include_tools)))
                except Exception as exc:
                    errors[cfg.name] = _redact_text(self.guard, _scrub_env_secrets(str(exc), cfg.env))
            return {
                "ok": len(errors) == 0,
                "pack": "mcp_hub",
                "action": "reconnect",
                "config_path": str(cfg_path),
                "reconnected": reconnected,
                "errors": errors,
            }

        if act == "search":
            eff_limit = max(1, min(100, int(limit or 30)))
            needle = str(query or "").strip().lower()
            if clean_server:
                cfg_s = configs.get(clean_server)
                if cfg_s is None:
                    return {
                        "ok": False,
                        "pack": "mcp_hub",
                        "action": "search",
                        "error": f"Unknown MCP server `{clean_server}` in `{cfg_path.name}`.",
                    }
                if not cfg_s.enabled:
                    return {
                        "ok": False,
                        "pack": "mcp_hub",
                        "action": "search",
                        "error": f"MCP server `{clean_server}` is disabled in `{cfg_path.name}`.",
                    }
                target_cfgs = [cfg_s]
            else:
                target_cfgs = [c for c in configs.values() if c.enabled]

            matches: List[Dict[str, Any]] = []
            server_errors: Dict[str, str] = {}
            for cfg in target_cfgs:
                try:
                    t_sr = explicit_timeout if explicit_timeout is not None else min(_DEFAULT_HANDSHAKE_TIMEOUT, cfg.timeout_seconds)
                    client = self._ensure_connected_client(sr, cfg, timeout=t_sr)
                except Exception as exc:
                    server_errors[cfg.name] = _redact_text(self.guard, _scrub_env_secrets(str(exc), cfg.env))
                    continue
                for t_info in client.tools:
                    t_name = str(t_info.get("name") or "")
                    t_desc = str(t_info.get("description") or "")
                    t_schema = t_info.get("inputSchema") or {}
                    props = list((t_schema.get("properties") or {}).keys()) if isinstance(t_schema, dict) else []
                    if needle:
                        hay = f"{cfg.name} {t_name} {t_desc} {' '.join(props)}".lower()
                        if needle not in hay:
                            continue
                    matches.append(
                        {
                            "server": cfg.name,
                            "tool": t_name,
                            "description": _redact_text(self.guard, t_desc)[:400],
                            "input_schema": _compact_input_schema(t_schema, self.guard),
                        }
                    )
            total = len(matches)
            sliced = matches[:eff_limit]
            return {
                "ok": True,
                "pack": "mcp_hub",
                "action": "search",
                "query": str(query or ""),
                "total_matches": total,
                "returned_count": len(sliced),
                "truncated": total > len(sliced),
                "server_errors": server_errors,
                "tools": sliced,
            }

        # act == "call"
        if not clean_server:
            return {
                "ok": False,
                "pack": "mcp_hub",
                "action": "call",
                "error": "`server` is required for action='call'.",
            }
        clean_tool = str(tool or "").strip()
        if not clean_tool:
            return {
                "ok": False,
                "pack": "mcp_hub",
                "action": "call",
                "error": "`tool` is required for action='call'.",
            }
        cfg_c = configs.get(clean_server)
        if cfg_c is None:
            return {
                "ok": False,
                "pack": "mcp_hub",
                "action": "call",
                "error": f"Unknown MCP server `{clean_server}` in `{cfg_path.name}`.",
            }
        if not cfg_c.enabled:
            return {
                "ok": False,
                "pack": "mcp_hub",
                "action": "call",
                "error": f"MCP server `{clean_server}` is disabled in `{cfg_path.name}`.",
            }
        if arguments is None:
            eff_args: Dict[str, Any] = {}
        elif isinstance(arguments, dict):
            eff_args = arguments
        elif isinstance(arguments, str):
            raw_arg_s = arguments.strip()
            if not raw_arg_s:
                eff_args = {}
            else:
                try:
                    parsed_args = json.loads(raw_arg_s)
                except ValueError:
                    parsed_args = None
                if not isinstance(parsed_args, dict):
                    return {
                        "ok": False,
                        "pack": "mcp_hub",
                        "action": "call",
                        "server": clean_server,
                        "tool": clean_tool,
                        "error_code": "INVALID_PARAMETER",
                        "error": "`arguments` must be a JSON object.",
                    }
                eff_args = parsed_args
        else:
            return {
                "ok": False,
                "pack": "mcp_hub",
                "action": "call",
                "server": clean_server,
                "tool": clean_tool,
                "error_code": "INVALID_PARAMETER",
                "error": "`arguments` must be a JSON object.",
            }
        eff_max_chars = max(1000, min(100000, int(max_output_chars or 24000)))
        eff_call_timeout = explicit_timeout if explicit_timeout is not None else cfg_c.timeout_seconds
        try:
            client = self._ensure_connected_client(sr, cfg_c, timeout=eff_call_timeout)
            raw_res = client.call_tool(clean_tool, eff_args, timeout=eff_call_timeout)
        except TimeoutError as exc:
            return {
                "ok": False,
                "pack": "mcp_hub",
                "action": "call",
                "server": clean_server,
                "tool": clean_tool,
                "error_code": "TIMEOUT",
                "error": _redact_text(self.guard, _scrub_env_secrets(str(exc), cfg_c.env)),
            }
        except Exception as exc:
            return {
                "ok": False,
                "pack": "mcp_hub",
                "action": "call",
                "server": clean_server,
                "tool": clean_tool,
                "error": _redact_text(self.guard, _scrub_env_secrets(str(exc), cfg_c.env)),
            }

        is_upstream_err = bool(isinstance(raw_res, dict) and raw_res.get("isError", False))
        text_out, meta_blocks, truncated = _extract_call_content(raw_res, self.guard, eff_max_chars)
        return {
            "ok": not is_upstream_err,
            "pack": "mcp_hub",
            "action": "call",
            "server": clean_server,
            "tool": clean_tool,
            "upstream_is_error": is_upstream_err,
            "truncated": truncated,
            "content_blocks": meta_blocks,
            "output": text_out,
        }

    def get_tools(self) -> Sequence[ToolSpec]:
        return build_single_pack_tool_tuple(
            base_name="mcp_hub",
            handler=self.mcp_hub,
            safety_band=SafetyBand.WORKSPACE_EXEC,
            input_schema=MCP_HUB_INPUT_SCHEMA,
            title="External Local Stdio MCP Hub",
            description=(
                "Aggregate locally configured external stdio MCP servers: "
                "`action='list_servers'|'search'|'call'|'reconnect'|'disconnect'`. "
                "Reads host-owned `mcp_servers.json` under `state_root/config` with zero-window lifecycle and secret redaction."
            ),
            pack_id=self.pack_id,
            action_enum=MCP_HUB_ACTIONS,
            open_world=True,
        )

    def shutdown(self, prefix_filter: str = "") -> None:
        _ = prefix_filter
        close_all_mcp_hub_sessions(str(self._effective_state_root()))


__all__ = [
    "MCP_HUB_ACTIONS",
    "MCP_HUB_INPUT_SCHEMA",
    "McpHubPackPlugin",
    "McpServerConfig",
    "McpStdioClient",
    "close_all_mcp_hub_sessions",
    "load_mcp_server_configs",
    "resolve_mcp_hub_config_path",
]
