"""Unit tests for shell-free read-only system inspection (`get_status(inspect=...)`)."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import socket
import sys

import pytest

from cosmos_mcp.core.config import LiveRuntimePolicy
from cosmos_mcp.core.exec import get_status
from cosmos_mcp.core.guard import WorkspaceGuard
from cosmos_mcp.core.proc import ProcessManager
from cosmos_mcp.core.sys_inspect import INSPECT_SECTIONS, parse_inspect_sections
from cosmos_mcp.protocol.dispatcher import KernelDispatcher
from cosmos_mcp.protocol.tools import build_core_tools


def _make_runtime(tmp_path: Path, *, tier: str = "L3", allow_native_shell: bool = True):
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
    policy.apply_direct(tier_key=tier)
    guard.policy = policy
    if not allow_native_shell:
        policy.allow_native_shell = False
    return ws, policy, guard, pm


def test_parse_inspect_sections() -> None:
    assert parse_inspect_sections("") == ([], None)
    assert parse_inspect_sections("   ") == ([], None)
    assert parse_inspect_sections("all") == (list(INSPECT_SECTIONS), None)
    assert parse_inspect_sections("ports, hardware, ports") == (["ports", "hardware"], None)
    secs, err = parse_inspect_sections("ports,bogus")
    assert secs == []
    assert err is not None and "bogus" in err


def test_inspect_ports_detects_live_listener_and_filter(tmp_path: Path) -> None:
    _, _, guard, pm = _make_runtime(tmp_path)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]

        res = get_status(
            inspect="ports",
            inspect_filter=str(port),
            inspect_limit=20,
            proc_mgr=pm,
            guard=guard,
        )
        assert res["ok"] is True
        insp = res["inspect"]
        assert insp["ok"] is True
        assert insp["sections"] == ["ports"]
        ports_info = insp["ports"]
        assert ports_info["ok"] is True
        matches = [p for p in ports_info["ports"] if p["port"] == port and p["proto"] == "tcp4"]
        assert len(matches) >= 1
        assert matches[0]["pid"] == os.getpid()
        assert matches[0]["bind_addr"] == "127.0.0.1"
    finally:
        sock.close()


def test_inspect_processes_finds_self_respects_limit_and_no_cmdline(tmp_path: Path) -> None:
    _, _, guard, pm = _make_runtime(tmp_path)
    res_self = get_status(
        inspect="processes",
        inspect_filter=str(os.getpid()),
        inspect_limit=20,
        proc_mgr=pm,
        guard=guard,
    )
    assert res_self["ok"] is True
    procs_self = res_self["inspect"]["processes"]
    assert procs_self["ok"] is True
    assert any(p["pid"] == os.getpid() for p in procs_self["processes"])

    res_lim = get_status(
        inspect="processes",
        inspect_limit=3,
        proc_mgr=pm,
        guard=guard,
    )
    assert res_lim["ok"] is True
    procs_lim = res_lim["inspect"]["processes"]
    assert procs_lim["returned_count"] <= 3
    assert len(procs_lim["processes"]) <= 3
    assert isinstance(procs_lim["truncated"], bool)
    for row in procs_lim["processes"]:
        assert set(row.keys()) == {"pid", "ppid", "exe_name"}
        assert "cmdline" not in row
        assert "environ" not in row
        assert "args" not in row


def test_inspect_toolchains_finds_python_and_filter(tmp_path: Path) -> None:
    _, _, guard, pm = _make_runtime(tmp_path)
    res = get_status(
        inspect="toolchains",
        inspect_filter="python",
        proc_mgr=pm,
        guard=guard,
    )
    assert res["ok"] is True
    tc = res["inspect"]["toolchains"]
    assert tc["ok"] is True
    assert tc["checked_count"] == 1
    assert tc["installed_count"] == 1
    py_row = tc["toolchains"][0]
    assert py_row["name"] == "python"
    assert py_row["installed"] is True
    assert py_row["path"]
    assert py_row["version"]


def test_inspect_hardware_returns_cpu_memory_disks(tmp_path: Path) -> None:
    _, _, guard, pm = _make_runtime(tmp_path)
    res = get_status(
        inspect="hardware",
        proc_mgr=pm,
        guard=guard,
    )
    assert res["ok"] is True
    hw = res["inspect"]["hardware"]
    assert hw["ok"] is True
    assert hw["cpu"]["cpu_count"] >= 1
    if hw["memory"]:
        assert hw["memory"]["total_gb"] > 0
    assert len(hw["disks"]) >= 1
    if sys.platform == "win32" or Path("/proc/uptime").is_file():
        assert isinstance(hw["uptime_seconds"], int)
        assert hw["uptime_seconds"] >= 0
    assert isinstance(hw["gpus"], list)


def test_inspect_all_and_combo_and_invalid_section(tmp_path: Path) -> None:
    _, _, guard, pm = _make_runtime(tmp_path)

    res_combo = get_status(inspect="ports,hardware", proc_mgr=pm, guard=guard)
    assert res_combo["ok"] is True
    assert res_combo["inspect"]["sections"] == ["ports", "hardware"]
    assert "ports" in res_combo["inspect"]
    assert "hardware" in res_combo["inspect"]
    assert "processes" not in res_combo["inspect"]

    res_all = get_status(inspect="all", inspect_limit=5, proc_mgr=pm, guard=guard)
    assert res_all["ok"] is True
    assert res_all["inspect"]["sections"] == list(INSPECT_SECTIONS)
    for sec in INSPECT_SECTIONS:
        assert sec in res_all["inspect"]

    res_bad = get_status(inspect="bogus", proc_mgr=pm, guard=guard)
    assert res_bad["ok"] is False
    assert res_bad["error_code"] == "INVALID_PARAMETER"
    assert res_bad["inspect"]["ok"] is False


def test_inspect_allowed_under_l1_readonly_endpoint_and_no_shell(tmp_path: Path) -> None:
    _, policy, guard, pm = _make_runtime(tmp_path, tier="L1", allow_native_shell=False)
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
            "exposed_tools": [sp.base_name for sp in dispatcher.active_tool_specs()],
        },
    )
    dispatcher.register_tools(specs)
    for hk in hooks:
        dispatcher.add_execution_hook(hk)

    res = asyncio.run(
        dispatcher.call_tool_raw(
            "get_status",
            {"inspect": "ports,processes,hardware", "inspect_limit": 5},
            readonly_only=True,
        )
    )
    if isinstance(res, tuple):
        payload = res[0]
        if isinstance(payload, list) and payload and hasattr(payload[0], "text"):
            import json as _json

            res = _json.loads(payload[0].text)
        elif isinstance(payload, dict):
            res = payload
    assert res["ok"] is True
    insp = res["inspect"]
    assert insp["ok"] is True
    assert insp["sections"] == ["ports", "processes", "hardware"]
    assert insp["ports"]["ok"] is True
    assert insp["processes"]["ok"] is True
    assert insp["hardware"]["ok"] is True
