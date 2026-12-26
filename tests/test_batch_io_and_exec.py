from __future__ import annotations

import asyncio
import json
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
from cosmos_mcp.core import fs as file_ops  # noqa: E402
from cosmos_mcp.core.config import DEFAULT_CORE_TOOLS, LiveRuntimePolicy  # noqa: E402
from cosmos_mcp.core.guard import WorkspaceGuard  # noqa: E402
from cosmos_mcp.core.proc import ProcessManager  # noqa: E402
from cosmos_mcp.protocol.dispatcher import KernelDispatcher  # noqa: E402
from cosmos_mcp.protocol.tools import build_core_tools  # noqa: E402


def _build_dispatcher(
    ws_dir: Path,
    state_dir: Path,
    *,
    tier: str = "tier3_workspace_dev",
    strict_unread_guard: bool = False,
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
    policy.strict_unread_guard = strict_unread_guard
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


def _py_cmd(snippet: str) -> str:
    return f'"{sys.executable}" -B -c "{snippet}"'


def test_schema_keeps_16_core_tools_and_exposes_batch_params(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    _policy, dispatcher, _guard, _pm = _build_dispatcher(ws_dir, tmp_path / "state")

    assert len(DEFAULT_CORE_TOOLS) == 17
    tools = {t["name"]: t for t in dispatcher.list_tool_dicts()}
    assert len(tools) == 17

    read_props = tools["pc_read_file"]["inputSchema"]["properties"]
    assert "items" in read_props
    assert "max_total_chars" in read_props
    assert "path" not in (tools["pc_read_file"]["inputSchema"].get("required") or [])

    write_props = tools["pc_write_file"]["inputSchema"]["properties"]
    assert "files" in write_props
    assert "atomic" in write_props
    assert "path" not in (tools["pc_write_file"]["inputSchema"].get("required") or [])

    edit_props = tools["pc_edit_file"]["inputSchema"]["properties"]
    for k in ("verify_command", "verify_cwd", "verify_timeout_seconds", "rollback_on_fail"):
        assert k in edit_props

    run_props = tools["pc_run_command"]["inputSchema"]["properties"]
    for k in ("commands", "mode", "fail_fast"):
        assert k in run_props
    assert "command" not in (tools["pc_run_command"]["inputSchema"].get("required") or [])

    bg_props = tools["pc_bg_command"]["inputSchema"]["properties"]
    assert "job_ids" in bg_props
    assert "wait_mode" in bg_props


def test_read_file_batch_fair_quota_error_isolation_and_read_tracking(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET_OUTSIDE\n", encoding="utf-8")

    small_a = ws_dir / "small_a.py"
    small_a.write_text("def alpha():\n    return 1\n", encoding="utf-8")

    small_b = ws_dir / "small_b.py"
    small_b.write_text("def beta():\n    return 2\n", encoding="utf-8")

    huge_c = ws_dir / "huge_c.txt"
    huge_c.write_text("\n".join(f"line_{i:04d}_" + ("X" * 40) for i in range(120)) + "\n", encoding="utf-8")

    _policy, dispatcher, _guard, _pm = _build_dispatcher(
        ws_dir,
        tmp_path / "state",
        strict_unread_guard=True,
    )

    res, is_err = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_read_file",
            {
                "items": [
                    {"path": str(small_a)},
                    {"path": str(huge_c)},
                    {"path": str(small_b), "symbol": "beta"},
                    {"path": str(ws_dir / "missing.txt")},
                    {"path": str(outside)},
                ],
                "max_total_chars": 1200,
                "caller": "batch_session_1",
            },
        )
    )
    assert not is_err
    assert res["ok"] is True
    assert res["batch"] is True
    assert res["count"] == 5
    assert res["ok_count"] == 3
    assert res["error_count"] == 2
    assert res["truncated_count"] == 1

    by_idx = {r["index"]: r for r in res["results"]}
    # Short files are preserved intact while the large file is fair-quota truncated
    assert by_idx[0]["ok"] is True
    assert "def alpha" in by_idx[0]["content"]
    assert by_idx[0]["truncated"] is False

    assert by_idx[1]["ok"] is True
    assert by_idx[1]["truncated"] is True
    assert by_idx[1]["truncated_by"] == "batch_fair_quota"
    assert "next_start_line" in by_idx[1]

    assert by_idx[2]["ok"] is True
    assert "def beta" in by_idx[2]["content"]
    assert by_idx[2]["truncated"] is False

    # Missing and outside-workspace files fail individually without aborting the batch
    assert by_idx[3]["ok"] is False
    assert by_idx[4]["ok"] is False
    assert by_idx[4].get("blocked_by_guardrail") is True

    # Because batch read recorded small_a and small_b as read, strict_unread_guard allows overwriting small_a
    wr_res, wr_err = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_write_file",
            {
                "path": str(small_a),
                "content": "def alpha():\n    return 100\n",
                "caller": "batch_session_1",
            },
        )
    )
    assert not wr_err
    assert wr_res["ok"] is True
    assert "100" in small_a.read_text(encoding="utf-8")


