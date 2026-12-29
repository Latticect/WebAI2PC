from __future__ import annotations

import ast
import asyncio
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from typing import Any, Dict, Tuple

import pytest
from starlette.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from cosmos_mcp.core import env_profile, exec as exec_ops, git_ops  # noqa: E402
from cosmos_mcp.core.config import DEFAULT_CORE_TOOLS, LiveRuntimePolicy  # noqa: E402
from cosmos_mcp.core.guard import WorkspaceGuard  # noqa: E402
from cosmos_mcp.core.proc import ProcessManager  # noqa: E402
from cosmos_mcp.launcher.app import create_standalone_app  # noqa: E402
from cosmos_mcp.protocol.dispatcher import KernelDispatcher  # noqa: E402
from cosmos_mcp.protocol.tools import build_core_tools  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_env_cache_fixture() -> Any:
    env_profile.stop_host_env_auto_refresh()
    env_profile.reset_host_env_cache()
    yield
    env_profile.stop_host_env_auto_refresh()
    env_profile.reset_host_env_cache()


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


def test_env_profile_is_pure_stdlib() -> None:
    rel = "src/cosmos_mcp/core/env_profile.py"
    stdlib_names = set(sys.stdlib_module_names) | {"__future__", "cosmos_mcp", "winreg", "pwd"}
    tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for al in node.names:
                top = al.name.split(".")[0]
                assert top in stdlib_names, f"Non-stdlib import `{al.name}` in {rel}"
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            top = node.module.split(".")[0]
            assert top in stdlib_names, f"Non-stdlib import `{node.module}` in {rel}"


def test_parse_delimited_env_json_and_ephemeral_filtering() -> None:
    begin = "__BEGIN_TEST__"
    end = "__END_TEST__"
    noisy = (
        "Welcome to Ubuntu MOTD\n"
        f"{begin}"
        + json.dumps(
            {
                "MY_APP_VAR": "hello-你好",
                "MULTILINE": "line1\nline2",
                "SHLVL": "3",
                "COSMOS_SECRET_FLAG": "should_drop",
                "LOCALPC_FAKE": "should_drop",
                "PYTEST_CURRENT_TEST": "should_drop",
                "VIRTUAL_ENV": "/tmp/internal-venv",
                "PYTHONHOME": "/tmp/bad-home",
            }
        )
        + f"{end}\n"
        "trailing shell notice\n"
    )
    parsed = env_profile.parse_delimited_env_json(noisy, begin, end)
    assert parsed is not None
    assert parsed["MY_APP_VAR"] == "hello-你好"
    assert parsed["MULTILINE"] == "line1\nline2"

    # Also verifies last begin marker wins if an rc file echoed an earlier token
    dup_noisy = f"{begin}{{bad{begin}" + json.dumps({"OK_VAR": "1"}) + f"{end}"
    assert env_profile.parse_delimited_env_json(dup_noisy, begin, end) == {"OK_VAR": "1"}

    # Missing marker returns None
    assert env_profile.parse_delimited_env_json("no markers here", begin, end) is None

    # Filter drops ephemeral / reserved keys
    filtered = env_profile._filter_host_probe_env(parsed)
    assert filtered["MY_APP_VAR"] == "hello-你好"
    assert filtered["MULTILINE"] == "line1\nline2"
    for dropped in ("SHLVL", "COSMOS_SECRET_FLAG", "LOCALPC_FAKE", "PYTEST_CURRENT_TEST", "VIRTUAL_ENV", "PYTHONHOME"):
        assert dropped not in filtered


