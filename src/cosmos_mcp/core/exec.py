from __future__ import annotations

"""
Command & Python execution, detached background job control, isolated read-only
`batch_probe`, and host/workspace status with `0..25s` job long-polling (`exec_ops.py`).

All subprocess spawning (`CREATE_NO_WINDOW`), Win32 JobObjects, L3 sandbox hooks,
and background job persistence delegate directly to `cosmos_mcp.core.proc`.
Strictly depends only on Python >=3.9 stdlib, `cosmos_mcp.core`,
and sibling `core_tools.{path_heal,workspace_memory}`.
"""

import asyncio
import getpass
import json
from pathlib import Path
import platform
import shutil
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from cosmos_mcp.core.guard import WorkspaceGuard, get_active_session_confinement, normalize_tier
from cosmos_mcp.core.multimodal import get_multimodal_capabilities
from cosmos_mcp.core.proc import (
    DEFAULT_BG_MAX_TTL_SECONDS,
    ProcessManager,
    compose_runtime_truth_fields,
    resolve_rich_python,
)
from cosmos_mcp.core.path_heal import heal_and_resolve_path
from cosmos_mcp.core.memory import read_recent_activity


def _default_guard(guard: Optional[WorkspaceGuard], proc_mgr: Optional[ProcessManager] = None) -> WorkspaceGuard:
    if guard is not None:
        return guard
    if proc_mgr is not None and getattr(proc_mgr, "guard", None) is not None:
        return proc_mgr.guard  # type: ignore[return-value]
    return WorkspaceGuard(restrict_to_workspace=False, tier="L3")


def _default_proc_mgr(proc_mgr: Optional[ProcessManager], guard: WorkspaceGuard) -> ProcessManager:
    if proc_mgr is not None:
        return proc_mgr
    return ProcessManager(guard=guard)


def _resolve_effective_policy(
    policy: Optional[Any],
    policy_getter: Optional[Callable[[], Dict[str, Any]]],
    proc_mgr: Optional[ProcessManager],
    guard: Optional[WorkspaceGuard],
) -> Optional[Any]:
    if policy is not None:
        return policy
    if policy_getter is not None:
        try:
            return policy_getter()
        except Exception:
            pass
    if proc_mgr is not None and getattr(proc_mgr, "policy", None) is not None:
        return getattr(proc_mgr, "policy", None)
    if guard is not None and getattr(guard, "policy", None) is not None:
        return getattr(guard, "policy", None)
    return None


def get_workspace_disk_info(path_str: Union[Path, str]) -> Optional[Dict[str, Any]]:
    """Return workspace disk usage summary (`path`, `total_gb`, `free_gb`, `used_percent`)."""
    try:
        target = str(path_str)
        du = shutil.disk_usage(target)
        denom = du.used + du.free
        return {
            "path": target,
            "total_gb": round(du.total / (1024 ** 3), 2),
            "free_gb": round(du.free / (1024 ** 3), 2),
            "used_percent": round(100.0 * du.used / denom, 1) if denom > 0 else 0.0,
        }
    except Exception:
        return None


