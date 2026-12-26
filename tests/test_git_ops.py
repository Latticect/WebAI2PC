from __future__ import annotations

import asyncio
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Tuple
from unittest.mock import patch as _mock_patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from cosmos_mcp.core import git_ops as git_core_ops  # noqa: E402
from cosmos_mcp.core.config import DEFAULT_CORE_TOOLS, MIXED_TOOL_READONLY_ACTIONS, LiveRuntimePolicy  # noqa: E402
from cosmos_mcp.core.guard import (  # noqa: E402
    ERR_SESSION_SHELL_DISABLED,
    WorkspaceGuard,
    session_confinement_scope,
)
from cosmos_mcp.core.proc import ProcessManager, win32_no_window_flags  # noqa: E402
from cosmos_mcp.protocol.dispatcher import KernelDispatcher  # noqa: E402
from cosmos_mcp.protocol.tools import build_core_tools  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git executable not available")


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=win32_no_window_flags(),
        check=True,
    )
    return proc.stdout


def _init_repo_with_remote(tmp_path: Path) -> Tuple[Path, Path]:
    bare = tmp_path / "remote.git"
    bare.mkdir()
    subprocess.run(
        ["git", "init", "--bare", "-b", "main", str(bare)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=win32_no_window_flags(),
        check=True,
    )

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(
        ["git", "init", "-b", "main", str(repo)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=win32_no_window_flags(),
        check=True,
    )
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "remote", "add", "origin", str(bare))

    (repo / "README.md").write_text("line1\nline2\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial commit")
    _git(repo, "push", "-u", "origin", "main")
    return repo, bare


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


def test_git_ops_schema_17_core_tools_and_l1_l2_readonly_projection(tmp_path: Path) -> None:
    repo, _bare = _init_repo_with_remote(tmp_path)
    assert len(DEFAULT_CORE_TOOLS) == 17
    assert "git_ops" in DEFAULT_CORE_TOOLS
    assert MIXED_TOOL_READONLY_ACTIONS["git_ops"] == ("status", "diff", "diff_stat", "log")

    _pol3, disp3, _g3, _pm3 = _build_dispatcher(repo, tmp_path / "st3", tier="L3")
    l3_tools = {t["name"]: t for t in disp3.list_tool_dicts()}
    assert len(l3_tools) == 17
    assert l3_tools["pc_git_ops"]["inputSchema"]["properties"]["action"]["enum"] == list(
        git_core_ops.GIT_ALL_ACTIONS
    )

    for tier_k in ("L1", "L2"):
        _pol_r, disp_r, _g_r, _pm_r = _build_dispatcher(repo, tmp_path / f"st_{tier_k}", tier=tier_k)
        ro_tools = {t["name"]: t for t in disp_r.list_tool_dicts()}
        assert ro_tools["pc_git_ops"]["inputSchema"]["properties"]["action"]["enum"] == [
            "status",
            "diff",
            "diff_stat",
            "log",
        ]
        st_res, st_err = asyncio.run(disp_r.call_tool_raw("pc_git_ops", {"action": "status", "cwd": str(repo)}))
        assert not st_err and st_res["ok"] is True
        wr_res, wr_err = asyncio.run(
            disp_r.call_tool_raw("pc_git_ops", {"action": "commit", "cwd": str(repo), "message": "nope"})
        )
        assert wr_err is True and wr_res["ok"] is False
        assert wr_res.get("error_code") == "ERR_READONLY_ACTION_BLOCKED"

    # /mcp/readonly projection
    ro_ep_tools = {t["name"]: t for t in disp3.list_tool_dicts(readonly_only=True)}
    assert ro_ep_tools["pc_git_ops"]["inputSchema"]["properties"]["action"]["enum"] == [
        "status",
        "diff",
        "diff_stat",
        "log",
    ]
    ro_blk, ro_err = asyncio.run(
        disp3.call_tool_raw(
            "pc_git_ops",
            {"action": "add", "cwd": str(repo), "all": True},
            readonly_only=True,
        )
    )
    assert ro_err is True and ro_blk["ok"] is False
    assert ro_blk.get("error_code") == "ERR_READONLY_ACTION_BLOCKED"


def test_git_ops_readonly_status_diff_diff_stat_and_log(tmp_path: Path) -> None:
    repo, _bare = _init_repo_with_remote(tmp_path)
    guard = WorkspaceGuard(workspace_roots=[repo], restrict_to_workspace=True, state_root=tmp_path / "state")

    (repo / "README.md").write_text("line1\nline2\nline3\n", encoding="utf-8")
    (repo / "new_file.txt").write_text("hello\n", encoding="utf-8")
    (repo / "staged_file.txt").write_text("staged\n", encoding="utf-8")
    _git(repo, "add", "staged_file.txt")

    st = git_core_ops.run_git_ops(action="status", cwd=repo, guard=guard)
    assert st["ok"] is True
    assert st["branch"] == "main"
    assert st["clean"] is False
    assert "README.md" in st["modified"]
    assert "new_file.txt" in st["untracked"]
    assert "staged_file.txt" in st["staged"]

    df = git_core_ops.run_git_ops(action="diff", cwd=repo, paths=["README.md"], guard=guard)
    assert df["ok"] is True
    assert "+line3" in df["diff"]

    df_s = git_core_ops.run_git_ops(action="diff", cwd=repo, staged=True, guard=guard)
    assert df_s["ok"] is True
    assert "staged_file.txt" in df_s["diff"]

    ds = git_core_ops.run_git_ops(action="diff_stat", cwd=repo, guard=guard)
    assert ds["ok"] is True
    assert ds["files_changed"] == 1
    assert ds["insertions"] == 1
    assert ds["deletions"] == 0

    lg = git_core_ops.run_git_ops(action="log", cwd=repo, limit=5, grep="initial", guard=guard)
    assert lg["ok"] is True
    assert lg["count"] == 1
    assert lg["commits"][0]["subject"] == "initial commit"


def test_git_ops_write_workflow_add_commit_branch_checkout_stash_push_pull(tmp_path: Path) -> None:
    repo, bare = _init_repo_with_remote(tmp_path)
    guard = WorkspaceGuard(workspace_roots=[repo], restrict_to_workspace=True, state_root=tmp_path / "state")

    # 1) Create & switch branch
    co = git_core_ops.run_git_ops(action="checkout", cwd=repo, branch="feat/demo", create=True, guard=guard)
    assert co["ok"] is True
    assert co["branch"] == "feat/demo"
    assert co["created"] is True

    # 2) Stage & commit with quotes, $var, backticks, newline & CJK
    (repo / "feature.py").write_text("VAL = 1\n", encoding="utf-8")
    add_r = git_core_ops.run_git_ops(action="add", cwd=repo, paths=["feature.py"], guard=guard)
    assert add_r["ok"] is True
    assert "feature.py" in add_r["staged"]

    msg = 'feat: handle "quotes" $HOME `ticks`\n\n中文多行说明'
    cm = git_core_ops.run_git_ops(action="commit", cwd=repo, message=msg, guard=guard)
    assert cm["ok"] is True
    assert len(cm["sha"]) == 40
    saved_msg = _git(repo, "log", "-1", "--format=%B").strip()
    assert saved_msg == msg

    # 3) Stash push / list / pop
    (repo / "feature.py").write_text("VAL = 2\n", encoding="utf-8")
    sp = git_core_ops.run_git_ops(action="stash", cwd=repo, stash_action="push", message="wip", guard=guard)
    assert sp["ok"] is True
    sl = git_core_ops.run_git_ops(action="stash", cwd=repo, stash_action="list", guard=guard)
    assert sl["ok"] is True and sl["count"] == 1
    pop_r = git_core_ops.run_git_ops(action="stash", cwd=repo, stash_action="pop", guard=guard)
    assert pop_r["ok"] is True
    assert (repo / "feature.py").read_text(encoding="utf-8") == "VAL = 2\n"
    _git(repo, "checkout", "--", "feature.py")

    # 4) Push feature branch to local bare remote
    push_r = git_core_ops.run_git_ops(
        action="push", cwd=repo, remote="origin", branch="feat/demo", set_upstream=True, guard=guard
    )
    assert push_r["ok"] is True

    # 5) Pull from a second clone
    clone2 = tmp_path / "clone2"
    subprocess.run(
        ["git", "clone", "-b", "feat/demo", str(bare), str(clone2)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=win32_no_window_flags(),
        check=True,
    )
    guard2 = WorkspaceGuard(workspace_roots=[clone2], restrict_to_workspace=True, state_root=tmp_path / "state2")
    pull_r = git_core_ops.run_git_ops(action="pull", cwd=clone2, ff_only=True, guard=guard2)
    assert pull_r["ok"] is True

    # 6) Branch create, rename, list, safe delete
    bc = git_core_ops.run_git_ops(action="branch", cwd=repo, branch_action="create", branch="tmp-old", guard=guard)
    assert bc["ok"] is True
    brn = git_core_ops.run_git_ops(
        action="branch", cwd=repo, branch_action="rename", branch="tmp-old", new_name="tmp-new", guard=guard
    )
    assert brn["ok"] is True
    bl = git_core_ops.run_git_ops(action="branch", cwd=repo, branch_action="list", guard=guard)
    assert bl["ok"] is True
    assert any(b["name"] == "tmp-new" for b in bl["branches"])
    bd = git_core_ops.run_git_ops(action="branch", cwd=repo, branch_action="delete", branch="tmp-new", guard=guard)
    assert bd["ok"] is True


def test_git_ops_security_guardrails_protected_branches_force_destructive_and_injection(tmp_path: Path) -> None:
    repo, _bare = _init_repo_with_remote(tmp_path)
    guard = WorkspaceGuard(workspace_roots=[repo], restrict_to_workspace=True, state_root=tmp_path / "state")

    # Protected branch & force push checks
    p_prot = git_core_ops.run_git_ops(action="push", cwd=repo, branch="main", guard=guard)
    assert p_prot["ok"] is False and p_prot["error_code"] == "ERR_GIT_PROTECTED_BRANCH"

    p_fwl_prot = git_core_ops.run_git_ops(
        action="push", cwd=repo, branch="main", force_with_lease=True, confirm_protected=True, guard=guard
    )
    assert p_fwl_prot["ok"] is False and p_fwl_prot["error_code"] == "ERR_GIT_PROTECTED_BRANCH"

    p_force = git_core_ops.run_git_ops(action="push", cwd=repo, branch="feat/demo", force=True, guard=guard)
    assert p_force["ok"] is False and p_force["error_code"] == "ERR_GIT_FORCE_PUSH_BLOCKED"

    # Amend on main blocked
    am = git_core_ops.run_git_ops(action="commit", cwd=repo, amend=True, message="rewrite", guard=guard)
    assert am["ok"] is False and am["error_code"] == "ERR_GIT_PROTECTED_BRANCH"

    # Branch delete protected / force
    bd_prot = git_core_ops.run_git_ops(action="branch", cwd=repo, branch_action="delete", branch="main", guard=guard)
    assert bd_prot["ok"] is False and bd_prot["error_code"] == "ERR_GIT_PROTECTED_BRANCH"
    bd_force = git_core_ops.run_git_ops(
        action="branch", cwd=repo, branch_action="delete", branch="feat/x", force=True, guard=guard
    )
    assert bd_force["ok"] is False and bd_force["error_code"] == "ERR_GIT_DESTRUCTIVE_BLOCKED"

    # Stash drop/clear blocked
    for sa in ("drop", "clear"):
        sr = git_core_ops.run_git_ops(action="stash", cwd=repo, stash_action=sa, guard=guard)
        assert sr["ok"] is False and sr["error_code"] == "ERR_GIT_DESTRUCTIVE_BLOCKED"

    # Checkout force / discard paths blocked
    cf = git_core_ops.run_git_ops(action="checkout", cwd=repo, branch="main", force=True, guard=guard)
    assert cf["ok"] is False and cf["error_code"] == "ERR_GIT_DESTRUCTIVE_BLOCKED"
    cp = git_core_ops.run_git_ops(action="checkout", cwd=repo, branch="main", paths=["README.md"], guard=guard)
    assert cp["ok"] is False and cp["error_code"] == "ERR_GIT_DESTRUCTIVE_BLOCKED"

    # Option injection blocked
    inj_b = git_core_ops.run_git_ops(action="checkout", cwd=repo, branch="--upload-pack=evil", guard=guard)
    assert inj_b["ok"] is False and inj_b["error_code"] == "INVALID_PARAMETER"
    inj_r = git_core_ops.run_git_ops(action="push", cwd=repo, remote="--exec=evil", branch="feat/x", guard=guard)
    assert inj_r["ok"] is False and inj_r["error_code"] == "INVALID_PARAMETER"
    inj_l = git_core_ops.run_git_ops(action="log", cwd=repo, ref="-n", guard=guard)
    assert inj_l["ok"] is False and inj_l["error_code"] == "INVALID_PARAMETER"

    # Repo-root escape outside restricted workspace blocked
    outer = tmp_path / "outer"
    inner = outer / "inner"
    inner.mkdir(parents=True)
    subprocess.run(
        ["git", "init", "-b", "main", str(outer)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        creationflags=win32_no_window_flags(),
        check=True,
    )
    inner_guard = WorkspaceGuard(workspace_roots=[inner], restrict_to_workspace=True, state_root=tmp_path / "st_in")
    esc = git_core_ops.run_git_ops(action="status", cwd=inner, guard=inner_guard)
    assert esc["ok"] is False and esc.get("blocked_by_guardrail") is True

    # allow_native_shell=False allows read-only status, blocks mutating commit
    _pol, disp, g_d, _pm = _build_dispatcher(repo, tmp_path / "st_conf", tier="L3")
    with session_confinement_scope(
        {"session_id": "s_ns", "lock_mode": "unlocked", "allow_native_shell": False}
    ):
        assert git_core_ops.run_git_ops(action="status", cwd=repo, guard=g_d)["ok"] is True
        blk_c = git_core_ops.run_git_ops(action="commit", cwd=repo, message="nope", guard=g_d)
        assert blk_c["ok"] is False and blk_c["error_code"] == ERR_SESSION_SHELL_DISABLED

    with _mock_patch(
        "cosmos_mcp.protocol.dispatcher.compat_get_session_security_profile",
        return_value={
            "session_id": "s_ns_disp",
            "lock_mode": "unlocked",
            "locked_roots": [],
            "allow_native_shell": False,
            "max_tier": "inherit",
        },
    ):
        ok_ro, _ = asyncio.run(
            disp.call_tool_raw("pc_git_ops", {"action": "status", "cwd": str(repo), "session_id": "s_ns_disp"})
        )
        assert ok_ro["ok"] is True
        blk_rw, _ = asyncio.run(
            disp.call_tool_raw(
                "pc_git_ops",
                {"action": "commit", "cwd": str(repo), "message": "x", "session_id": "s_ns_disp"},
            )
        )
        assert blk_rw["ok"] is False and blk_rw.get("error_code") == ERR_SESSION_SHELL_DISABLED

    # Refspec bypass blocked (`HEAD:main`, `:main`, `+feat/demo:feat/demo`)
    for refspec_bad in ("HEAD:main", ":main"):
        rs_r = git_core_ops.run_git_ops(action="push", cwd=repo, branch=refspec_bad, guard=guard)
        assert rs_r["ok"] is False and rs_r.get("blocked_by_guardrail") is True
        assert rs_r["error_code"] == "ERR_GIT_REFSPEC_BLOCKED"
    rs_plus = git_core_ops.run_git_ops(action="push", cwd=repo, branch="+feat/demo:feat/demo", guard=guard)
    assert rs_plus["ok"] is False and rs_plus.get("blocked_by_guardrail") is True
    assert rs_plus["error_code"] == "ERR_GIT_FORCE_PUSH_BLOCKED"

    # Remote protocol/URL injection blocked
    rem_ext = git_core_ops.run_git_ops(action="push", cwd=repo, remote="ext::sh -c id", branch="feat/demo", guard=guard)
    assert rem_ext["ok"] is False and rem_ext["error_code"] == "INVALID_PARAMETER"
    rem_url = git_core_ops.run_git_ops(action="pull", cwd=repo, remote="https://evil.example/repo.git", guard=guard)
    assert rem_url["ok"] is False and rem_url["error_code"] == "INVALID_PARAMETER"

    # Path traversal blocked across read/write actions
    trav = git_core_ops.run_git_ops(action="diff", cwd=repo, paths=["../outside.txt"], guard=guard)
    assert trav["ok"] is False and trav.get("blocked_by_guardrail") is True

    # CJK / non-ASCII filename handled cleanly without octal escaping
    cjk_name = "中文文件.txt"
    (repo / cjk_name).write_text("你好\n", encoding="utf-8")
    st_cjk = git_core_ops.run_git_ops(action="status", cwd=repo, guard=guard)
    assert st_cjk["ok"] is True and cjk_name in st_cjk["untracked"]
    add_cjk = git_core_ops.run_git_ops(action="add", cwd=repo, paths=[cjk_name], guard=guard)
    assert add_cjk["ok"] is True and cjk_name in add_cjk["staged"]
    ds_cjk = git_core_ops.run_git_ops(action="diff_stat", cwd=repo, staged=True, guard=guard)
    assert ds_cjk["ok"] is True and any(f["path"] == cjk_name for f in ds_cjk["files"])

    # add(all=True) respects protect_dotenv_files guardrail
    env_guard = WorkspaceGuard(
        workspace_roots=[repo],
        restrict_to_workspace=True,
        state_root=tmp_path / "st_env",
        protect_dotenv_files=True,
    )
    (repo / ".env").write_text("SECRET_KEY=dummy\n", encoding="utf-8")
    add_env = git_core_ops.run_git_ops(action="add", cwd=repo, all=True, guard=env_guard)
    assert add_env["ok"] is False and add_env.get("blocked_by_guardrail") is True