def test_merge_windows_registry_and_profile_env() -> None:
    machine = {
        "Path": r"C:\Windows\System32;C:\Program Files\Git\cmd",
        "FOO": "machine",
        "APP_HOME": r"C:\Apps",
        "EXPANDED": r"%APP_HOME%\bin",
    }
    user = {
        "PATH": r"c:\program files\git\cmd;C:\Users\dev\.cargo\bin;%APP_HOME%\tools",
        "foo": "user",
        "USER_ONLY": "u1",
    }
    profile = {
        "Path": r"C:\Users\dev\.bun\bin;C:\Users\dev\.cargo\bin",
        "FOO": "profile",
        "PROF_ONLY": "p1",
    }
    merged = env_profile.merge_windows_registry_and_profile_env(machine, user, profile)
    assert merged["FOO"] == "profile"
    assert merged["USER_ONLY"] == "u1"
    assert merged["PROF_ONLY"] == "p1"
    assert merged["EXPANDED"] == r"C:\Apps\bin"
    parts = merged["PATH"].split(";")
    assert r"C:\Windows\System32" in parts
    assert r"C:\Apps\tools" in parts
    assert r"C:\Users\dev\.bun\bin" in parts
    # Case-insensitive dedup keeps first occurrence
    assert sum(1 for p in parts if p.lower() == r"c:\program files\git\cmd") == 1
    assert sum(1 for p in parts if p.lower() == r"c:\users\dev\.cargo\bin") == 1


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX login shell test")
def test_posix_login_shell_probe_cache_and_refresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    custom_bin = tmp_path / "custom_bin"
    custom_bin.mkdir()
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    # Write profiles for both zsh and bash so test works regardless of default shell
    for rc_name in (".profile", ".bash_profile", ".bashrc", ".zprofile", ".zshrc"):
        (fake_home / rc_name).write_text(
            f'export COSMOS_TEST_RC_VAR="v1_from_rc"\n'
            f'export CUSTOM_RC_VAR="v1_from_rc"\n'
            f'export PATH="{custom_bin}:$PATH"\n',
            encoding="utf-8",
        )

    bash_exe = shutil.which("bash") or "/bin/bash"
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("SHELL", bash_exe)
    monkeypatch.delenv("COSMOS_DISABLE_HOST_ENV_PROBE", raising=False)
    monkeypatch.delenv("CUSTOM_RC_VAR", raising=False)

    guard = WorkspaceGuard(workspace_roots=[ws_dir], restrict_to_workspace=True, state_root=state_dir)
    pm = ProcessManager(guard=guard, state_root=state_dir)

    # First execution captures v1 snapshot and injects custom_bin into PATH
    res_cmd = asyncio.run(
        exec_ops.run_command(
            'printf "%s|%s" "$CUSTOM_RC_VAR" "$PATH"',
            cwd=ws_dir,
            proc_mgr=pm,
            guard=guard,
        )
    )
    assert res_cmd["ok"] is True
    assert res_cmd["stdout"].startswith("v1_from_rc|")
    assert str(custom_bin) in res_cmd["stdout"]

    # run_python also receives the host env snapshot
    res_py = asyncio.run(
        exec_ops.run_python(
            'import os; print(os.environ.get("CUSTOM_RC_VAR", ""), end="")',
            cwd=ws_dir,
            proc_mgr=pm,
            guard=guard,
        )
    )
    assert res_py["ok"] is True
    assert res_py["stdout"] == "v1_from_rc"

    # Reserved COSMOS_* keys from rc must NOT leak into child env
    res_blk = asyncio.run(
        exec_ops.run_python(
            'import os; print(os.environ.get("COSMOS_TEST_RC_VAR", "MISSING"), end="")',
            cwd=ws_dir,
            proc_mgr=pm,
            guard=guard,
        )
    )
    assert res_blk["ok"] is True
    assert res_blk["stdout"] == "MISSING"

    # Update rc files to v2 -> still cached as v1 before refresh
    for rc_name in (".profile", ".bash_profile", ".bashrc", ".zprofile", ".zshrc"):
        (fake_home / rc_name).write_text(
            f'export CUSTOM_RC_VAR="v2_after_refresh"\n'
            f'export PATH="{custom_bin}:$PATH"\n',
            encoding="utf-8",
        )
    res_cached = asyncio.run(
        exec_ops.run_python(
            'import os; print(os.environ.get("CUSTOM_RC_VAR", ""), end="")',
            cwd=ws_dir,
            proc_mgr=pm,
            guard=guard,
        )
    )
    assert res_cached["stdout"] == "v1_from_rc"

    # Refresh via get_status(refresh_env=True)
    st = exec_ops.get_status(refresh_env=True, proc_mgr=pm, guard=guard)
    assert st["env_refreshed"] is True
    assert st["env_status"]["host_env_loaded"] is True

    res_after = asyncio.run(
        exec_ops.run_python(
            'import os; print(os.environ.get("CUSTOM_RC_VAR", ""), end="")',
            cwd=ws_dir,
            proc_mgr=pm,
            guard=guard,
        )
    )
    assert res_after["stdout"] == "v2_after_refresh"


