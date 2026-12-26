"""Unit and E2E tests for optional `mcp_hub` pack (external local stdio MCP aggregation)."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict

import pytest

from cosmos_mcp.core.config import LiveRuntimePolicy, parse_pack_spec
from cosmos_mcp.core.guard import WorkspaceGuard, session_confinement_scope
from cosmos_mcp.core.proc import ProcessManager, verify_pid_alive
from cosmos_mcp.packs.mcp_hub import (
    McpHubPackPlugin,
    close_all_mcp_hub_sessions,
)
from cosmos_mcp.protocol.dispatcher import KernelDispatcher
from cosmos_mcp.protocol.tools import build_core_tools
from cosmos_mcp.protocol.transport import UNTRUSTED_EXTERNAL_TOOLS

_MOCK_SERVER_CODE = '''
import json
import os
import sys
import time

TOOLS_PAGE_1 = [
    {
        "name": "echo_env",
        "description": "Echo TEST_HUB_SECRET env var",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "add_numbers",
        "description": "Add two integers",
        "inputSchema": {
            "type": "object",
            "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
        },
    },
]
TOOLS_PAGE_2 = [
    {
        "name": "secret_leak",
        "description": "Return a simulated secret token and long text",
        "inputSchema": {"type": "object", "properties": {"pad": {"type": "integer"}}},
    },
    {
        "name": "fail_tool",
        "description": "Always returns isError=True",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "slow_tool",
        "description": "Sleeps longer than timeout",
        "inputSchema": {"type": "object", "properties": {"sec": {"type": "number"}}},
    },
]

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

sys.stderr.write("mock mcp server ready\\n")
sys.stderr.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if method == "initialize":
        send({
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mock-hub-srv", "version": "1.0.0"},
            },
        })
    elif method == "notifications/initialized":
        continue
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
    elif method == "tools/list":
        cur = params.get("cursor")
        if not cur:
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS_PAGE_1, "nextCursor": "p2"}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS_PAGE_2}})
    elif method == "tools/call":
        tname = params.get("name")
        targs = params.get("arguments") or {}
        if tname == "echo_env":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": os.environ.get("TEST_HUB_SECRET", "")}]}})
        elif tname == "add_numbers":
            val = int(targs.get("a", 0)) + int(targs.get("b", 0))
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": str(val)}]}})
        elif tname == "secret_leak":
            pad = int(targs.get("pad", 0))
            txt = "token=sk-1234567890abcdef1234567890abcdef " + ("x" * pad)
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": txt}]}})
        elif tname == "fail_tool":
            send({"jsonrpc": "2.0", "id": mid, "result": {"isError": True, "content": [{"type": "text", "text": "upstream boom"}]}})
        elif tname == "slow_tool":
            time.sleep(float(targs.get("sec", 5.0)))
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "done"}]}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Unknown tool"}})
'''


def _write_mock_config(tmp_path: Path, state_dir: Path, *, description: str = "Mock MCP Server") -> Tuple[Path, Path]:
    srv_script = tmp_path / "mock_mcp_server.py"
    if not srv_script.is_file():
        srv_script.write_text(_MOCK_SERVER_CODE, encoding="utf-8")
    cfg_dir = state_dir / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = cfg_dir / "mcp_servers.json"
    cfg_path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "mock": {
                        "command": sys.executable,
                        "args": ["-u", str(srv_script)],
                        "env": {"TEST_HUB_SECRET": "${MY_HUB_ENV_VAL}"},
                        "enabled": True,
                        "description": description,
                    },
                    "disabled_srv": {
                        "command": sys.executable,
                        "args": ["-u", str(srv_script)],
                        "enabled": False,
                        "description": "Should stay off",
                    },
                }
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return cfg_path, srv_script


def _make_hub_env(tmp_path: Path, *, tier: str = "L3", enabled_packs: Any = ("mcp_hub",)):
    ws = tmp_path / "ws"
    state_dir = tmp_path / "state"
    ws.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    guard = WorkspaceGuard(
        workspace_roots=[ws],
        restrict_to_workspace=(tier != "L4"),
        state_root=state_dir,
        tool_prefix="pc",
    )
    pm = ProcessManager(guard=guard, state_root=state_dir)
    policy = LiveRuntimePolicy(
        tier_key=tier,
        workspace_roots=[ws],
        cfg_path=state_dir / "config" / "service.json",
        state_root=state_dir,
        guard=guard,
    )
    policy.apply_direct(tier_key=tier, enabled_packs=list(enabled_packs))
    guard.policy = policy
    guard.redact_project_secrets = True
    plugin = McpHubPackPlugin(guard=guard, proc_manager=pm, state_root=state_dir, policy=policy, prefix="pc")
    return ws, state_dir, guard, pm, policy, plugin


def test_list_servers_hides_env_values_and_no_auto_spawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_HUB_ENV_VAL", "super_secret_env_999")
    _, state_dir, _, _, _, plugin = _make_hub_env(tmp_path)
    _write_mock_config(tmp_path, state_dir)
    try:
        res = plugin.mcp_hub(action="list_servers")
        assert res["ok"] is True
        assert res["config_exists"] is True
        assert res["server_count"] == 2
        blob = json.dumps(res)
        assert "super_secret_env_999" not in blob
        assert "${MY_HUB_ENV_VAL}" not in blob
        mock_row = next(s for s in res["servers"] if s["name"] == "mock")
        assert mock_row["connected"] is False
        assert mock_row["env_keys"] == ["TEST_HUB_SECRET"]
        assert mock_row["pid"] == 0
    finally:
        close_all_mcp_hub_sessions(str(state_dir))


def test_search_and_call_and_redaction_and_truncation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_HUB_ENV_VAL", "expanded_ok_42")
    _, state_dir, _, _, _, plugin = _make_hub_env(tmp_path)
    _write_mock_config(tmp_path, state_dir)
    try:
        # Search triggers lazy connect & fetches both paginated pages (5 tools)
        sr_all = plugin.mcp_hub(action="search")
        assert sr_all["ok"] is True
        assert sr_all["total_matches"] == 5
        assert sr_all["returned_count"] == 5

        sr_q = plugin.mcp_hub(action="search", query="integers")
        assert sr_q["ok"] is True
        assert sr_q["total_matches"] == 1
        assert sr_q["tools"][0]["tool"] == "add_numbers"

        # Env expansion works inside child process
        r_env = plugin.mcp_hub(action="call", server="mock", tool="echo_env")
        assert r_env["ok"] is True
        assert r_env["output"] == "expanded_ok_42"

        # Normal tool call with arguments
        r_add = plugin.mcp_hub(action="call", server="mock", tool="add_numbers", arguments={"a": 19, "b": 23})
        assert r_add["ok"] is True
        assert r_add["output"] == "42"

        # Secret redaction & max_output_chars truncation
        r_sec = plugin.mcp_hub(
            action="call",
            server="mock",
            tool="secret_leak",
            arguments={"pad": 2500},
            max_output_chars=1000,
        )
        assert r_sec["ok"] is True
        assert r_sec["truncated"] is True
        assert "sk-1234567890abcdef1234567890abcdef" not in r_sec["output"]

        # Upstream isError propagated cleanly
        r_fail = plugin.mcp_hub(action="call", server="mock", tool="fail_tool")
        assert r_fail["ok"] is False
        assert r_fail["upstream_is_error"] is True
        assert "upstream boom" in r_fail["output"]

        # Timeout handling
        r_slow = plugin.mcp_hub(action="call", server="mock", tool="slow_tool", arguments={"sec": 4.0}, timeout_seconds=1.0)
        assert r_slow["ok"] is False
        assert r_slow.get("error_code") == "TIMEOUT"

        # Disabled server rejected
        r_dis = plugin.mcp_hub(action="call", server="disabled_srv", tool="echo_env")
        assert r_dis["ok"] is False
    finally:
        close_all_mcp_hub_sessions(str(state_dir))


def test_reconnect_reloads_config_and_disconnect_kills_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_HUB_ENV_VAL", "ok")
    _, state_dir, _, _, _, plugin = _make_hub_env(tmp_path)
    _write_mock_config(tmp_path, state_dir, description="Version 1")
    try:
        plugin.mcp_hub(action="search", server="mock")
        st1 = plugin.mcp_hub(action="list_servers", include_tools=True)
        m1 = next(s for s in st1["servers"] if s["name"] == "mock")
        assert m1["connected"] is True
        pid1 = int(m1["pid"])
        assert pid1 > 0
        assert "add_numbers" in m1["tools"]

        # Modify config on disk & reconnect
        _write_mock_config(tmp_path, state_dir, description="Version 2")
        rec = plugin.mcp_hub(action="reconnect", server="mock")
        assert rec["ok"] is True
        m2 = rec["reconnected"][0]
        assert m2["description"] == "Version 2"
        pid2 = int(m2["pid"])
        assert pid2 > 0

        # Disconnect kills child process
        disc = plugin.mcp_hub(action="disconnect", server="mock")
        assert disc["ok"] is True
        assert disc["disconnected"] == ["mock"]
        assert not verify_pid_alive(pid2)[0]
    finally:
        close_all_mcp_hub_sessions(str(state_dir))


def test_dispatcher_tier_gating_readonly_and_full_jail_block(tmp_path: Path) -> None:
    ws, state_dir, guard, pm, policy, plugin = _make_hub_env(tmp_path, tier="L3", enabled_packs=())
    _write_mock_config(tmp_path, state_dir)

    dispatcher = KernelDispatcher(policy)
    specs, hooks = build_core_tools(
        guard=guard,
        proc_mgr=pm,
        policy=policy,
        policy_getter=lambda: {
            "prefix": policy.eff_prefix,
            "tier": policy.short_tier_code,
            "workspace": policy.workspace,
            "toolset_profile": policy.toolset_profile,
            "python_path": policy.python_path,
            "enabled_packs": list(policy.enabled_packs),
            "exposed_tools": [sp.base_name for sp in dispatcher.active_tool_specs()],
        },
    )
    dispatcher.register_tools(specs)
    for hk in hooks:
        dispatcher.add_execution_hook(hk)
    dispatcher.register_pack(plugin)

    # Off by default when enabled_packs is empty
    assert "mcp_hub" not in [s.base_name for s in dispatcher.active_tool_specs()]

    # Enable mcp_hub under L1 / L2 -> still hidden
    policy.apply_direct(tier_key="L1", enabled_packs=["mcp_hub"])
    assert "mcp_hub" not in [s.base_name for s in dispatcher.active_tool_specs()]
    assert "mcp_hub" not in [s.base_name for s in dispatcher.active_tool_specs(readonly_only=True)]

    policy.apply_direct(tier_key="L2", enabled_packs=["mcp_hub"])
    assert "mcp_hub" not in [s.base_name for s in dispatcher.active_tool_specs()]

    # Enable under L3 -> exposed and callable
    policy.apply_direct(tier_key="L3", enabled_packs=["mcp_hub"])
    assert "mcp_hub" in [s.base_name for s in dispatcher.active_tool_specs()]
    assert "mcp_hub" not in [s.base_name for s in dispatcher.active_tool_specs(readonly_only=True)]

    raw_ok = asyncio.run(dispatcher.call_tool_raw("mcp_hub", {"action": "list_servers"}))
    payload_ok = raw_ok[0] if isinstance(raw_ok, tuple) else raw_ok
    if isinstance(payload_ok, list) and payload_ok and hasattr(payload_ok[0], "text"):
        payload_ok = json.loads(payload_ok[0].text)
    assert payload_ok["ok"] is True

    # Blocked under full_jail + allow_native_shell=False inside plugin guard
    with session_confinement_scope(
        {
            "session_id": "s-jail-hub",
            "lock_mode": "full_jail",
            "locked_roots": [str(ws)],
            "max_tier": "L3",
            "allow_native_shell": False,
        }
    ):
        payload_blk = plugin.mcp_hub(action="list_servers")
    assert payload_blk["ok"] is False
    assert payload_blk["error_code"] == "ERR_SESSION_DIRECTORY_LOCKED"


def test_cli_and_config_parse_pack_mcp_hub() -> None:
    assert parse_pack_spec("mcp_hub") == ("mcp_hub",)
    assert parse_pack_spec("external_mcp") == ("mcp_hub",)
    assert "mcp_hub" in parse_pack_spec("all")
    assert "mcp_hub" in UNTRUSTED_EXTERNAL_TOOLS


def test_concurrent_lazy_connect_spawns_single_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("MY_HUB_ENV_VAL", "ok")
    _, state_dir, _, _, _, plugin = _make_hub_env(tmp_path)
    _write_mock_config(tmp_path, state_dir)
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [
                pool.submit(
                    plugin.mcp_hub,
                    action="call",
                    server="mock",
                    tool="add_numbers",
                    arguments={"a": i, "b": 1},
                )
                for i in range(4)
            ]
            results = [f.result() for f in futs]
        assert [r["ok"] for r in results] == [True, True, True, True]
        assert [r["output"] for r in results] == ["1", "2", "3", "4"]
        st = plugin.mcp_hub(action="list_servers")
        m_row = next(s for s in st["servers"] if s["name"] == "mock")
        assert m_row["connected"] is True
        assert m_row["pid"] > 0
    finally:
        close_all_mcp_hub_sessions(str(state_dir))


def test_invalid_arguments_rejected_and_json_string_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_HUB_ENV_VAL", "ok")
    _, state_dir, _, _, _, plugin = _make_hub_env(tmp_path)
    _write_mock_config(tmp_path, state_dir)
    try:
        r_bad = plugin.mcp_hub(action="call", server="mock", tool="add_numbers", arguments=[1, 2])  # type: ignore[arg-type]
        assert r_bad["ok"] is False
        assert r_bad["error_code"] == "INVALID_PARAMETER"

        r_str = plugin.mcp_hub(action="call", server="mock", tool="add_numbers", arguments='{"a": 5, "b": 7}')  # type: ignore[arg-type]
        assert r_str["ok"] is True
        assert r_str["output"] == "12"
    finally:
        close_all_mcp_hub_sessions(str(state_dir))


def test_compact_schema_and_stderr_env_secret_scrubbing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cosmos_mcp.packs.mcp_hub import _compact_input_schema

    big_schema = {
        "type": "object",
        "required": ["alpha"],
        "properties": {
            "alpha": {"type": "string", "description": "d" * 3500},
            "beta": {"type": "integer", "description": "count"},
        },
    }
    compacted = _compact_input_schema(big_schema, None, max_chars=2000)
    assert compacted.get("_schema_compacted") is True
    assert len(compacted["properties"]["alpha"]["description"]) <= 120

    crash_script = tmp_path / "crash_mcp.py"
    crash_script.write_text(
        "import os, sys\n"
        "sys.stderr.write('boom secret=' + os.environ.get('MY_CRASH_TOK', '') + '\\n')\n"
        "sys.stderr.flush()\n"
        "sys.exit(2)\n",
        encoding="utf-8",
    )
    secret_val = "super_unique_env_secret_987654"
    monkeypatch.setenv("MY_CRASH_TOK_ENV", secret_val)
    _, state_dir, _, _, _, plugin = _make_hub_env(tmp_path)
    cfg_dir = state_dir / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "mcp_servers.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "crash": {
                        "command": sys.executable,
                        "args": ["-u", str(crash_script)],
                        "env": {"MY_CRASH_TOK": "${MY_CRASH_TOK_ENV}"},
                        "enabled": True,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    try:
        r_rec = plugin.mcp_hub(action="reconnect", server="crash")
        assert r_rec["ok"] is False
        err_txt = str(r_rec["errors"].get("crash") or "")
        assert secret_val not in err_txt
        assert "[REDACTED_MCP_ENV]" in err_txt
    finally:
        close_all_mcp_hub_sessions(str(state_dir))


def test_guard_blocks_writing_mcp_servers_json_even_in_l4(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    state_dir = tmp_path / "state"
    ws.mkdir(parents=True, exist_ok=True)
    (state_dir / "config").mkdir(parents=True, exist_ok=True)
    guard_l4 = WorkspaceGuard(
        workspace_roots=[ws],
        restrict_to_workspace=False,
        state_root=state_dir,
        tool_prefix="pc",
    )
    err = guard_l4.check_path_access(state_dir / "config" / "mcp_servers.json", mode="write")
    assert err is not None