def test_write_file_batch_atomic_commit_and_rollback(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    existing = ws_dir / "existing.py"
    existing.write_text("VALUE = 1\n", encoding="utf-8")

    _policy, dispatcher, _guard, _pm = _build_dispatcher(ws_dir, tmp_path / "state")

    # 1) Atomic batch succeeds across both new and existing files
    new_f1 = ws_dir / "pkg" / "mod_a.py"
    new_f2 = ws_dir / "pkg" / "mod_b.py"
    ok_res, is_err = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_write_file",
            {
                "files": [
                    {"path": str(existing), "content": "VALUE = 2\n", "overwrite_unread": True},
                    {"path": str(new_f1), "content": "def f1():\n    return 1\n"},
                    {"path": str(new_f2), "content": "def f2():\n    return 2\n"},
                ],
                "atomic": True,
                "caller": "writer_1",
            },
        )
    )
    assert not is_err
    assert ok_res["ok"] is True
    assert ok_res["batch"] is True
    assert ok_res["atomic"] is True
    assert ok_res["files_written"] == 3
    assert existing.read_text(encoding="utf-8") == "VALUE = 2\n"
    assert new_f1.exists() and new_f2.exists()

    # 2) Atomic batch rolls back modified existing files AND deletes newly created files when a later file fails syntax check
    ephemeral_new = ws_dir / "pkg" / "should_be_removed.py"
    broken_py = ws_dir / "pkg" / "broken.py"
    fail_res, _ = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_write_file",
            {
                "files": [
                    {"path": str(existing), "content": "VALUE = 999\n", "overwrite_unread": True},
                    {"path": str(ephemeral_new), "content": "OK = True\n"},
                    {"path": str(broken_py), "content": "def bad(:\n    pass\n"},
                ],
                "atomic": True,
                "caller": "writer_1",
            },
        )
    )
    assert fail_res["ok"] is False
    assert fail_res["rolled_back_all"] is True
    assert fail_res["failed_index"] == 2
    assert existing.read_text(encoding="utf-8") == "VALUE = 2\n"
    assert not ephemeral_new.exists()
    assert not broken_py.exists()

    # 3) Non-atomic best-effort mode keeps valid writes while reporting the failed item
    kept_new = ws_dir / "pkg" / "kept_partial.py"
    na_res, _ = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_write_file",
            {
                "files": [
                    {"path": str(kept_new), "content": "KEPT = True\n"},
                    {"path": str(broken_py), "content": "def still_bad(:\n"},
                ],
                "atomic": False,
                "caller": "writer_1",
            },
        )
    )
    assert na_res["ok"] is False
    assert na_res["atomic"] is False
    assert na_res["ok_count"] == 1
    assert na_res["error_count"] == 1
    assert kept_new.exists()
    assert not broken_py.exists()


def test_write_file_batch_strict_unread_guard(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    unread_f = ws_dir / "unread.txt"
    unread_f.write_text("original content\n", encoding="utf-8")
    new_f = ws_dir / "fresh.txt"

    _policy, dispatcher, _guard, _pm = _build_dispatcher(
        ws_dir,
        tmp_path / "state",
        strict_unread_guard=True,
    )

    blocked_res, _ = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_write_file",
            {
                "files": [
                    {"path": str(new_f), "content": "brand new\n"},
                    {"path": str(unread_f), "content": "clobbered\n"},
                ],
                "caller": "strict_session",
            },
        )
    )
    assert blocked_res["ok"] is False
    assert unread_f.read_text(encoding="utf-8") == "original content\n"
    assert not new_f.exists()