def test_custom_env_crud_validation_and_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COSMOS_DISABLE_HOST_ENV_PROBE", "1")
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    extra_bin = tmp_path / "extra_bin"
    extra_bin.mkdir()

    guard = WorkspaceGuard(workspace_roots=[ws_dir], restrict_to_workspace=True, state_root=state_dir)
    pm = ProcessManager(guard=guard, state_root=state_dir)

    # Validation rejects invalid keys and blocked dangerous prefixes/keys
    for bad_key in (
        "1BAD",
        "BAD-KEY",
        "COSMOS_ENABLE_SANDBOX_HOOK",
        "LOCALPC_L3_WORKSPACE",
        "LD_PRELOAD",
        "DYLD_INSERT_LIBRARIES",
        "PYTHONSTARTUP",
        "PYTHONHOME",
        "BASH_ENV",
    ):
        r_bad = env_profile.set_custom_env_vars(state_dir, {bad_key: "x"})
        assert r_bad["ok"] is False, f"Expected {bad_key} to be rejected"

    # Set valid vars (including PATH)
    r_set = env_profile.set_custom_env_vars(
        state_dir,
        {"AI_CUSTOM_TOKEN": "tok_abc_123", "AI_OVERRIDE": "from_custom", "PATH": str(extra_bin)},
    )
    assert r_set["ok"] is True
    env_file = state_dir / "custom_env.json"
    assert env_file.is_file()
    if sys.platform != "win32":
        mode = stat.S_IMODE(env_file.stat().st_mode)
        assert mode == 0o600

    # Custom env overrides os.environ
    monkeypatch.setenv("AI_OVERRIDE", "from_os")

    # Verify injection in run_python
    res_py = asyncio.run(
        exec_ops.run_python(
            'import json, os; print(json.dumps({"t": os.environ.get("AI_CUSTOM_TOKEN"), "o": os.environ.get("AI_OVERRIDE"), "p": os.environ.get("PATH", "")}))',
            cwd=ws_dir,
            proc_mgr=pm,
            guard=guard,
        )
    )
    assert res_py["ok"] is True
    payload = json.loads(res_py["stdout"])
    assert payload["t"] == "tok_abc_123"
    assert payload["o"] == "from_custom"
    assert str(extra_bin) in payload["p"]

    # Verify injection in bg_command
    bg = exec_ops.bg_command(
        action="start",
        command=f'"{sys.executable}" -B -c "import os; print(os.environ.get(\'AI_CUSTOM_TOKEN\', \'\'))"',
        cwd=ws_dir,
        wait_seconds=5.0,
        proc_mgr=pm,
        guard=guard,
    )
    assert bg["ok"] is True
    assert "tok_abc_123" in str(bg.get("tail") or bg.get("log_tail") or "")

    # Verify replace_all, unset, clear
    r_rep = env_profile.set_custom_env_vars(state_dir, {"ONLY_ONE": "yes"}, replace_all=True)
    assert r_rep["ok"] is True
    assert r_rep["keys"] == ["ONLY_ONE"]

    r_uns = env_profile.unset_custom_env_vars(state_dir, ["ONLY_ONE"])
    assert r_uns["ok"] is True
    assert r_uns["count"] == 0

    env_profile.set_custom_env_vars(state_dir, {"A": "1", "B": "2"})
    r_clr = env_profile.clear_custom_env_vars(state_dir)
    assert r_clr["ok"] is True
    assert r_clr["count"] == 0


def test_git_ops_receives_custom_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COSMOS_DISABLE_HOST_ENV_PROBE", "1")
    git_exe = shutil.which("git")
    if not git_exe:
        pytest.skip("git not installed")

    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    subprocess.run([git_exe, "init", "-b", "main"], cwd=ws_dir, check=True, capture_output=True)
    env_profile.set_custom_env_vars(state_dir, {"GIT_AUTHOR_NAME": "CustomEnvBot"})

    guard = WorkspaceGuard(workspace_roots=[ws_dir], restrict_to_workspace=True, state_root=state_dir)
    res = git_ops.run_git_ops(action="status", cwd=ws_dir, guard=guard)
    assert res["ok"] is True
    built_env = git_ops._git_env(state_root=state_dir, product_root=guard.product_root)
    assert built_env.get("GIT_AUTHOR_NAME") == "CustomEnvBot"


def test_dispatcher_env_permissions_combined_call_and_18_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COSMOS_DISABLE_HOST_ENV_PROBE", "1")
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()

    assert len(DEFAULT_CORE_TOOLS) == 18

    # L3 can set and immediately execute in a single run_command call
    _pol_l3, disp_l3, _g_l3, _pm_l3 = _build_dispatcher(ws_dir, tmp_path / "state_l3", tier="tier3_workspace_dev")
    cmd_out, is_err = asyncio.run(
        disp_l3.call_tool_raw(
            "pc_run_command",
            {
                "env_action": "set",
                "env_vars": {"COMBO_VAR": "instant_42"},
                "command": f'"{sys.executable}" -B -c "import os; print(os.environ.get(\'COMBO_VAR\', \'\'))"',
            },
        )
    )
    assert is_err is False
    assert cmd_out["ok"] is True
    assert "instant_42" in cmd_out["stdout"]
    assert cmd_out["env_result"]["ok"] is True

    # L1 and L2 block mutating env actions; get_status(refresh_env=True) still allowed
    for tier_key in ("L1", "L2"):
        _pol_ro, disp_ro, _g_ro, _pm_ro = _build_dispatcher(ws_dir, tmp_path / f"state_{tier_key}", tier=tier_key)
        res_blk, _ = asyncio.run(
            disp_ro.call_tool_raw(
                "pc_run_command",
                {"env_action": "set", "env_vars": {"BAD": "1"}},
            )
        )
        assert res_blk["ok"] is False
        assert res_blk.get("error_code") == "ERR_TIER_DENIED"

        res_st, _ = asyncio.run(disp_ro.call_tool_raw("pc_get_status", {"refresh_env": True}))
        assert res_st["ok"] is True
        assert res_st["env_refreshed"] is True
        assert "env_status" in res_st

    # /mcp/readonly endpoint blocks run_command(env_action="set")
    res_ep_blk, _ = asyncio.run(
        disp_l3.call_tool_raw(
            "pc_run_command",
            {"env_action": "set", "env_vars": {"BAD": "1"}},
            readonly_only=True,
        )
    )
    assert res_ep_blk["ok"] is False
    assert res_ep_blk.get("blocked_by_readonly_endpoint") is True


