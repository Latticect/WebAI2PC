from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from typing import Tuple
from unittest.mock import patch as _mock_patch

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from cosmos_mcp.core.config import DEFAULT_CORE_TOOLS, LiveRuntimePolicy  # noqa: E402
from cosmos_mcp.core.guard import ERR_SESSION_SHELL_DISABLED, WorkspaceGuard  # noqa: E402
from cosmos_mcp.core.proc import ProcessManager  # noqa: E402
from cosmos_mcp.protocol.dispatcher import KernelDispatcher  # noqa: E402
from cosmos_mcp.protocol.tools import build_core_tools  # noqa: E402


def _build_dispatcher(
    ws_dir: Path,
    state_dir: Path,
    *,
    tier: str = "L3",
) -> Tuple[LiveRuntimePolicy, KernelDispatcher, WorkspaceGuard, ProcessManager]:
    guard = WorkspaceGuard(
        workspace_roots=[ws_dir],
        restrict_to_workspace=(tier != "L4"),
        state_root=state_dir,
        tool_prefix="pc",
    )
    proc_mgr = ProcessManager(guard=guard, state_root=state_dir)
    policy = LiveRuntimePolicy(
        tier_key=tier,
        workspace_roots=[ws_dir],
        cfg_path=state_dir / "config" / "service.json",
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


def test_pipeline_schema_18_core_tools_and_visible_across_tiers(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    assert len(DEFAULT_CORE_TOOLS) == 18
    assert "run_pipeline" in DEFAULT_CORE_TOOLS

    pol, disp, _g, _pm = _build_dispatcher(ws_dir, tmp_path / "st", tier="L3")
    for tier_k in ("L1", "L2", "L3", "L4"):
        pol.apply_direct(tier_key=tier_k)
        names = [t["name"] for t in disp.list_tool_dicts()]
        assert "pc_run_pipeline" in names
    pol.apply_direct(tier_key="L3")
    assert "pc_run_pipeline" in [t["name"] for t in disp.list_tool_dicts(readonly_only=True)]
    assert "pc_run_pipeline" in [t["name"] for t in disp.list_tool_dicts(scopes=["server:read"])]


def test_pipeline_multi_step_template_type_preservation_and_interpolation(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    (ws_dir / "alpha.txt").write_text("HELLO_PIPELINE\n", encoding="utf-8")
    _pol, disp, _g, _pm = _build_dispatcher(ws_dir, tmp_path / "st", tier="L3")

    res, is_err = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {
                "vars": {"label": "SUMMARY", "batch_items": [str(ws_dir / "alpha.txt")]},
                "steps": [
                    {
                        "id": "find_it",
                        "tool": "find_files",
                        "args": {"path": str(ws_dir), "pattern": "alpha.txt"},
                    },
                    {
                        "id": "read_one",
                        "tool": "read_file",
                        "args": {"path": "{{steps.find_it.json.path}}/{{steps.find_it.json.entries.0.rel_path}}"},
                    },
                    {
                        "id": "read_batch",
                        "tool": "read_file",
                        "args": {"items": "{{vars.batch_items}}"},
                    },
                    {
                        "id": "write_it",
                        "tool": "write_file",
                        "args": {
                            "path": str(ws_dir / "out.txt"),
                            "content": "{{vars.label}}:ok={{steps.read_batch.json.ok}},count={{steps.read_batch.json.count}},one={{steps.read_one.json.ok}}",
                        },
                    },
                ],
            },
        )
    )
    assert not is_err
    assert res["ok"] is True, res
    assert res["executed_count"] == 4
    assert res["passed_count"] == 4
    assert res["failed_count"] == 0
    assert (ws_dir / "out.txt").read_text(encoding="utf-8") == "SUMMARY:ok=True,count=1,one=True"


def test_pipeline_when_conditions_and_on_error_stop_vs_continue(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    (ws_dir / "doc.txt").write_text("abc\n", encoding="utf-8")
    _pol, disp, _g, _pm = _build_dispatcher(ws_dir, tmp_path / "st", tier="L3")

    # 1) Declarative when conditions skip cleanly
    res_w, is_err = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {
                "steps": [
                    {"id": "s1", "tool": "read_file", "args": {"path": str(ws_dir / "doc.txt")}},
                    {
                        "id": "skip_eq",
                        "tool": "write_file",
                        "when": {"path": "steps.s1.json.ok", "equals": False},
                        "args": {"path": str(ws_dir / "should_not_exist.txt"), "content": "x"},
                    },
                    {
                        "id": "run_contains",
                        "tool": "write_file",
                        "when": {"path": "steps.s1.json.content", "contains": "abc"},
                        "args": {"path": str(ws_dir / "created.txt"), "content": "yes"},
                    },
                    {
                        "id": "skip_missing_exists",
                        "tool": "write_file",
                        "when": {"exists": "steps.s1.json.nonexistent_field"},
                        "args": {"path": str(ws_dir / "nope.txt"), "content": "z"},
                    },
                ]
            },
        )
    )
    assert not is_err and res_w["ok"] is True, res_w
    assert res_w["skipped_count"] == 2
    assert not (ws_dir / "should_not_exist.txt").exists()
    assert not (ws_dir / "nope.txt").exists()
    assert (ws_dir / "created.txt").read_text(encoding="utf-8") == "yes"

    # 2) on_error='stop' halts subsequent steps
    res_stop, _ = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {
                "steps": [
                    {"id": "bad", "tool": "read_file", "args": {"path": str(ws_dir / "missing.txt")}},
                    {"id": "after", "tool": "write_file", "args": {"path": str(ws_dir / "after_stop.txt"), "content": "x"}},
                ]
            },
        )
    )
    assert res_stop["ok"] is False
    assert res_stop["failed_step_id"] == "bad"
    assert res_stop["skipped_count"] == 1
    assert not (ws_dir / "after_stop.txt").exists()

    # 3) on_error='continue' executes subsequent steps
    res_cont, _ = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {
                "steps": [
                    {"id": "bad", "tool": "read_file", "on_error": "continue", "args": {"path": str(ws_dir / "missing.txt")}},
                    {"id": "after", "tool": "write_file", "args": {"path": str(ws_dir / "after_cont.txt"), "content": "ran"}},
                ]
            },
        )
    )
    assert res_cont["ok"] is False
    assert res_cont["executed_count"] == 2
    assert (ws_dir / "after_cont.txt").read_text(encoding="utf-8") == "ran"