def test_edit_file_verify_command_pass_fail_rollback_and_l2_gate(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    mod_a = ws_dir / "mod_a.py"
    mod_b = ws_dir / "mod_b.py"
    mod_a.write_text("X = 1\n", encoding="utf-8")
    mod_b.write_text("Y = 2\n", encoding="utf-8")

    policy, dispatcher, _guard, _pm = _build_dispatcher(ws_dir, tmp_path / "state")

    # 1) Cross-file edits + passing verify_command commits cleanly
    pass_res, is_err = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_edit_file",
            {
                "edits": [
                    {"path": str(mod_a), "old_text": "X = 1", "new_text": "X = 10"},
                    {"path": str(mod_b), "old_text": "Y = 2", "new_text": "Y = 20"},
                ],
                "verify_command": _py_cmd("import mod_a, mod_b; assert mod_a.X + mod_b.Y == 30"),
                "verify_cwd": str(ws_dir),
                "rollback_on_fail": True,
                "caller": "editor_1",
            },
        )
    )
    assert not is_err
    assert pass_res["ok"] is True
    assert pass_res["verify_passed"] is True
    assert mod_a.read_text(encoding="utf-8") == "X = 10\n"
    assert mod_b.read_text(encoding="utf-8") == "Y = 20\n"

    # 2) Failing verify_command with rollback_on_fail=True automatically restores BOTH files
    rb_res, _ = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_edit_file",
            {
                "edits": [
                    {"path": str(mod_a), "old_text": "X = 10", "new_text": "X = 99"},
                    {"path": str(mod_b), "old_text": "Y = 20", "new_text": "Y = 88"},
                ],
                "verify_command": _py_cmd("import mod_a, mod_b; assert mod_a.X + mod_b.Y == 30"),
                "verify_cwd": str(ws_dir),
                "rollback_on_fail": True,
                "caller": "editor_1",
            },
        )
    )
    assert rb_res["ok"] is False
    assert rb_res["verify_passed"] is False
    assert rb_res["rolled_back_on_verify_fail"] is True
    assert rb_res["rolled_back_all"] is True
    assert len(rb_res["rolled_back_paths"]) == 2
    assert mod_a.read_text(encoding="utf-8") == "X = 10\n"
    assert mod_b.read_text(encoding="utf-8") == "Y = 20\n"

    # 3) Failing verify_command with rollback_on_fail=False keeps edits and reports ok=False
    keep_res, _ = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_edit_file",
            {
                "path": str(mod_a),
                "old_text": "X = 10",
                "new_text": "X = 11",
                "verify_command": _py_cmd("import sys; sys.exit(2)"),
                "verify_cwd": str(ws_dir),
                "rollback_on_fail": False,
                "caller": "editor_1",
            },
        )
    )
    assert keep_res["ok"] is False
    assert keep_res["verify_passed"] is False
    assert keep_res["rolled_back_on_verify_fail"] is False
    assert mod_a.read_text(encoding="utf-8") == "X = 11\n"

    # 4) In L2 (edit-only, no command execution), verify_command is blocked BEFORE touching files
    policy.apply_direct(tier_key="L2")
    l2_res, _ = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_edit_file",
            {
                "path": str(mod_a),
                "old_text": "X = 11",
                "new_text": "X = 555",
                "verify_command": _py_cmd("print('should not run')"),
                "caller": "editor_1",
            },
        )
    )
    assert l2_res["ok"] is False
    assert l2_res.get("blocked_by_guardrail") is True
    assert l2_res.get("error_code") == "ERR_TIER_DENIED"
    assert mod_a.read_text(encoding="utf-8") == "X = 11\n"

    # 5) patch_text Add File rolls back newly created file when verify_command fails
    policy.apply_direct(tier_key="L3")
    added_file = ws_dir / "added_on_patch.py"
    patch_res, _ = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_edit_file",
            {
                "patch_text": (
                    "*** Begin Patch\n"
                    f"*** Add File: {added_file.name}\n"
                    "+VALUE = 999\n"
                    "*** End Patch\n"
                ),
                "verify_command": _py_cmd("import sys; sys.exit(3)"),
                "verify_cwd": str(ws_dir),
                "rollback_on_fail": True,
                "caller": "editor_1",
            },
        )
    )
    assert patch_res["ok"] is False
    assert patch_res["verify_passed"] is False
    assert patch_res["rolled_back_on_verify_fail"] is True
    assert not added_file.exists()