def test_studio_env_api_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COSMOS_DISABLE_HOST_ENV_PROBE", "1")
    st_dir = tmp_path / "st_studio"
    ws_dir = tmp_path / "ws_studio"
    ws_dir.mkdir(parents=True, exist_ok=True)
    port = 18977
    app = create_standalone_app(
        state_dir=str(st_dir),
        workspace=str(ws_dir),
        tier="L3",
        prefix="pc",
        tunnel_mode="local",
        port=port,
    )
    origin = f"http://127.0.0.1:{port}"
    with TestClient(app, base_url=origin, client=("127.0.0.1", 53100)) as client:
        st_doc = client.get("/api/studio/state").json()
        assert "env_status" in st_doc
        csrf = str(st_doc.get("csrf_token") or st_doc.get("csrf") or "")

        r_get = client.get("/api/studio/env", headers={"X-Studio-CSRF": csrf})
        assert r_get.status_code == 200, r_get.text
        assert r_get.json()["ok"] is True

        r_set = client.post(
            "/api/studio/env",
            json={"action": "set", "vars": {"STUDIO_ENV_KEY": "sv1"}, "csrf": csrf},
            headers={"Origin": origin},
        )
        assert r_set.status_code == 200, r_set.text
        assert r_set.json()["ok"] is True
        assert r_set.json()["custom_env"]["vars"]["STUDIO_ENV_KEY"] == "sv1"

        r_ref = client.post(
            "/api/studio/env/refresh",
            json={"csrf": csrf},
            headers={"Origin": origin},
        )
        assert r_ref.status_code == 200, r_ref.text
        assert r_ref.json()["ok"] is True
        assert r_ref.json()["env_refreshed"] is True
        assert r_ref.json()["env_status"]["custom_env_count"] == 1
        assert r_ref.json()["custom_env"]["vars"]["STUDIO_ENV_KEY"] == "sv1"

        # Empty vars object on set returns 400
        r_empty = client.post(
            "/api/studio/env",
            json={"action": "set", "vars": {}, "csrf": csrf},
            headers={"Origin": origin},
        )
        assert r_empty.status_code == 400
        assert r_empty.json()["ok"] is False

        # Unknown action returns 400 JSON
        r_bad_act = client.post(
            "/api/studio/env",
            json={"action": "bogus", "csrf": csrf},
            headers={"Origin": origin},
        )
        assert r_bad_act.status_code == 400
        assert r_bad_act.json()["ok"] is False


def test_git_env_windows_no_duplicate_path_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COSMOS_DISABLE_HOST_ENV_PROBE", "1")
    monkeypatch.delenv("PATH", raising=False)
    monkeypatch.setenv("Path", "/win/system32")
    st_dir = tmp_path / "state"
    st_dir.mkdir()
    extra_bin = tmp_path / "extra_git_bin"
    extra_bin.mkdir()
    env_profile.set_custom_env_vars(st_dir, {"PATH": str(extra_bin)})

    built = git_ops._git_env(state_root=st_dir, readonly=False, case_insensitive=True)
    path_keys = [k for k in built if k.lower() == "path"]
    assert path_keys == ["PATH"], f"Expected single PATH key, got {path_keys}"
    assert str(extra_bin) in built["PATH"]
    assert "/win/system32" in built["PATH"]


def test_windows_expand_uses_fresh_registry_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_HOME", r"C:\Old")
    machine = {"APP_HOME": r"C:\New", "Path": r"%APP_HOME%\bin"}
    merged = env_profile.merge_windows_registry_and_profile_env(machine, {})
    assert merged["APP_HOME"] == r"C:\New"
    assert r"C:\New\bin" in merged["PATH"]
    assert r"C:\Old\bin" not in merged["PATH"]