def test_pipeline_security_guardrails_recursion_l1_readonly_scopes_and_session_locks(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    (ws_dir / "a.txt").write_text("hi\n", encoding="utf-8")
    pol, disp, _g, _pm = _build_dispatcher(ws_dir, tmp_path / "st", tier="L3")

    # 1) Recursive run_pipeline blocked (both unprefixed & prefixed)
    for t_name in ("run_pipeline", "pc_run_pipeline"):
        r_rec, _ = asyncio.run(
            disp.call_tool_raw(
                "pc_run_pipeline",
                {"steps": [{"id": "loop", "tool": t_name, "args": {"steps": [{"tool": "get_status"}]}}]},
            )
        )
        assert r_rec["ok"] is False
        assert r_rec["steps"][0]["result"]["error_code"] == "ERR_PIPELINE_RECURSION_FORBIDDEN"
        assert r_rec["steps"][0]["result"].get("blocked_by_guardrail") is True

    # 2) L1 allows read-only pipeline, blocks write step
    pol.apply_direct(tier_key="L1")
    ok_l1, _ = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {
                "steps": [
                    {"id": "f", "tool": "find_files", "args": {"path": str(ws_dir)}},
                    {"id": "r", "tool": "read_file", "args": {"path": str(ws_dir / "a.txt")}},
                ]
            },
        )
    )
    assert ok_l1["ok"] is True
    blk_l1, _ = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {
                "steps": [
                    {"id": "r", "tool": "read_file", "args": {"path": str(ws_dir / "a.txt")}},
                    {"id": "w", "tool": "write_file", "args": {"path": str(ws_dir / "l1_bad.txt"), "content": "nope"}},
                ]
            },
        )
    )
    assert blk_l1["ok"] is False
    assert blk_l1["steps"][1]["result"].get("blocked_by_permission_tier") is True
    assert not (ws_dir / "l1_bad.txt").exists()

    # 3) /mcp/readonly context preserved across steps (step 1 MUST NOT clear readonly_only for step 2!)
    pol.apply_direct(tier_key="L3")
    blk_ro, _ = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {
                "steps": [
                    {"id": "r", "tool": "find_files", "args": {"path": str(ws_dir)}},
                    {"id": "w", "tool": "write_file", "args": {"path": str(ws_dir / "ro_bad.txt"), "content": "nope"}},
                ]
            },
            readonly_only=True,
        )
    )
    assert blk_ro["ok"] is False
    assert blk_ro["steps"][0]["ok"] is True
    assert blk_ro["steps"][1]["ok"] is False
    assert blk_ro["steps"][1]["result"].get("blocked_by_readonly_endpoint") is True
    assert not (ws_dir / "ro_bad.txt").exists()

    # 4) scopes=['server:read'] blocks write step
    blk_sc, _ = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {
                "steps": [
                    {"id": "w", "tool": "write_file", "args": {"path": str(ws_dir / "sc_bad.txt"), "content": "nope"}},
                ]
            },
            scopes=["server:read"],
        )
    )
    assert blk_sc["ok"] is False
    assert not (ws_dir / "sc_bad.txt").exists()

    # 5) allow_native_shell=False blocks run_command step inside pipeline
    with _mock_patch(
        "cosmos_mcp.protocol.dispatcher.compat_get_session_security_profile",
        return_value={
            "session_id": "s_pipe_ns",
            "lock_mode": "unlocked",
            "locked_roots": [],
            "allow_native_shell": False,
            "max_tier": "inherit",
        },
    ):
        blk_sh, _ = asyncio.run(
            disp.call_tool_raw(
                "pc_run_pipeline",
                {
                    "session_id": "s_pipe_ns",
                    "steps": [{"id": "sh", "tool": "run_command", "args": {"command": "echo nope"}}],
                },
            )
        )
        assert blk_sh["ok"] is False
        assert blk_sh["steps"][0]["result"].get("error_code") == ERR_SESSION_SHELL_DISABLED

        # 5b) Attempting to spoof another session_id/caller inside a step is blocked
        blk_spoof, _ = asyncio.run(
            disp.call_tool_raw(
                "pc_run_pipeline",
                {
                    "session_id": "s_pipe_ns",
                    "steps": [
                        {
                            "id": "sp",
                            "tool": "run_command",
                            "args": {
                                "session_id": "s_other_unlocked",
                                "caller": "s_other_unlocked",
                                "command": "echo escaped",
                            },
                        }
                    ],
                },
            )
        )
        assert blk_spoof["ok"] is False
        assert blk_spoof["steps"][0]["result"].get("error_code") == "ERR_PIPELINE_SESSION_SPOOF_BLOCKED"
        assert blk_spoof["steps"][0]["result"].get("blocked_by_guardrail") is True

    # 6) Missing & dunder template references blocked
    r_miss, _ = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {"steps": [{"id": "x", "tool": "get_status", "args": {"guide": "{{steps.nope.json.x}}"}}]},
        )
    )
    assert r_miss["ok"] is False and r_miss["steps"][0]["result"]["error_code"] == "ERR_PIPELINE_TEMPLATE_REF"
    r_dund, _ = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {
                "steps": [
                    {"id": "s1", "tool": "get_status"},
                    {"id": "s2", "tool": "get_status", "args": {"guide": "{{steps.s1.json.__class__}}"}},
                ]
            },
        )
    )
    assert r_dund["ok"] is False and r_dund["steps"][1]["result"]["error_code"] == "ERR_PIPELINE_TEMPLATE_REF"


def test_pipeline_return_intermediate_false_and_budget_truncation(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    big_file = ws_dir / "big.txt"
    big_file.write_text(("X" * 120 + "\n") * 80, encoding="utf-8")
    _pol, disp, _g, _pm = _build_dispatcher(ws_dir, tmp_path / "st", tier="L3")

    res, is_err = asyncio.run(
        disp.call_tool_raw(
            "pc_run_pipeline",
            {
                "return_intermediate": False,
                "max_total_chars": 2500,
                "steps": [
                    {"id": "s1", "tool": "read_file", "args": {"path": str(big_file)}},
                    {"id": "s2", "tool": "read_file", "args": {"path": str(big_file)}},
                ],
            },
        )
    )
    assert not is_err and res["ok"] is True
    assert res["steps"][0]["result"].get("omitted") is True
    assert res["truncated"] is True
    assert res["total_returned_chars"] <= 2600
    assert len(json.dumps(res, ensure_ascii=False)) <= 3200
