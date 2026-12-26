from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import time
from typing import Any, Dict, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from cosmos_mcp.core import exec as exec_ops  # noqa: E402
from cosmos_mcp.core.config import DEFAULT_CORE_TOOLS, LiveRuntimePolicy  # noqa: E402
from cosmos_mcp.core.guard import (  # noqa: E402
    ERR_SESSION_DIRECTORY_LOCKED,
    ERR_SESSION_SHELL_DISABLED,
    WorkspaceGuard,
    session_confinement_scope,
)
from cosmos_mcp.core.proc import ProcessManager  # noqa: E402
from cosmos_mcp.protocol.dispatcher import KernelDispatcher  # noqa: E402
from cosmos_mcp.protocol.tools import build_core_tools  # noqa: E402


def _build_dispatcher(
    ws_dir: Path,
    state_dir: Path,
    *,
    tier: str = "tier3_workspace_dev",
) -> Tuple[LiveRuntimePolicy, KernelDispatcher, WorkspaceGuard, ProcessManager]:
    guard = WorkspaceGuard(
        workspace_roots=[ws_dir],
        restrict_to_workspace=(tier != "tier4_full_power"),
        state_root=state_dir,
        tool_prefix="pc",
    )
    proc_mgr = ProcessManager(guard=guard, state_root=state_dir)
    cfg_path = state_dir / "config" / "service.json"
    policy = LiveRuntimePolicy(
        tier_key=tier,
        workspace_roots=[ws_dir],
        cfg_path=cfg_path,
        state_root=state_dir,
        guard=guard,
    )
    policy.apply_direct(tier_key=tier)
    guard.policy = policy
    dispatcher = KernelDispatcher(policy)
    specs, hooks = build_core_tools(
        guard=guard,
        proc_mgr=proc_mgr,
        policy=policy,
        policy_getter=lambda: {
            "prefix": policy.eff_prefix,
            "tier": policy.short_tier_code,
            "workspace": policy.workspace,
            "toolset_profile": policy.toolset_profile,
            "python_path": policy.python_path,
            "exposed_tools": [sp.base_name for sp in dispatcher.active_tool_specs()],
        },
    )
    dispatcher.register_tools(specs)
    for hk in hooks:
        dispatcher.add_execution_hook(hk)
    return policy, dispatcher, guard, proc_mgr


def _cleanup_job(pm: ProcessManager, jid: str) -> None:
    if jid:
        try:
            pm.manage_bg_command(action="kill", job_id=jid)
        except Exception:
            pass