def test_custom_env_concurrent_writes_no_lost_updates(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    st_dir = tmp_path / "state_race"
    st_dir.mkdir()

    def _write_one(idx: int) -> None:
        res = env_profile.set_custom_env_vars(st_dir, {f"RACE_KEY_{idx}": f"val_{idx}"})
        assert res["ok"] is True

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_write_one, range(16)))

    listed = env_profile.list_custom_env_vars(st_dir)
    assert listed["count"] == 16
    for i in range(16):
        assert listed["vars"][f"RACE_KEY_{i}"] == f"val_{i}"


def test_blocked_git_keys_and_readonly_git_env_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COSMOS_DISABLE_HOST_ENV_PROBE", "1")
    st_dir = tmp_path / "state_git_sec"
    st_dir.mkdir()

    blocked_keys = (
        "GIT_EXTERNAL_DIFF",
        "GIT_SSH_COMMAND",
        "GIT_EXEC_PATH",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_ASKPASS",
        "SSH_ASKPASS",
    )
    for k in blocked_keys:
        r = env_profile.set_custom_env_vars(st_dir, {k: "/bin/evil"})
        assert r["ok"] is False, f"Expected {k} to be blocked"

    # Hand-edited file containing blocked keys must be filtered on load
    (st_dir / "custom_env.json").write_text(
        json.dumps({"vars": {"SAFE_GIT_VAR": "ok_val", "GIT_EXTERNAL_DIFF": "/bin/evil"}}),
        encoding="utf-8",
    )
    loaded, meta = env_profile.load_custom_env(st_dir, force_reload=True)
    assert loaded == {"SAFE_GIT_VAR": "ok_val"}
    assert "GIT_EXTERNAL_DIFF" in meta["custom_env_error"]

    # readonly=True skips custom_env.json; readonly=False includes allowed custom vars
    ro_env = git_ops._git_env(state_root=st_dir, readonly=True)
    rw_env = git_ops._git_env(state_root=st_dir, readonly=False)
    assert "SAFE_GIT_VAR" not in ro_env
    assert rw_env.get("SAFE_GIT_VAR") == "ok_val"


def test_host_env_snapshot_single_flight(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.delenv("COSMOS_DISABLE_HOST_ENV_PROBE", raising=False)
    calls = 0
    lock = threading.Lock()

    def _fake_probe(*, state_root=None, product_root=None):
        nonlocal calls
        with lock:
            calls += 1
        time.sleep(0.08)
        return {"SF_KEY": "sf_val"}, {
            "loaded": True,
            "platform": sys.platform,
            "source": "fake",
            "shell": "fake",
            "count": 1,
            "loaded_at": "2026-01-01T00:00:00Z",
            "duration_ms": 80,
            "error": "",
        }

    if sys.platform == "win32":
        monkeypatch.setattr(env_profile, "_probe_windows_user_env", _fake_probe)
    else:
        monkeypatch.setattr(env_profile, "_probe_posix_login_env", _fake_probe)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: env_profile.get_host_env_snapshot(), range(6)))

    assert calls == 1, f"Expected 1 single-flight probe call, got {calls}"
    for env_d, meta_d in results:
        assert env_d.get("SF_KEY") == "sf_val"
        assert meta_d["loaded"] is True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash profile test")