def enrich_bg_dual_keys(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Guarantee backward- and forward-compatible dual keys on background job payloads:
    - both `log_path` and `log_file`
    - both `tail` and `log_tail`
    """
    out = dict(payload)
    lp = out.get("log_path") if out.get("log_path") is not None else out.get("log_file")
    if lp is not None:
        out["log_path"] = str(lp)
        out["log_file"] = str(lp)
    elif out.get("job_id") or out.get("action") in ("start", "send_input", "status", "wait", "kill"):
        out.setdefault("log_path", "")
        out.setdefault("log_file", "")

    tl = out.get("log_tail") if out.get("log_tail") is not None else out.get("tail")
    if tl is not None:
        out["log_tail"] = str(tl)
        out["tail"] = str(tl)
    elif out.get("job_id") or out.get("action") in ("start", "send_input", "status", "wait", "kill"):
        out.setdefault("log_tail", "")
        out.setdefault("tail", "")

    for list_key in ("jobs", "active_jobs", "recent_jobs", "results"):
        if isinstance(out.get(list_key), list):
            norm_jobs: List[Dict[str, Any]] = []
            for jb in out[list_key]:
                if isinstance(jb, dict):
                    jb_copy = dict(jb)
                    j_lp = jb_copy.get("log_path") if jb_copy.get("log_path") is not None else jb_copy.get("log_file")
                    if j_lp is not None:
                        jb_copy["log_path"] = str(j_lp)
                        jb_copy["log_file"] = str(j_lp)
                    j_tl = jb_copy.get("log_tail") if jb_copy.get("log_tail") is not None else jb_copy.get("tail")
                    if j_tl is not None:
                        jb_copy["log_tail"] = str(j_tl)
                        jb_copy["tail"] = str(j_tl)
                    norm_jobs.append(jb_copy)
                else:
                    norm_jobs.append(jb)
            out[list_key] = norm_jobs
    return out


def _resolve_exec_cwd(
    raw_cwd: Union[Path, str],
    guard: WorkspaceGuard,
    proc_mgr: ProcessManager,
    tool_name: str,
) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    cwd_s = str(raw_cwd or "").strip()
    if not cwd_s:
        eff = proc_mgr.resolve_effective_cwd("")
        g_err = guard.check_path_access(eff, mode="read", tool_name=tool_name)
        if g_err:
            return None, {
                "ok": False,
                "blocked_by_guardrail": True,
                "exit_code": -403,
                "duration_ms": 0,
                "stdout": "",
                "stderr": g_err,
                "error": g_err,
                "truncated": False,
            }
        return eff, None

    r_info = heal_and_resolve_path(
        cwd_s,
        guard,
        mode="read",
        must_exist=True,
        expect_dir=True,
        tool_name=tool_name,
    )
    if not r_info["ok"]:
        err_msg = str(r_info.get("error") or f"Invalid cwd: {cwd_s}")
        is_guard = bool(r_info.get("blocked_by_guardrail"))
        err_out: Dict[str, Any] = {
            "ok": False,
            "blocked_by_guardrail": is_guard,
            "exit_code": -403 if is_guard else -1,
            "duration_ms": 0,
            "stdout": "",
            "stderr": err_msg,
            "error": err_msg,
            "truncated": False,
        }
        if r_info.get("did_you_mean"):
            err_out["did_you_mean"] = r_info["did_you_mean"]
        return None, err_out

    return str(r_info["path"]), None


async def run_command(
    command: str,
    cwd: Union[Path, str] = "",
    timeout_seconds: float = 90.0,
    sync_wait_cap_sec: Optional[float] = None,
    *,
    max_mem_mb: Optional[int] = None,
    proc_mgr: Optional[ProcessManager] = None,
    guard: Optional[WorkspaceGuard] = None,
) -> Dict[str, Any]:
    """Execute a terminal command with `CREATE_NO_WINDOW` and automatic background promotion."""
    g = _default_guard(guard, proc_mgr)
    pm = _default_proc_mgr(proc_mgr, g)

    cmd_s = (command or "").strip()
    if not cmd_s:
        return {"ok": False, "exit_code": -1, "duration_ms": 0, "stdout": "", "stderr": "", "error": "`command` cannot be empty."}

    work_dir, cwd_err = _resolve_exec_cwd(cwd, g, pm, "run_command")
    if cwd_err is not None or work_dir is None:
        return cwd_err or {"ok": False, "error": "Failed to resolve working directory."}

    res = await pm.execute(
        command,
        cwd=work_dir,
        timeout=float(timeout_seconds or 90.0),
        raise_on_error=False,
        sync_wait_cap_sec=sync_wait_cap_sec,
        max_mem_mb=max_mem_mb,
    )
    if res.get("promoted_to_background") or res.get("job_id"):
        return enrich_bg_dual_keys(res)
    return res


MAX_BATCH_COMMANDS: int = 8


def _coerce_commands_list(raw: Any) -> List[Any]:
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
        except Exception as exc:
            raise ValueError(f"`commands` must be a JSON array, got invalid JSON string: {exc}") from exc
        if not isinstance(parsed, list):
            raise ValueError("`commands` must be a JSON array.")
        return parsed
    if isinstance(raw, (list, tuple)):
        return list(raw)
    raise ValueError("`commands` must be a list.")


async def run_commands_batch(
    commands: Any,
    *,
    mode: str = "parallel",
    fail_fast: bool = True,
    default_cwd: Union[Path, str] = "",
    default_timeout_seconds: float = 90.0,
    default_sync_wait_cap_sec: Optional[float] = None,
    max_mem_mb: Optional[int] = None,
    proc_mgr: Optional[ProcessManager] = None,
    guard: Optional[WorkspaceGuard] = None,
) -> Dict[str, Any]:
    """Execute multiple commands concurrently (`parallel`) or in order (`sequential` with `fail_fast`)."""
    g = _default_guard(guard, proc_mgr)
    pm = _default_proc_mgr(proc_mgr, g)

    try:
        cmd_list = _coerce_commands_list(commands)
    except ValueError as exc:
        return {"ok": False, "batch": True, "error_code": "INVALID_PARAMETER", "error": str(exc)}

    if not cmd_list:
        return {"ok": False, "batch": True, "error_code": "INVALID_PARAMETER", "error": "`commands` must be a non-empty list."}
    if len(cmd_list) > MAX_BATCH_COMMANDS:
        return {
            "ok": False,
            "batch": True,
            "error_code": "INVALID_PARAMETER",
            "error": f"Too many batch commands ({len(cmd_list)}); maximum allowed is {MAX_BATCH_COMMANDS}.",
        }

    eff_mode = str(mode or "parallel").strip().lower()
    if eff_mode not in ("parallel", "sequential"):
        return {
            "ok": False,
            "batch": True,
            "error_code": "INVALID_PARAMETER",
            "error": f"Invalid batch execution mode `{mode}`; expected 'parallel' or 'sequential'.",
        }

    specs: List[Dict[str, Any]] = []
    for idx, raw_entry in enumerate(cmd_list):
        if isinstance(raw_entry, str):
            specs.append(
                {
                    "index": idx,
                    "id": f"cmd_{idx + 1}",
                    "command": raw_entry,
                    "cwd": default_cwd,
                    "timeout_seconds": float(default_timeout_seconds or 90.0),
                    "sync_wait_cap_sec": default_sync_wait_cap_sec,
                }
            )
        elif isinstance(raw_entry, Mapping):
            cid = str(raw_entry.get("id") or raw_entry.get("name") or f"cmd_{idx + 1}").strip()
            cmd_str = str(raw_entry.get("command") or raw_entry.get("cmd") or "")
            item_cwd = raw_entry.get("cwd")
            if item_cwd is None or str(item_cwd).strip() == "":
                item_cwd = raw_entry.get("workdir")
            if item_cwd is None or str(item_cwd).strip() == "":
                item_cwd = default_cwd
            item_timeout = raw_entry.get("timeout_seconds")
            eff_to = float(item_timeout) if item_timeout is not None else float(default_timeout_seconds or 90.0)
            item_cap = raw_entry.get("sync_wait_cap_sec")
            eff_cap = float(item_cap) if item_cap is not None else default_sync_wait_cap_sec
            specs.append(
                {
                    "index": idx,
                    "id": cid,
                    "command": cmd_str,
                    "cwd": item_cwd,
                    "timeout_seconds": eff_to,
                    "sync_wait_cap_sec": eff_cap,
                }
            )
        else:
            return {
                "ok": False,
                "batch": True,
                "error_code": "INVALID_PARAMETER",
                "error": f"Batch command item[{idx}] must be a command string or object.",
            }

    t0 = time.monotonic()

    async def _run_one(sp: Dict[str, Any]) -> Dict[str, Any]:
        res = await run_command(
            command=sp["command"],
            cwd=sp["cwd"],
            timeout_seconds=sp["timeout_seconds"],
            sync_wait_cap_sec=sp["sync_wait_cap_sec"],
            max_mem_mb=max_mem_mb,
            proc_mgr=pm,
            guard=g,
        )
        out = dict(res)
        out["index"] = sp["index"]
        out["id"] = sp["id"]
        out["command"] = sp["command"]
        if sp["cwd"]:
            out.setdefault("cwd", str(sp["cwd"]))
        return out

    def _item_passed(r: Mapping[str, Any]) -> bool:
        if r.get("promoted_to_background"):
            return bool(r.get("ok", True))
        return bool(r.get("ok")) and int(r.get("exit_code", 0) or 0) == 0

    results: List[Dict[str, Any]] = []
    if eff_mode == "parallel":
        gathered = await asyncio.gather(*(_run_one(sp) for sp in specs), return_exceptions=True)
        for sp, item_res in zip(specs, gathered):
            if isinstance(item_res, BaseException):
                results.append(
                    {
                        "ok": False,
                        "index": sp["index"],
                        "id": sp["id"],
                        "command": sp["command"],
                        "exit_code": -1,
                        "error": f"{type(item_res).__name__}: {item_res}",
                    }
                )
            else:
                results.append(item_res)
    else:
        aborted = False
        for sp in specs:
            if aborted:
                results.append(
                    {
                        "ok": False,
                        "skipped": True,
                        "skip_reason": "fail_fast",
                        "index": sp["index"],
                        "id": sp["id"],
                        "command": sp["command"],
                        "exit_code": None,
                        "stdout": "",
                        "stderr": "",
                    }
                )
                continue
            item_res = await _run_one(sp)
            results.append(item_res)
            if fail_fast and not _item_passed(item_res):
                aborted = True

    total_ms = int(round((time.monotonic() - t0) * 1000))
    passed_count = sum(1 for r in results if not r.get("skipped") and _item_passed(r))
    skipped_count = sum(1 for r in results if r.get("skipped"))
    promoted_count = sum(1 for r in results if r.get("promoted_to_background"))
    failed_count = len(results) - passed_count - skipped_count
    all_passed = failed_count == 0 and skipped_count == 0

    return {
        "ok": all_passed,
        "batch": True,
        "mode": eff_mode,
        "fail_fast": bool(fail_fast) if eff_mode == "sequential" else False,
        "all_passed": all_passed,
        "count": len(results),
        "passed_count": passed_count,
        "failed_count": failed_count,
        "skipped_count": skipped_count,
        "promoted_count": promoted_count,
        "duration_ms": total_ms,
        "results": results,
    }


async def run_python(
    code: str,
    cwd: Union[Path, str] = "",
    timeout_seconds: float = 90.0,
    sync_wait_cap_sec: Optional[float] = None,
    python_path: str = "",
    *,
    venv: str = "",
    conda_env: str = "",
    max_mem_mb: Optional[int] = None,
    policy: Optional[Any] = None,
    policy_getter: Optional[Callable[[], Dict[str, Any]]] = None,
    proc_mgr: Optional[ProcessManager] = None,
    guard: Optional[WorkspaceGuard] = None,
) -> Dict[str, Any]:
    """Execute multiline Python via stdin pipe with `CREATE_NO_WINDOW` and virtual/Conda environment selection."""
    g = _default_guard(guard, proc_mgr)
    pm = _default_proc_mgr(proc_mgr, g)
    eff_pol = _resolve_effective_policy(policy, policy_getter, pm, g)

    if not (code or "").strip():
        return {"ok": False, "exit_code": -1, "duration_ms": 0, "stdout": "", "stderr": "", "error": "`code` cannot be empty."}

    work_dir, cwd_err = _resolve_exec_cwd(cwd, g, pm, "run_python")
    if cwd_err is not None or work_dir is None:
        return cwd_err or {"ok": False, "error": "Failed to resolve working directory."}

    res = await pm.execute_python_stdin(
        code,
        cwd=work_dir,
        timeout=float(timeout_seconds or 90.0),
        python_path=python_path,
        venv=venv,
        conda_env=conda_env,
        policy=eff_pol,
        max_mem_mb=max_mem_mb,
        sync_wait_cap_sec=sync_wait_cap_sec,
    )
    if res.get("promoted_to_background") or res.get("job_id"):
        return enrich_bg_dual_keys(res)
    return res


def bg_command(
    action: str = "list",
    command: str = "",
    job_id: str = "",
    cwd: Union[Path, str] = "",
    wait_seconds: float = 0.0,
    tail_lines: int = 80,
    max_ttl_seconds: Union[int, str] = DEFAULT_BG_MAX_TTL_SECONDS,
    python_path: str = "",
    *,
    job_ids: Optional[Sequence[str]] = None,
    wait_mode: str = "all",
    interactive: bool = False,
    use_pty: bool = False,
    input: str = "",
    append_newline: bool = True,
    eof: bool = False,
    interrupt: bool = False,
    cursor: Optional[int] = None,
    wait_for_pattern: str = "",
    idle_ms: int = 0,
    strip_ansi: bool = True,
    venv: str = "",
    conda_env: str = "",
    policy: Optional[Any] = None,
    policy_getter: Optional[Callable[[], Dict[str, Any]]] = None,
    proc_mgr: Optional[ProcessManager] = None,
    guard: Optional[WorkspaceGuard] = None,
) -> Dict[str, Any]:
    """
    Manage detached background jobs (`start|send_input|status|wait|list|kill`).
    Supports `job_id='latest'`, multi-job `job_ids` + `wait_mode='any'|'all'`, interactive stdin sessions
    (`interactive=True`, `action='send_input'`, `cursor`, `wait_for_pattern`, `idle_ms`), `max_ttl_seconds=14400`,
    `python_path` (`venv`/`conda_env`), and returns both `log_path`/`log_file` and `tail`/`log_tail` dual keys.
    """
    g = _default_guard(guard, proc_mgr)
    pm = _default_proc_mgr(proc_mgr, g)
    eff_pol = _resolve_effective_policy(policy, policy_getter, pm, g)

    raw_act = (action or "").strip().lower()
    if (not raw_act or raw_act == "list") and (command or "").strip() and not (job_id or "").strip() and not job_ids:
        eff_act = "start"
    else:
        eff_act = raw_act or "list"

    if isinstance(max_ttl_seconds, str):
        s_ttl = max_ttl_seconds.strip()
        eff_ttl = int(s_ttl) if s_ttl.isdigit() else DEFAULT_BG_MAX_TTL_SECONDS
    else:
        eff_ttl = int(max_ttl_seconds or DEFAULT_BG_MAX_TTL_SECONDS)

    work_dir = ""
    if eff_act == "start" or str(cwd or "").strip():
        resolved_cwd, cwd_err = _resolve_exec_cwd(cwd, g, pm, "bg_command")
        if cwd_err is not None:
            return enrich_bg_dual_keys({**cwd_err, "action": eff_act})
        work_dir = resolved_cwd or ""
    else:
        work_dir = pm.resolve_effective_cwd("")

    eff_wait_seconds = (
        float(wait_seconds or 0.0)
        if eff_act == "send_input"
        else max(0.0, float(wait_seconds or 0.0))
    )
    raw_res = pm.manage_bg_command(
        action=eff_act,
        command=command,
        cwd=work_dir,
        job_id=job_id,
        tail_lines=int(tail_lines or 80),
        wait_seconds=eff_wait_seconds,
        max_ttl_seconds=eff_ttl,
        python_path=python_path,
        job_ids=job_ids,
        wait_mode=wait_mode,
        interactive=bool(interactive),
        use_pty=bool(use_pty),
        input_text=input,
        append_newline=bool(append_newline),
        eof=bool(eof),
        interrupt=bool(interrupt),
        cursor=cursor,
        wait_for_pattern=wait_for_pattern,
        idle_ms=int(idle_ms or 0),
        strip_ansi=bool(strip_ansi),
        venv=venv,
        conda_env=conda_env,
        policy=eff_pol,
    )
    return enrich_bg_dual_keys(raw_res)


def batch_probe(
    project_path: Union[Path, str] = ".",
    python_code: str = "",
    timeout_seconds: int = 20,
    *,
    proc_mgr: Optional[ProcessManager] = None,
    guard: Optional[WorkspaceGuard] = None,
) -> Dict[str, Any]:
    """
    Execute an isolated read-only Python batch probe (`sys.addaudithook` locked)
    with pre-injected `PROJ`, `rg`, `outline`, `list_dir`, and `RESULT`.
    """
    g = _default_guard(guard, proc_mgr)
    pm = _default_proc_mgr(proc_mgr, g)

    r_info = heal_and_resolve_path(
        str(project_path or "."),
        g,
        mode="read",
        must_exist=True,
        expect_dir=True,
        tool_name="batch_probe",
    )
    if not r_info["ok"]:
        return {k: (str(v) if isinstance(v, Path) else v) for k, v in r_info.items() if v is not None}

    proj_p: Path = r_info["path"]
    if not (python_code or "").strip():
        return {
            "ok": False,
            "path": str(proj_p),
            "error": "`python_code` is required for batch_probe (assign output to `RESULT`).",
        }

    eff_timeout = max(5, min(60, int(timeout_seconds or 20)))
    return pm.run_batch_probe(proj_p, python_code, timeout_seconds=eff_timeout)


def manage_env(
    action: str = "list",
    *,
    env_vars: Any = None,
    env_keys: Any = None,
    replace_all: bool = False,
    guard: Optional[WorkspaceGuard] = None,
    proc_mgr: Optional[ProcessManager] = None,
) -> Dict[str, Any]:
    """Manage host env snapshot refresh and AI-writable `<state_root>/custom_env.json`."""
    from cosmos_mcp.core.env_profile import (
        clear_custom_env_vars,
        get_env_status_summary,
        list_custom_env_vars,
        refresh_environment,
        set_custom_env_vars,
        unset_custom_env_vars,
    )
    from cosmos_mcp.core.guard import (
        ERR_SESSION_READONLY_LOCKED,
        ERR_SESSION_SHELL_DISABLED,
    )

    g = _default_guard(guard, proc_mgr)
    st_root = g.effective_state_root()
    eff_act = str(action or "list").strip().lower()
    if eff_act not in ("list", "set", "unset", "clear", "refresh"):
        return {
            "ok": False,
            "action": eff_act,
            "error_code": "INVALID_PARAMETER",
            "error": f"Invalid env action `{action}`; expected list|set|unset|clear|refresh.",
        }

    if eff_act in ("set", "unset", "clear"):
        if g.tier in ("L1", "L2"):
            return {
                "ok": False,
                "action": eff_act,
                "blocked_by_guardrail": True,
                "error_code": "ERR_TIER_DENIED",
                "error": f"[GUARD TIER POLICY]: Tier {g.tier} prohibits modifying custom environment variables (`{eff_act}`).",
            }
        conf_env = get_active_session_confinement()
        if conf_env is not None:
            sid_env = str(conf_env.get("session_id") or "current")
            if str(conf_env.get("max_tier") or "inherit").strip().lower() == "readonly":
                return {
                    "ok": False,
                    "action": eff_act,
                    "blocked_by_guardrail": True,
                    "error_code": ERR_SESSION_READONLY_LOCKED,
                    "error": f"[SESSION READONLY LOCK] ({ERR_SESSION_READONLY_LOCKED}): Session `{sid_env}` prohibits modifying custom environment variables.",
                }
            if not bool(conf_env.get("allow_native_shell", True)):
                return {
                    "ok": False,
                    "action": eff_act,
                    "blocked_by_guardrail": True,
                    "error_code": ERR_SESSION_SHELL_DISABLED,
                    "error": f"[SESSION SHELL DISABLED] ({ERR_SESSION_SHELL_DISABLED}): Session `{sid_env}` disables modifying custom environment variables.",
                }

    if eff_act == "refresh":
        env_status = refresh_environment(st_root, product_root=g.product_root)
        return {
            "ok": True,
            "action": "refresh",
            "env_refreshed": True,
            "env_status": env_status,
        }

    if eff_act == "list":
        res = list_custom_env_vars(st_root, redact_fn=g.redact_sensitive_output)
        res["env_status"] = get_env_status_summary(st_root)
        return res

    if eff_act == "clear":
        res = clear_custom_env_vars(st_root)
        res["env_status"] = get_env_status_summary(st_root)
        return res

    if eff_act == "set":
        parsed_vars: Any = env_vars
        if isinstance(parsed_vars, str):
            s = parsed_vars.strip()
            if not s:
                parsed_vars = {}
            else:
                try:
                    parsed_vars = json.loads(s)
                except Exception as exc:
                    return {
                        "ok": False,
                        "action": "set",
                        "error_code": "INVALID_PARAMETER",
                        "error": f"`env_vars` must be a JSON object: {exc}",
                    }
        if not isinstance(parsed_vars, Mapping) or not parsed_vars:
            return {
                "ok": False,
                "action": "set",
                "error_code": "INVALID_PARAMETER",
                "error": "`env_vars` must be a non-empty object mapping variable names to string values.",
            }
        res = set_custom_env_vars(st_root, parsed_vars, replace_all=bool(replace_all))
        res["env_status"] = get_env_status_summary(st_root)
        return res

    # eff_act == "unset"
    parsed_keys: Any = env_keys
    if isinstance(parsed_keys, str):
        s = parsed_keys.strip()
        if not s:
            parsed_keys = []
        elif s.startswith("["):
            try:
                parsed_keys = json.loads(s)
            except Exception as exc:
                return {
                    "ok": False,
                    "action": "unset",
                    "error_code": "INVALID_PARAMETER",
                    "error": f"`env_keys` must be a JSON array of strings: {exc}",
                }
        else:
            parsed_keys = [k.strip() for k in s.split(",") if k.strip()]
    if not isinstance(parsed_keys, (list, tuple, set)) or not parsed_keys:
        return {
            "ok": False,
            "action": "unset",
            "error_code": "INVALID_PARAMETER",
            "error": "`env_keys` must be a non-empty list of variable names to remove.",
        }
    res = unset_custom_env_vars(st_root, list(parsed_keys))
    res["env_status"] = get_env_status_summary(st_root)
    return res


def get_status(
    job_id: str = "",
    wait_seconds: float = 0.0,
    tail_lines: int = 80,
    guide: str = "",
    open_page: str = "",
    inspect: str = "",
    inspect_filter: str = "",
    inspect_limit: int = 40,
    refresh_env: bool = False,
    *,
    allow_open_page: bool = True,
    open_blocked_reason: str = "",
    proc_mgr: Optional[ProcessManager] = None,
    guard: Optional[WorkspaceGuard] = None,
    policy_getter: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Return local host, workspace, disk space, active policy telemetry,
    optional inline setup tutorial (`guide`), optional safe local Studio launch (`open_page`),
    or long-poll background `job_id` for `0..25s` (`wait_seconds`).
    """
    from cosmos_mcp.core.tutorials_catalog import (
        ALLOWED_STUDIO_PAGE_KEYS,
        CANONICAL_GUIDE_TOPICS,
        build_studio_deep_links,
        get_tutorial_guide,
        open_local_studio_page_safely,
        resolve_local_studio_page,
    )

    g = _default_guard(guard, proc_mgr)
    pm = _default_proc_mgr(proc_mgr, g)

    pol_extra: Dict[str, Any] = {}
    if policy_getter is not None:
        try:
            pol_extra = dict(policy_getter() or {})
        except Exception:
            pol_extra = {}

    sess_conf = get_active_session_confinement()
    sess_lock_mode = str((sess_conf or {}).get("lock_mode") or "unlocked").strip().lower()
    sess_locked_roots = [str(r) for r in ((sess_conf or {}).get("locked_roots") or []) if str(r).strip()]
    sess_anchor = (
        g._resolve_session_default_anchor()
        if callable(getattr(g, "_resolve_session_default_anchor", None))
        else None
    )
    if sess_lock_mode == "full_jail" and sess_locked_roots:
        ws_roots = list(sess_locked_roots)
    else:
        ws_roots = [str(r) for r in g.workspace_roots]
    if sess_anchor is not None:
        default_ws = str(sess_anchor)
    else:
        default_ws = str(pol_extra.get("workspace") or (ws_roots[0] if ws_roots else Path.cwd().resolve()))
    cur_tier = str(pol_extra.get("tier") or normalize_tier(g.tier))
    if str((sess_conf or {}).get("max_tier") or "").strip().lower() == "readonly":
        cur_tier = "L1"
    disk = get_workspace_disk_info(default_ws)
    eff_pol_obj = pol_extra if pol_extra else (getattr(pm, "policy", None) or getattr(g, "policy", None))
    raw_port = pol_extra.get("port") or (
        getattr(eff_pol_obj, "port", 0) if eff_pol_obj is not None and not isinstance(eff_pol_obj, dict) else 0
    )
    try:
        eff_port = int(raw_port or 0)
    except (TypeError, ValueError):
        eff_port = 0
    if eff_port <= 0 or eff_port > 65535:
        eff_port = 8096
    deep_links = build_studio_deep_links(eff_port)
    studio_nav_fields: Dict[str, Any] = {
        "studio_url": deep_links["studio"],
        "tutorials_url": deep_links["tutorials"],
        "studio_deep_links": deep_links,
        "available_guides": list(CANONICAL_GUIDE_TOPICS),
    }
    rich_py = resolve_rich_python(default_ws, guard=g, policy=eff_pol_obj)
    cfg_py = str(
        pol_extra.get("python_path")
        or (getattr(eff_pol_obj, "python_path", "") if eff_pol_obj is not None and not isinstance(eff_pol_obj, dict) else "")
        or getattr(g, "python_path", "")
        or ""
    ).strip()
    eff_python_path = cfg_py or rich_py
    raw_packs = (
        pol_extra.get("enabled_packs")
        if pol_extra.get("enabled_packs") is not None
        else (getattr(eff_pol_obj, "enabled_packs", None) if eff_pol_obj is not None and not isinstance(eff_pol_obj, dict) else None)
    )
    eff_enabled_packs = [str(x) for x in raw_packs] if raw_packs is not None else []
    available_packs = ["browser", "desktop", "mcp_hub"]
    mm_caps = get_multimodal_capabilities()

    clean_inspect = str(inspect or "").strip()

    def _attach_inspect(target: Dict[str, Any]) -> None:
        if not clean_inspect:
            return
        from cosmos_mcp.core.sys_inspect import run_system_inspect

        insp_res = run_system_inspect(
            clean_inspect,
            inspect_filter=inspect_filter,
            inspect_limit=inspect_limit,
            workspace=default_ws,
            guard=g,
        )
        target["inspect"] = insp_res
        if not insp_res.get("ok"):
            target["ok"] = False
            target["error_code"] = insp_res.get("error_code", "INVALID_PARAMETER")
            target["error"] = insp_res.get("error", "Invalid inspect parameter")

    clean_jid = (job_id or "").strip()
    if clean_jid:
        eff_wait = max(0.0, min(25.0, float(wait_seconds or 0.0)))
        bg_act = "list" if clean_jid.lower() == "list" else "status"
        target_jid = "" if bg_act == "list" else clean_jid
        bg_res = bg_command(
            action=bg_act,
            job_id=target_jid,
            cwd=default_ws,
            wait_seconds=eff_wait,
            tail_lines=int(tail_lines or 80),
            proc_mgr=pm,
            guard=g,
        )
        if not bg_res.get("ok"):
            return bg_res
        merged = {
            **bg_res,
            "permission_tier": cur_tier,
            "workspace": default_ws,
            "default_workspace": default_ws,
            "workspace_roots": ws_roots,
            "python_path": eff_python_path,
            "available_packs": available_packs,
            "enabled_packs": eff_enabled_packs,
            "multimodal_capabilities": mm_caps,
        }
        if disk is not None:
            merged["disk"] = disk
        _attach_inspect(merged)
        for k in (
            "device_label",
            "prefix",
            "tool_prefix",
            "toolset_profile",
            "git_sha",
            "code_fingerprint",
            "loaded_from",
            "started_iso",
            "audit_sink_path",
            "audit_status",
        ):
            if pol_extra.get(k) is not None:
                merged["tool_prefix" if k == "prefix" else k] = pol_extra[k]
        return merged

    try:
        cur_user = getpass.getuser()
    except Exception:
        cur_user = ""

    active_jobs, recent_jobs = pm.summarize_jobs_for_status(tail_lines=15)
    if sess_lock_mode == "full_jail" and sess_locked_roots:
        active_jobs = [
            jb for jb in active_jobs
            if not jb.get("cwd") or g.check_path_access(str(jb["cwd"]), mode="read", tool_name="get_status") is None
        ]
        recent_jobs = [
            jb for jb in recent_jobs
            if not jb.get("cwd") or g.check_path_access(str(jb["cwd"]), mode="read", tool_name="get_status") is None
        ]

    out: Dict[str, Any] = {
        "ok": True,
        "hostname": platform.node(),
        "user": cur_user,
        "system": platform.system(),
        "release": platform.release(),
        "python_version": platform.python_version(),
        "python_path": eff_python_path,
        "rich_python_exe": rich_py,
        "permission_tier": cur_tier,
        "restrict_to_workspace": bool(g.restrict_to_workspace),
        "workspace": default_ws,
        "default_workspace": default_ws,
        "workspace_roots": ws_roots,
        "tool_prefix": str(pol_extra.get("prefix") or pol_extra.get("tool_prefix") or g.tool_prefix),
        "available_packs": available_packs,
        "enabled_packs": eff_enabled_packs,
        "multimodal_capabilities": mm_caps,
        "active_jobs": active_jobs,
        "recent_jobs": recent_jobs,
        "recent_workspace_activity": read_recent_activity(default_ws, limit=5, guard=g),
        **studio_nav_fields,
    }
    if disk is not None:
        out["disk"] = disk
    truth_defaults = compose_runtime_truth_fields()
    for opt_k in (
        "device_label",
        "toolset_profile",
        "prompt_profile",
        "enabled_packs",
        "keep_awake",
        "active_tool_count",
        "version",
        "git_sha",
        "code_fingerprint",
        "loaded_from",
        "started_iso",
        "audit_sink_path",
        "audit_status",
    ):
        if pol_extra.get(opt_k) is not None:
            out[opt_k] = pol_extra[opt_k]
    for tk, tv in truth_defaults.items():
        out.setdefault(tk, tv)

    clean_open = str(open_page or "").strip()
    clean_guide = str(guide or "").strip()
    if clean_open:
        resolved_page = resolve_local_studio_page(clean_open, port=eff_port)
        target_url = resolved_page.get("url", "")
        if not target_url:
            out["opened_in_browser"] = False
            out["open_blocked_reason"] = "invalid_page_key"
            out["target_url"] = ""
            out["allowed_open_pages"] = list(ALLOWED_STUDIO_PAGE_KEYS)
        elif not allow_open_page:
            out["opened_in_browser"] = False
            out["open_blocked_reason"] = open_blocked_reason or "readonly_endpoint"
            out["target_url"] = target_url
        else:
            open_res = open_local_studio_page_safely(clean_open, port=eff_port)
            was_opened = bool(open_res.get("opened", False))
            out["opened_in_browser"] = was_opened
            out["target_url"] = str(open_res.get("url") or target_url)
            if not was_opened and open_res.get("reason"):
                out["open_blocked_reason"] = str(open_res["reason"])
        if not clean_guide and resolved_page.get("guide_topic"):
            clean_guide = resolved_page["guide_topic"]

    if clean_guide:
        guide_doc = get_tutorial_guide(clean_guide, port=eff_port)
        out["guide_topic"] = guide_doc["topic"]
        out["tutorial_markdown"] = guide_doc["markdown"]
        if guide_doc.get("unknown_guide_fallback"):
            out["requested_guide"] = guide_doc.get("requested_guide", clean_guide)
            out["unknown_guide_fallback"] = True

    from cosmos_mcp.core.env_profile import get_env_status_summary, refresh_environment

    st_root_env = g.effective_state_root()
    if refresh_env:
        out["env_status"] = refresh_environment(st_root_env, product_root=g.product_root)
        out["env_refreshed"] = True
    else:
        out["env_status"] = get_env_status_summary(st_root_env)

    _attach_inspect(out)
    return out