def test_schema_keeps_16_core_tools_and_l1_l2_readonly_projection(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    _policy, disp_l3, _guard, _pm = _build_dispatcher(ws_dir, tmp_path / "state_l3", tier="tier3_workspace_dev")

    assert len(DEFAULT_CORE_TOOLS) == 18
    l3_tools = {t["name"]: t for t in disp_l3.list_tool_dicts()}
    bg_l3 = l3_tools["pc_bg_command"]["inputSchema"]["properties"]
    assert "send_input" in bg_l3["action"]["enum"]
    for key in (
        "interactive",
        "use_pty",
        "input",
        "append_newline",
        "eof",
        "interrupt",
        "cursor",
        "wait_for_pattern",
        "idle_ms",
        "strip_ansi",
    ):
        assert key in bg_l3, f"Missing schema key `{key}` on bg_command"

    for tier_key in ("L1", "L2"):
        _pol_ro, disp_ro, _g_ro, _pm_ro = _build_dispatcher(ws_dir, tmp_path / f"state_{tier_key}", tier=tier_key)
        ro_tools = {t["name"]: t for t in disp_ro.list_tool_dicts()}
        assert ro_tools["pc_bg_command"]["inputSchema"]["properties"]["action"]["enum"] == [
            "status",
            "list",
            "check_update",
        ]
        res, _is_err = asyncio.run(
            disp_ro.call_tool_raw(
                "pc_bg_command",
                {"action": "send_input", "job_id": "bg_fake", "input": "echo hi"},
            )
        )
        assert res["ok"] is False
        assert res.get("error_code") == "ERR_READONLY_ACTION_BLOCKED"
        assert res.get("blocked_by_permission_tier") is True


def test_interactive_python_repl_multi_turn_pattern_cursor_and_eof(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    guard = WorkspaceGuard(workspace_roots=[ws_dir], restrict_to_workspace=True, state_root=tmp_path / "state")
    pm = ProcessManager(guard=guard, state_root=tmp_path / "state")

    jid = ""
    try:
        start_res = exec_ops.bg_command(
            action="start",
            command=f'"{sys.executable}" -u -i',
            cwd=ws_dir,
            interactive=True,
            wait_for_pattern=">>>",
            wait_seconds=6.0,
            proc_mgr=pm,
            guard=guard,
        )
        assert start_res["ok"] is True, start_res
        assert start_res["interactive"] is True
        assert start_res["interactive_mode"] in ("pipe", "pty")
        assert start_res["stdin_open"] is True
        assert start_res["pattern_matched"] is True
        assert "log_path" in start_res and "log_file" in start_res
        assert "log_tail" in start_res and "tail" in start_res
        jid = start_res["job_id"]

        r1 = exec_ops.bg_command(
            action="send_input",
            job_id=jid,
            input='print("ALPHA_" + str(20 + 22))',
            wait_for_pattern="ALPHA_42",
            wait_seconds=6.0,
            proc_mgr=pm,
            guard=guard,
        )
        assert r1["ok"] is True, r1
        assert r1["pattern_matched"] is True
        assert "ALPHA_42" in r1["delta_output"]
        assert r1["output_cursor"] > 0
        assert r1["bytes_written"] > 0

        r2 = exec_ops.bg_command(
            action="send_input",
            job_id=jid,
            input='print("BETA_99")',
            wait_for_pattern="BETA_99",
            wait_seconds=6.0,
            proc_mgr=pm,
            guard=guard,
        )
        assert r2["ok"] is True, r2
        assert r2["pattern_matched"] is True
        assert "BETA_99" in r2["delta_output"]
        assert "ALPHA_42" not in r2["delta_output"]
        assert r2["output_cursor"] > r1["output_cursor"]

        r_eof = exec_ops.bg_command(
            action="send_input",
            job_id=jid,
            input="",
            eof=True,
            wait_seconds=5.0,
            proc_mgr=pm,
            guard=guard,
        )
        assert r_eof["ok"] is True, r_eof
        assert r_eof["eof_sent"] is True
        assert r_eof["running"] is False
        assert r_eof["exit_code"] == 0
    finally:
        _cleanup_job(pm, jid)


def test_interactive_idle_ms_ansi_strip_and_status_cursor(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    script = ws_dir / "echo_ansi.py"
    script.write_text(
        "import sys, time\n"
        "sys.stdout.write('\\x1b[32mREADY>\\x1b[0m\\n')\n"
        "sys.stdout.flush()\n"
        "while True:\n"
        "    line = sys.stdin.readline()\n"
        "    if not line:\n"
        "        break\n"
        "    time.sleep(0.05)\n"
        "    sys.stdout.write('GOT:' + line.strip() + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    guard = WorkspaceGuard(workspace_roots=[ws_dir], restrict_to_workspace=True, state_root=tmp_path / "state")
    pm = ProcessManager(guard=guard, state_root=tmp_path / "state")

    jid = ""
    try:
        start_res = exec_ops.bg_command(
            action="start",
            command=f'"{sys.executable}" -u "{script}"',
            cwd=ws_dir,
            interactive=True,
            wait_for_pattern="READY>",
            wait_seconds=5.0,
            strip_ansi=True,
            proc_mgr=pm,
            guard=guard,
        )
        assert start_res["ok"] is True, start_res
        assert "READY>" in start_res["delta_output"]
        assert "\x1b[" not in start_res["delta_output"]
        jid = start_res["job_id"]
        cur0 = start_res["output_cursor"]

        t0 = time.monotonic()
        r_send = exec_ops.bg_command(
            action="send_input",
            job_id=jid,
            input="hello_world",
            idle_ms=200,
            wait_seconds=5.0,
            strip_ansi=True,
            proc_mgr=pm,
            guard=guard,
        )
        elapsed = time.monotonic() - t0
        assert r_send["ok"] is True, r_send
        assert r_send["idle_settled"] is True
        assert elapsed < 4.0
        assert "GOT:hello_world" in r_send["delta_output"]

        st = exec_ops.bg_command(
            action="status",
            job_id=jid,
            cursor=cur0,
            strip_ansi=True,
            proc_mgr=pm,
            guard=guard,
        )
        assert st["ok"] is True
        assert "GOT:hello_world" in st["delta_output"]
        assert "READY>" not in st["delta_output"]

        k = exec_ops.bg_command(action="kill", job_id=jid, proc_mgr=pm, guard=guard)
        assert k["ok"] is True
        assert k["running"] is False
    finally:
        _cleanup_job(pm, jid)


def test_interactive_default_shell_empty_command_and_kill(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    guard = WorkspaceGuard(workspace_roots=[ws_dir], restrict_to_workspace=True, state_root=tmp_path / "state")
    pm = ProcessManager(guard=guard, state_root=tmp_path / "state")

    jid = ""
    try:
        st = exec_ops.bg_command(
            action="start",
            command="",
            cwd=ws_dir,
            interactive=True,
            wait_seconds=0.0,
            proc_mgr=pm,
            guard=guard,
        )
        assert st["ok"] is True, st
        assert st["interactive"] is True
        assert st["running"] is True
        jid = st["job_id"]

        r = exec_ops.bg_command(
            action="send_input",
            job_id=jid,
            input="echo SHELL_PING_OK",
            wait_for_pattern="SHELL_PING_OK",
            wait_seconds=6.0,
            proc_mgr=pm,
            guard=guard,
        )
        assert r["ok"] is True, r
        assert r["pattern_matched"] is True
        assert "SHELL_PING_OK" in r["delta_output"]

        k = exec_ops.bg_command(action="kill", job_id=jid, proc_mgr=pm, guard=guard)
        assert k["ok"] is True
        assert k["running"] is False
    finally:
        _cleanup_job(pm, jid)


def test_send_input_security_guardrails_and_session_locks(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    _policy, disp, guard, pm = _build_dispatcher(ws_dir, tmp_path / "state", tier="tier4_full_power")

    jid = ""
    try:
        st = exec_ops.bg_command(
            action="start",
            command=f'"{sys.executable}" -u -i',
            cwd=ws_dir,
            interactive=True,
            wait_for_pattern=">>>",
            wait_seconds=5.0,
            proc_mgr=pm,
            guard=guard,
        )
        assert st["ok"] is True, st
        jid = st["job_id"]

        # 1) Destructive command blocked inside send_input (single-line & multiline)
        blk_destr = exec_ops.bg_command(
            action="send_input",
            job_id=jid,
            input="rm -rf /",
            proc_mgr=pm,
            guard=guard,
        )
        assert blk_destr["ok"] is False
        assert blk_destr.get("blocked_by_guardrail") is True

        blk_multi = exec_ops.bg_command(
            action="send_input",
            job_id=jid,
            input="echo ok\nrm -rf /",
            proc_mgr=pm,
            guard=guard,
        )
        assert blk_multi["ok"] is False
        assert blk_multi.get("blocked_by_guardrail") is True

        # 2) allow_native_shell=False blocks send_input
        with session_confinement_scope(
            {"session_id": "s_noshell", "lock_mode": "unlocked", "allow_native_shell": False}
        ):
            blk_sh = exec_ops.bg_command(
                action="send_input",
                job_id=jid,
                input="print(1)",
                proc_mgr=pm,
                guard=guard,
            )
            assert blk_sh["ok"] is False
            assert blk_sh.get("blocked_by_guardrail") is True
            assert blk_sh.get("error_code") == ERR_SESSION_SHELL_DISABLED

        # 3) full_jail blocks send_input to a job outside locked_roots
        with session_confinement_scope(
            {
                "session_id": "s_jail",
                "lock_mode": "full_jail",
                "locked_roots": [str(other_dir)],
                "allow_native_shell": True,
            }
        ):
            blk_jail = exec_ops.bg_command(
                action="send_input",
                job_id=jid,
                input="print(2)",
                proc_mgr=pm,
                guard=guard,
            )
            assert blk_jail["ok"] is False
            assert blk_jail.get("blocked_by_guardrail") is True
            assert blk_jail.get("error_code") == ERR_SESSION_DIRECTORY_LOCKED

        # 3b) allow_native_shell=False blocks omitting action with command=... at dispatcher layer
        from cosmos_mcp.core.config import resolve_mixed_tool_effective_action
        from unittest.mock import patch as _mock_patch

        assert resolve_mixed_tool_effective_action("bg_command", {"command": "echo hi"}) == "start"
        with _mock_patch(
            "cosmos_mcp.protocol.dispatcher.compat_get_session_security_profile",
            return_value={
                "session_id": "s_noshell_implicit",
                "lock_mode": "unlocked",
                "locked_roots": [],
                "allow_native_shell": False,
                "max_tier": "inherit",
            },
        ):
            blk_imp, _ = asyncio.run(
                disp.call_tool_raw(
                    "pc_bg_command",
                    {"command": "echo hi", "session_id": "s_noshell_implicit"},
                )
            )
            assert blk_imp["ok"] is False
            assert blk_imp.get("error_code") == ERR_SESSION_SHELL_DISABLED

        # 4) /mcp/readonly blocks send_input via dispatcher
        ro_res, _ro_err = asyncio.run(
            disp.call_tool_raw(
                "pc_bg_command",
                {"action": "send_input", "job_id": jid, "input": "print(3)"},
                readonly_only=True,
            )
        )
        assert ro_res["ok"] is False
        assert ro_res.get("error_code") == "ERR_READONLY_ACTION_BLOCKED"
        assert ro_res.get("blocked_by_readonly_endpoint") is True
    finally:
        _cleanup_job(pm, jid)


def test_interactive_edge_cases_non_interactive_detached_invalid_regex_and_win32_pty_fallback(
    tmp_path: Path,
) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    guard = WorkspaceGuard(workspace_roots=[ws_dir], restrict_to_workspace=True, state_root=tmp_path / "state")
    pm = ProcessManager(guard=guard, state_root=tmp_path / "state")

    non_i_jid = ""
    i_jid = ""
    try:
        # 1) Non-interactive job rejects send_input
        non_i = exec_ops.bg_command(
            action="start",
            command=f'"{sys.executable}" -B -c "import time; time.sleep(10)"',
            cwd=ws_dir,
            interactive=False,
            proc_mgr=pm,
            guard=guard,
        )
        assert non_i["ok"] is True
        non_i_jid = non_i["job_id"]
        ni_send = exec_ops.bg_command(
            action="send_input",
            job_id=non_i_jid,
            input="hello",
            proc_mgr=pm,
            guard=guard,
        )
        assert ni_send["ok"] is False
        assert ni_send["error_code"] == "ERR_JOB_NOT_INTERACTIVE"

        # 2) Interactive with use_pty=True falls back gracefully on Windows
        i_res = exec_ops.bg_command(
            action="start",
            command=f'"{sys.executable}" -u -i',
            cwd=ws_dir,
            interactive=True,
            use_pty=True,
            wait_for_pattern=">>>",
            wait_seconds=5.0,
            proc_mgr=pm,
            guard=guard,
        )
        assert i_res["ok"] is True, i_res
        i_jid = i_res["job_id"]
        if sys.platform == "win32":
            assert i_res["interactive_mode"] == "pipe"
            assert i_res["pty_fallback"] == "win32_pipe"

        # 3) Invalid regex rejected before sending input
        bad_re = exec_ops.bg_command(
            action="send_input",
            job_id=i_jid,
            input='print("SHOULD_NOT_RUN")',
            wait_for_pattern="[unclosed",
            proc_mgr=pm,
            guard=guard,
        )
        assert bad_re["ok"] is False
        assert bad_re["error_code"] == "INVALID_PATTERN"

        # 4) Simulated daemon restart detaches stdin handle
        pm._live_bg_handles.clear()
        det = exec_ops.bg_command(
            action="send_input",
            job_id=i_jid,
            input="print(1)",
            proc_mgr=pm,
            guard=guard,
        )
        assert det["ok"] is False
        assert det["error_code"] == "ERR_INTERACTIVE_STDIN_DETACHED"

        st_det = exec_ops.bg_command(action="status", job_id=i_jid, proc_mgr=pm, guard=guard)
        assert st_det["ok"] is True
        k_det = exec_ops.bg_command(action="kill", job_id=i_jid, proc_mgr=pm, guard=guard)
        assert k_det["ok"] is True
    finally:
        _cleanup_job(pm, non_i_jid)
        _cleanup_job(pm, i_jid)


def test_interactive_zero_wait_and_windows_safe_interrupt(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    guard = WorkspaceGuard(workspace_roots=[ws_dir], restrict_to_workspace=True, state_root=tmp_path / "state")
    pm = ProcessManager(guard=guard, state_root=tmp_path / "state")

    jid = ""
    try:
        st = exec_ops.bg_command(
            action="start",
            command=f'"{sys.executable}" -u -i',
            cwd=ws_dir,
            interactive=True,
            wait_for_pattern=">>>",
            wait_seconds=5.0,
            proc_mgr=pm,
            guard=guard,
        )
        assert st["ok"] is True, st
        jid = st["job_id"]

        # wait_seconds=-1 returns immediately without hitting the default 1s wait
        t0 = time.monotonic()
        r_now = exec_ops.bg_command(
            action="send_input",
            job_id=jid,
            input="import time; time.sleep(0.2); print('ASYNC_DONE')",
            wait_seconds=-1,
            proc_mgr=pm,
            guard=guard,
        )
        assert r_now["ok"] is True, r_now
        assert (time.monotonic() - t0) < 0.6
        assert r_now["waited_seconds"] <= 0.15

        # interrupt=True on Windows pipe mode must NOT kill self/console and reports safely
        r_int = exec_ops.bg_command(
            action="send_input",
            job_id=jid,
            interrupt=True,
            wait_seconds=-1,
            proc_mgr=pm,
            guard=guard,
        )
        assert r_int["ok"] is True, r_int
        if sys.platform == "win32":
            assert r_int["interrupted"] is False
            assert r_int.get("interrupt_note")
    finally:
        _cleanup_job(pm, jid)