def test_bash_profile_sources_bashrc_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "bash_home"
    fake_home.mkdir()
    counter_file = tmp_path / "bashrc_hits.txt"

    # Case 1: .bash_profile sources .bashrc -> helper returns True and probe runs .bashrc once
    (fake_home / ".bash_profile").write_text('[ -f "$HOME/.bashrc" ] && . "$HOME/.bashrc"\n', encoding="utf-8")
    (fake_home / ".bashrc").write_text(
        f'echo hit >> "{counter_file}"\nexport BASH_SINGLE_VAR="ok"\n',
        encoding="utf-8",
    )
    assert env_profile._bash_profile_sources_bashrc(fake_home) is True

    bash_exe = shutil.which("bash") or "/bin/bash"
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("SHELL", bash_exe)
    monkeypatch.delenv("COSMOS_DISABLE_HOST_ENV_PROBE", raising=False)

    env_d, meta_d = env_profile.get_host_env_snapshot(force_refresh=True)
    assert meta_d["loaded"] is True
    assert env_d.get("BASH_SINGLE_VAR") == "ok"
    hits = [ln for ln in counter_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(hits) == 1, f"Expected .bashrc sourced once, got {len(hits)}"

    # Case 2: commented-out reference returns False
    fake_home2 = tmp_path / "bash_home2"
    fake_home2.mkdir()
    (fake_home2 / ".bash_profile").write_text('# . "$HOME/.bashrc"\nexport X=1\n', encoding="utf-8")
    assert env_profile._bash_profile_sources_bashrc(fake_home2) is False


def test_resolve_host_env_refresh_interval_sec(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COSMOS_HOST_ENV_REFRESH_INTERVAL", raising=False)
    assert env_profile.resolve_host_env_refresh_interval_sec() == 300.0
    assert env_profile.resolve_host_env_refresh_interval_sec(0) == 0.0
    assert env_profile.resolve_host_env_refresh_interval_sec(-5) == 0.0
    assert env_profile.resolve_host_env_refresh_interval_sec(0.05) == 0.05

    monkeypatch.setenv("COSMOS_HOST_ENV_REFRESH_INTERVAL", "120")
    assert env_profile.resolve_host_env_refresh_interval_sec() == 120.0
    monkeypatch.setenv("COSMOS_HOST_ENV_REFRESH_INTERVAL", "2")
    assert env_profile.resolve_host_env_refresh_interval_sec() == env_profile.MIN_HOST_ENV_REFRESH_INTERVAL_SEC
    monkeypatch.setenv("COSMOS_HOST_ENV_REFRESH_INTERVAL", "999999")
    assert env_profile.resolve_host_env_refresh_interval_sec() == env_profile.MAX_HOST_ENV_REFRESH_INTERVAL_SEC
    for off_val in ("0", "off", "false", "no", "disabled", "none"):
        monkeypatch.setenv("COSMOS_HOST_ENV_REFRESH_INTERVAL", off_val)
        assert env_profile.resolve_host_env_refresh_interval_sec() == 0.0
    monkeypatch.setenv("COSMOS_HOST_ENV_REFRESH_INTERVAL", "not-a-number")
    assert env_profile.resolve_host_env_refresh_interval_sec() == 300.0


def test_host_env_auto_refresher_startup_periodic_and_failure_preserve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time

    monkeypatch.delenv("COSMOS_DISABLE_HOST_ENV_PROBE", raising=False)
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    calls = 0
    fail_next = False
    first_done = threading.Event()
    second_done = threading.Event()
    lock = threading.Lock()

    def _fake_probe(*, state_root=None, product_root=None):
        nonlocal calls
        with lock:
            calls += 1
            n = calls
            should_fail = fail_next
        if n == 1:
            first_done.set()
        elif n >= 2:
            second_done.set()
        if should_fail:
            return {}, {
                "loaded": False,
                "platform": sys.platform,
                "source": "fake_fail",
                "shell": "fake",
                "count": 0,
                "loaded_at": "2026-01-01T00:00:00Z",
                "duration_ms": 1,
                "error": "simulated timeout",
            }
        return {"AUTO_KEY": f"v{n}"}, {
            "loaded": True,
            "platform": sys.platform,
            "source": "fake",
            "shell": "fake",
            "count": 1,
            "loaded_at": "2026-01-01T00:00:00Z",
            "duration_ms": 1,
            "error": "",
        }

    if sys.platform == "win32":
        monkeypatch.setattr(env_profile, "_probe_windows_user_env", _fake_probe)
    else:
        monkeypatch.setattr(env_profile, "_probe_posix_login_env", _fake_probe)

    ref = env_profile.start_host_env_auto_refresh(state_dir, interval_sec=0.05, probe_on_start=True)
    assert ref.is_running is True
    assert first_done.wait(timeout=2.0), "Expected immediate startup probe"
    assert second_done.wait(timeout=2.0), "Expected periodic refresh probe"
    env_profile.stop_host_env_auto_refresh(timeout=2.0)
    assert ref.is_running is False

    snap, meta = env_profile.get_host_env_snapshot()
    assert meta["loaded"] is True
    assert snap["AUTO_KEY"].startswith("v")
    last_val = snap["AUTO_KEY"]

    # Failed force_refresh must preserve last valid snapshot while exposing error
    fail_next = True
    snap_after, meta_after = env_profile.get_host_env_snapshot(force_refresh=True)
    assert meta_after["loaded"] is True
    assert snap_after["AUTO_KEY"] == last_val
    assert "simulated timeout" in meta_after["error"]

    # Disabled probe env var skips probing entirely
    prev_calls = calls
    monkeypatch.setenv("COSMOS_DISABLE_HOST_ENV_PROBE", "1")
    env_profile.start_host_env_auto_refresh(state_dir, interval_sec=0.03, probe_on_start=True)
    time.sleep(0.1)
    env_profile.stop_host_env_auto_refresh(timeout=2.0)
    assert calls == prev_calls


def test_studio_custom_env_ui_contract() -> None:
    html_txt = (REPO_ROOT / "src" / "cosmos_mcp" / "studio" / "static" / "index.html").read_text(encoding="utf-8")
    js_txt = (REPO_ROOT / "src" / "cosmos_mcp" / "studio" / "static" / "studio.js").read_text(encoding="utf-8")
    for el_id in (
        "custom-env-key-input",
        "custom-env-val-input",
        "save-custom-env-btn",
        "studio-custom-env-list",
        "clear-custom-env-btn",
    ):
        assert f'id="{el_id}"' in html_txt, f"Missing #{el_id} in index.html"
        assert el_id in js_txt, f"Missing #{el_id} wiring in studio.js"
    for tok in ("/api/studio/env", 'action: "set"', 'action: "unset"', 'action: "clear"'):
        assert tok in js_txt, f"Missing {tok} in studio.js"


def test_studio_remote_unlock_renders_dashboard_without_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    monkeypatch.setenv("COSMOS_DISABLE_HOST_ENV_PROBE", "1")
    studio_pw = "TestStudioPass#2026"
    monkeypatch.setenv("COSMOS_STUDIO_PASSWORD", studio_pw)
    st_dir = tmp_path / "st_remote_unlock"
    ws_dir = tmp_path / "ws_remote_unlock"
    ws_dir.mkdir(parents=True, exist_ok=True)
    port = 18979
    pub_origin = "https://demo.example.com"
    app = create_standalone_app(
        state_dir=str(st_dir),
        workspace=str(ws_dir),
        tier="L3",
        prefix="pc",
        tunnel_mode="custom",
        public_url=pub_origin,
        port=port,
    )
    with TestClient(app, base_url=pub_origin, client=("203.0.113.10", 54321)) as client:
        r_page = client.get("/studio")
        assert r_page.status_code == 200
        m_boot = re.search(r'<script[^>]*id="studio-boot-data"[^>]*>(.*?)</script>', r_page.text, re.S)
        assert m_boot is not None, "Missing #studio-boot-data in /studio HTML"
        boot_doc = json.loads(m_boot.group(1))
        assert boot_doc["locked"] is True

        r_unlock = client.post(
            "/api/studio/unlock",
            json={"owner_password": studio_pw, "csrf": boot_doc["csrf_token"]},
            headers={"Origin": pub_origin},
        )
        assert r_unlock.status_code == 200, r_unlock.text
        assert "cosmos_studio_sid" in r_unlock.headers.get("set-cookie", "")
        unlock_doc = r_unlock.json()
        assert unlock_doc["ok"] is True
        assert unlock_doc["locked"] is False
        assert unlock_doc["unlocked"] is True
        assert "env_status" in unlock_doc

        r_env = client.get("/api/studio/env", headers={"X-Studio-CSRF": unlock_doc["csrf_token"]})
        assert r_env.status_code == 200, r_env.text
        env_doc = r_env.json()
        assert env_doc["ok"] is True

    node_exe = shutil.which("node")
    if not node_exe:
        pytest.skip("node not available for JS unlock runtime harness")

    js_path = REPO_ROOT / "src" / "cosmos_mcp" / "studio" / "static" / "studio.js"
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const payload = JSON.parse(fs.readFileSync(0, "utf8"));

const errors = [];
const fetchedUrls = [];
const elements = new Map();

function makeEl(id, tag = "div") {
  const listeners = new Map();
  const attrs = new Map();
  const el = {
    id,
    tagName: tag.toUpperCase(),
    value: "",
    textContent: "",
    innerHTML: "",
    className: "",
    checked: false,
    disabled: false,
    style: { display: "", cssText: "" },
    dataset: {},
    children: [],
    classList: {
      add() {}, remove() {}, toggle() {}, contains() { return false; },
    },
    setAttribute(k, v) { attrs.set(k, String(v)); },
    getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
    hasAttribute(k) { return attrs.has(k); },
    removeAttribute(k) { attrs.delete(k); },
    appendChild(c) { this.children.push(c); return c; },
    removeChild(c) { this.children = this.children.filter((x) => x !== c); },
    get firstChild() { return this.children[0] || null; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(ev) {
      for (const fn of listeners.get(ev.type) || []) fn(ev);
    },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    focus() {},
    blur() {},
    click() { this.dispatchEvent({ type: "click", preventDefault() {}, target: this }); },
    scrollIntoView() {},
    closest() { return null; },
    contains() { return false; },
  };
  if (id) elements.set(id, el);
  return el;
}

const bootEl = makeEl("studio-boot-data", "script");
bootEl.textContent = JSON.stringify(payload.boot);
const lockPanel = makeEl("remote-lock-panel", "section");
lockPanel.style.display = "none";
const mainContent = makeEl("studio-main-content", "main");
mainContent.style.display = "block";
const unlockForm = makeEl("remote-unlock-form", "form");
const pwInput = makeEl("remote-pw-input", "input");
const envSub = makeEl("studio-env-sub", "div");
const envList = makeEl("studio-custom-env-list", "ul");
const clearBtn = makeEl("clear-custom-env-btn", "button");
const csrfMeta = makeEl("", "meta");
csrfMeta.setAttribute("content", payload.boot.csrf_token || "");

const docListeners = new Map();
const document = {
  readyState: "complete",
  documentElement: makeEl("html", "html"),
  body: makeEl("body", "body"),
  head: makeEl("head", "head"),
  getElementById(id) {
    if (!elements.has(id)) makeEl(id);
    return elements.get(id);
  },
  querySelector(sel) {
    if (sel === 'meta[name="studio-csrf"]') return csrfMeta;
    return null;
  },
  querySelectorAll() { return []; },
  createElement(tag) { return makeEl("", tag); },
  createTextNode(t) { return { textContent: String(t) }; },
  addEventListener(type, fn) {
    if (!docListeners.has(type)) docListeners.set(type, []);
    docListeners.get(type).push(fn);
  },
  removeEventListener() {},
  createDocumentFragment() { return makeEl("", "fragment"); },
};

const storage = new Map();
const localStorage = {
  getItem(k) { return storage.has(k) ? storage.get(k) : null; },
  setItem(k, v) { storage.set(k, String(v)); },
  removeItem(k) { storage.delete(k); },
};

const windowObj = {
  document,
  localStorage,
  location: { href: "https://demo.example.com/studio", origin: "https://demo.example.com", hash: "", pathname: "/studio", search: "", reload() {} },
  history: { replaceState() {}, pushState() {} },
  navigator: { language: "zh-CN", clipboard: { writeText: async () => {} } },
  matchMedia: () => ({ matches: false, addEventListener() {}, addListener() {} }),
  addEventListener() {},
  removeEventListener() {},
  setTimeout: (fn) => 0,
  clearTimeout: () => {},
  setInterval: () => 0,
  clearInterval: () => {},
  requestAnimationFrame: () => 0,
  fetch: async (url) => {
    fetchedUrls.push(String(url));
    if (String(url).includes("/api/studio/unlock")) {
      return { ok: true, status: 200, json: async () => payload.unlock, text: async () => JSON.stringify(payload.unlock) };
    }
    if (String(url).includes("/api/studio/env")) {
      return { ok: true, status: 200, json: async () => payload.env, text: async () => JSON.stringify(payload.env) };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true }), text: async () => '{"ok":true}' };
  },
};
windowObj.window = windowObj;

process.on("unhandledRejection", (err) => errors.push("unhandledRejection: " + (err && err.stack || err)));
process.on("uncaughtException", (err) => errors.push("uncaughtException: " + (err && err.stack || err)));

const ctx = vm.createContext({
  ...windowObj,
  console,
  Promise,
  JSON,
  Object,
  Array,
  String,
  Number,
  Boolean,
  Math,
  Date,
  RegExp,
  Map,
  Set,
  Error,
  TypeError,
  ReferenceError,
  encodeURIComponent,
  decodeURIComponent,
  parseInt,
  parseFloat,
  isNaN,
  URL,
  URLSearchParams,
});

const src = fs.readFileSync(payload.js_path, "utf8");
vm.runInContext(src, ctx, { filename: "studio.js" });

(async () => {
  if (lockPanel.style.display !== "block" || mainContent.style.display !== "none") {
    throw new Error(`Expected locked initial state, got lock=${lockPanel.style.display}, main=${mainContent.style.display}`);
  }
  pwInput.value = payload.password;
  unlockForm.dispatchEvent({ type: "submit", preventDefault() {} });
  await new Promise((r) => setTimeout(r, 80));

  if (errors.length) throw new Error(errors.join("\n"));
  if (lockPanel.style.display !== "none" || mainContent.style.display !== "block") {
    throw new Error(`Dashboard not shown after unlock without refresh: lock=${lockPanel.style.display}, main=${mainContent.style.display}`);
  }
  if (!envSub.textContent.includes("宿主机快照")) {
    throw new Error(`Expected env status text updated, got: ${envSub.textContent}`);
  }
  if (!fetchedUrls.some((u) => u.includes("/api/studio/env"))) {
    throw new Error(`Expected /api/studio/env to be fetched after unlock, got: ${JSON.stringify(fetchedUrls)}`);
  }
  console.log("UNLOCK_NO_REFRESH_OK");
})().catch((e) => {
  console.error(e && e.stack || e);
  process.exit(1);
});
"""
    proc = subprocess.run(
        [node_exe, "-e", harness],
        input=json.dumps(
            {
                "js_path": str(js_path),
                "boot": boot_doc,
                "unlock": unlock_doc,
                "env": env_doc,
                "password": studio_pw,
            }
        ),
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "UNLOCK_NO_REFRESH_OK" in proc.stdout
