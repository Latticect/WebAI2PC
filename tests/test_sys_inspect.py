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
from cosmos_mcp.core.guard import WorkspaceGuard, session_confinement_scope
from cosmos_mcp.core.proc import ProcessManager
from cosmos_mcp.core.sys_inspect import (
    INSPECT_SECTIONS,
    _parse_lsof_field_output,
    _probe_single_toolchain,
    _which_system_path,
    parse_inspect_sections,
)
from cosmos_mcp.protocol.dispatcher import KernelDispatcher
from cosmos_mcp.protocol.tools import build_core_tools


def _make_runtime(tmp_path: Path, *, tier: str = "L3"):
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
    return ws, policy, guard, pm


def test_parse_inspect_sections() -> None:
    assert parse_inspect_sections("") == ([], None)
    assert parse_inspect_sections("   ") == ([], None)
    assert parse_inspect_sections("all") == (list(INSPECT_SECTIONS), None)
    assert parse_inspect_sections("ports, hardware, ports") == (["ports", "hardware"], None)
    secs, err = parse_inspect_sections("ports,bogus")
    assert secs == []
    assert err is not None and "bogus" in err
    for empty_sep in (",", " , "):
        s_sep, e_sep = parse_inspect_sections(empty_sep)
        assert s_sep == []
        assert e_sep is not None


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


def test_which_system_path_ignores_cwd_hijack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fname = "fake_tool_xyz.cmd" if sys.platform == "win32" else "fake_tool_xyz"
    fake = tmp_path / fname
    fake.write_text("@echo off\n" if sys.platform == "win32" else "#!/bin/sh\nexit 0\n", encoding="utf-8")
    if sys.platform != "win32":
        fake.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f".{os.pathsep}relative_bin")
    assert _which_system_path("fake_tool_xyz") is None
    monkeypatch.setenv("PATH", str(tmp_path))
    resolved = _which_system_path("fake_tool_xyz")
    assert resolved is not None and Path(resolved).resolve() == fake.resolve()


def test_probe_single_toolchain_nonzero_exit_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    import cosmos_mcp.core.sys_inspect as mod

    monkeypatch.setattr(mod, "_which_system_path", lambda _name: sys.executable)
    monkeypatch.setattr(mod, "_run_probe_argv", lambda _argv, timeout=2.0: (1, "", "Unable to locate a Java Runtime."))
    row = _probe_single_toolchain("java", ("-version",), None)
    assert row["installed"] is False
    assert row["version"] == ""


def test_parse_lsof_field_output() -> None:
    sample = "\n".join(
        [
            "p1234",
            "cpython3",
            "tIPv4",
            "n127.0.0.1:8096",
            "n*:3000",
            "p5678",
            "cnode",
            "tIPv6",
            "n[::1]:8443",
        ]
    )
    rows = _parse_lsof_field_output(sample, {1234: "python3.12"})
    assert rows == [
        {"proto": "tcp4", "bind_addr": "127.0.0.1", "port": 8096, "pid": 1234, "exe_name": "python3.12"},
        {"proto": "tcp4", "bind_addr": "*", "port": 3000, "pid": 1234, "exe_name": "python3.12"},
        {"proto": "tcp6", "bind_addr": "::1", "port": 8443, "pid": 5678, "exe_name": "node"},
    ]


def test_inspect_combined_with_job_id_list(tmp_path: Path) -> None:
    _, _, guard, pm = _make_runtime(tmp_path)
    res = get_status(job_id="list", inspect="hardware", proc_mgr=pm, guard=guard)
    assert res["ok"] is True
    assert res["inspect"]["hardware"]["ok"] is True


def test_inspect_allowed_under_l1_readonly_endpoint_and_no_shell(tmp_path: Path) -> None:
    ws, policy, guard, pm = _make_runtime(tmp_path, tier="L1")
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

    with session_confinement_scope(
        {
            "session_id": "s-ro-inspect",
            "lock_mode": "full_jail",
            "locked_roots": [str(ws)],
            "max_tier": "readonly",
            "allow_native_shell": False,
        }
    ):
        raw_res = asyncio.run(
            dispatcher.call_tool_raw(
                "get_status",
                {"inspect": "ports,processes,hardware", "inspect_limit": 5},
                readonly_only=True,
            )
        )
    if isinstance(raw_res, tuple):
        payload, is_error = raw_res
        assert is_error is False
        if isinstance(payload, list) and payload and hasattr(payload[0], "text"):
            import json as _json

            res = _json.loads(payload[0].text)
        elif isinstance(payload, dict):
            res = payload
        else:
            raise AssertionError(f"Unexpected payload type: {type(payload)}")
    else:
        res = raw_res
    assert res["ok"] is True
    insp = res["inspect"]
    assert insp["ok"] is True
    assert insp["sections"] == ["ports", "processes", "hardware"]
    assert insp["ports"]["ok"] is True
    assert insp["processes"]["ok"] is True
    assert insp["hardware"]["ok"] is True