def test_run_command_batch_parallel_sequential_and_fail_fast(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    sub_dir = ws_dir / "sub"
    sub_dir.mkdir()
    marker = ws_dir / "should_not_exist.txt"

    _policy, dispatcher, _guard, _pm = _build_dispatcher(ws_dir, tmp_path / "state")

    # 1) Parallel batch executes concurrently and returns all outputs
    par_res, is_err = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_run_command",
            {
                "commands": [
                    {"id": "first", "command": _py_cmd("print('A_OK')")},
                    {"id": "second", "command": _py_cmd("import os; print(os.path.basename(os.getcwd()))"), "cwd": str(sub_dir)},
                ],
                "mode": "parallel",
                "cwd": str(ws_dir),
                "caller": "exec_1",
            },
        )
    )
    assert not is_err
    assert par_res["ok"] is True
    assert par_res["batch"] is True
    assert par_res["all_passed"] is True
    assert par_res["passed_count"] == 2
    assert par_res["failed_count"] == 0
    assert "A_OK" in par_res["results"][0]["stdout"]
    assert "sub" in par_res["results"][1]["stdout"]

    # 2) Sequential mode with fail_fast=True skips remaining commands after failure
    seq_res, _ = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_run_command",
            {
                "commands": [
                    {"id": "step1", "command": _py_cmd("print('STEP1')")},
                    {"id": "step2", "command": _py_cmd("import sys; sys.exit(3)")},
                    {"id": "step3", "command": _py_cmd(f"open({str(marker)!r}, 'w').write('RAN')")},
                ],
                "mode": "sequential",
                "fail_fast": True,
                "cwd": str(ws_dir),
                "caller": "exec_1",
            },
        )
    )
    assert seq_res["ok"] is False
    assert seq_res["all_passed"] is False
    assert seq_res["passed_count"] == 1
    assert seq_res["failed_count"] == 1
    assert seq_res["skipped_count"] == 1
    assert seq_res["results"][2]["skipped"] is True
    assert not marker.exists()

    # 3) Sequential mode with fail_fast=False runs all steps despite middle failure
    seq_no_ff, _ = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_run_command",
            {
                "commands": [
                    {"id": "step1", "command": _py_cmd("import sys; sys.exit(1)")},
                    {"id": "step2", "command": _py_cmd("print('RAN_AFTER_FAIL')")},
                ],
                "mode": "sequential",
                "fail_fast": False,
                "cwd": str(ws_dir),
                "caller": "exec_1",
            },
        )
    )
    assert seq_no_ff["ok"] is False
    assert seq_no_ff["passed_count"] == 1
    assert seq_no_ff["failed_count"] == 1
    assert seq_no_ff["skipped_count"] == 0
    assert "RAN_AFTER_FAIL" in seq_no_ff["results"][1]["stdout"]


def test_bg_command_multi_job_wait_any_and_all(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    _policy, dispatcher, _guard, _pm = _build_dispatcher(ws_dir, tmp_path / "state")

    j_fast, err1 = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_bg_command",
            {
                "action": "start",
                "command": _py_cmd("import time; time.sleep(0.15); print('FAST_DONE')"),
                "cwd": str(ws_dir),
            },
        )
    )
    j_slow, err2 = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_bg_command",
            {
                "action": "start",
                "command": _py_cmd("import time; time.sleep(0.9); print('SLOW_DONE')"),
                "cwd": str(ws_dir),
            },
        )
    )
    assert not err1 and j_fast["ok"] is True
    assert not err2 and j_slow["ok"] is True
    fast_id = j_fast["job_id"]
    slow_id = j_slow["job_id"]

    # Wait for ANY job to complete first
    t0 = time.monotonic()
    any_res, err_any = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_bg_command",
            {
                "action": "wait",
                "job_ids": [fast_id, slow_id],
                "wait_mode": "any",
                "wait_seconds": 5.0,
            },
        )
    )
    assert not err_any
    assert any_res["ok"] is True
    assert any_res["batch"] is True
    assert any_res["wait_mode"] == "any"
    assert any_res["any_done"] is True
    assert any_res["timed_out_waiting"] is False
    assert (time.monotonic() - t0) < 4.0

    # Wait for ALL jobs to complete (plus verify dual keys on nested job entries)
    all_res, err_all = asyncio.run(
        dispatcher.call_tool_raw(
            "pc_bg_command",
            {
                "action": "wait",
                "job_ids": [fast_id, slow_id],
                "wait_mode": "all",
                "wait_seconds": 8.0,
            },
        )
    )
    assert not err_all
    assert all_res["ok"] is True
    assert all_res["all_done"] is True
    assert all_res["completed_count"] == 2
    assert all_res["running_count"] == 0
    assert all_res["timed_out_waiting"] is False
    for jb in all_res["jobs"]:
        assert jb["ok"] is True
        assert jb["exit_code"] == 0
        assert "log_path" in jb and "log_file" in jb
        assert "log_tail" in jb and "tail" in jb
    assert "FAST_DONE" in all_res["jobs"][0]["log_tail"]
    assert "SLOW_DONE" in all_res["jobs"][1]["log_tail"]
