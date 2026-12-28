"""
Layer 0 Structured Git Operations Primitive (`cosmos_mcp.core.git_ops`).

Pure Python >=3.10 standard-library implementation providing shell-free,
windowless (`CREATE_NO_WINDOW`) Git operations with:
1. Strict argv-list execution (zero shell interpolation, zero quote-escaping bugs)
   and non-interactive environment (`GIT_TERMINAL_PROMPT=0`, `GCM_INTERACTIVE=never`).
2. Read-only hardening (`-c core.fsmonitor=false -c core.hooksPath=`) and strict
   repo-root boundary enforcement against workspace roots and `full_jail` locks.
3. Mixed permission split:
   - Read-only (`status`, `diff`, `diff_stat`, `log`): allowed in `L1`/`L2`/`/mcp/readonly`.
   - Write/state-changing (`add`, `commit`, `push`, `pull`, `stash`, `checkout`, `branch`):
     restricted to `L3`/`L4`, blocked on read-only endpoints and when `allow_native_shell=False`.
4. Safety guardrails blocking option injection (`-` prefix), bare `--force` push,
   force branch delete (`-D`), `stash drop`/`clear`, destructive `checkout -f`/`-- <paths>`,
   and unconfirmed writes/pushes to protected branches (`main`/`master`/`prod`/`production`/`release/*`).
"""
from __future__ import annotations

import contextvars
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from cosmos_mcp.core.guard import (
    DEFAULT_GUARD,
    ERR_SESSION_DIRECTORY_LOCKED,
    ERR_SESSION_READONLY_LOCKED,
    ERR_SESSION_SHELL_DISABLED,
    WorkspaceGuard,
    canonical_realpath,
    get_active_session_confinement,
)
from cosmos_mcp.core.path_heal import heal_and_resolve_path
from cosmos_mcp.core.proc import decode_process_bytes, win32_no_window_flags

GIT_READONLY_ACTIONS: Tuple[str, ...] = ("status", "diff", "diff_stat", "log")
GIT_WRITE_ACTIONS: Tuple[str, ...] = ("add", "commit", "push", "pull", "stash", "checkout", "branch")
GIT_ALL_ACTIONS: Tuple[str, ...] = GIT_READONLY_ACTIONS + GIT_WRITE_ACTIONS

DEFAULT_GIT_DIFF_MAX_CHARS = 24000
MAX_GIT_DIFF_CHARS = 200000
MAX_GIT_LOG_LIMIT = 100
DEFAULT_GIT_TIMEOUT_RO = 30.0
DEFAULT_GIT_TIMEOUT_RW = 60.0

_PROTECTED_BRANCH_EXACT = frozenset({"main", "master", "prod", "production"})
_PROTECTED_BRANCH_PREFIXES: Tuple[str, ...] = ("release/",)
_STASH_REF_RE = re.compile(r"^stash@\{\d+\}$")
_REMOTE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _default_guard(guard: Optional[WorkspaceGuard]) -> WorkspaceGuard:
    return guard if guard is not None else DEFAULT_GUARD


def _is_protected_branch(branch: str) -> bool:
    clean = str(branch or "").strip()
    if clean.startswith("refs/heads/"):
        clean = clean[len("refs/heads/") :]
    low = clean.lower()
    if not low:
        return False
    if low in _PROTECTED_BRANCH_EXACT:
        return True
    return any(low.startswith(pfx) for pfx in _PROTECTED_BRANCH_PREFIXES)


def _validate_git_token(val: Any, field_name: str, *, allow_empty: bool = False) -> Tuple[str, Optional[str]]:
    s = str(val or "").strip()
    if not s:
        if allow_empty:
            return "", None
        return "", f"`{field_name}` is required."
    if any(ch in s for ch in ("\x00", "\r", "\n")):
        return "", f"`{field_name}` contains forbidden control characters."
    if s.startswith("-"):
        return "", f"`{field_name}` cannot start with '-' (option injection blocked)."
    return s, None


def _validate_remote_name(val: Any, *, allow_empty: bool = False) -> Tuple[str, Optional[str]]:
    s, err = _validate_git_token(val, "remote", allow_empty=allow_empty)
    if err or not s:
        return s, err
    if not _REMOTE_NAME_RE.fullmatch(s):
        return "", (
            f"Invalid `remote` name `{s}`: only alphanumeric, '.', '_', and '-' characters are permitted "
            "(protocol/URL injection blocked)."
        )
    return s, None


def _validate_push_branch(val: Any) -> Tuple[str, Optional[Dict[str, Any]]]:
    s, err = _validate_git_token(val, "branch")
    if err:
        return "", {"error_code": "INVALID_PARAMETER", "error": err}
    if any(ch.isspace() for ch in s):
        return "", {"error_code": "INVALID_PARAMETER", "error": f"Invalid `branch` name `{s}`: whitespace is not allowed."}
    if s.startswith("+"):
        return "", {
            "blocked_by_guardrail": True,
            "error_code": "ERR_GIT_FORCE_PUSH_BLOCKED",
            "error": "Force-push refspec (`+...`) is prohibited.",
        }
    if ":" in s:
        return "", {
            "blocked_by_guardrail": True,
            "error_code": "ERR_GIT_REFSPEC_BLOCKED",
            "error": "Refspec mapping or remote deletion (`src:dst` / `:branch`) is prohibited in `push`; pass a single branch name.",
        }
    return s, None


def _validate_repo_relative_paths(
    paths: Sequence[str],
    repo_root: Path,
    guard: WorkspaceGuard,
    *,
    write_mode: bool,
    action: str,
) -> Optional[Dict[str, Any]]:
    mode_lbl = "write" if write_mode else "read"
    for rel_p in paths:
        cand_p = Path(rel_p)
        resolved_p = canonical_realpath(cand_p if cand_p.is_absolute() else (repo_root / cand_p))
        if not _path_under_roots(resolved_p, [repo_root]):
            return {
                "ok": False,
                "action": action,
                "repo_root": str(repo_root),
                "blocked_by_guardrail": True,
                "error_code": "ERR_PATH_BLOCKED",
                "error": f"Path `{rel_p}` escapes Git repository root `{repo_root}`.",
            }
        p_err = guard.check_path_access(resolved_p, mode=mode_lbl, tool_name="git_ops")
        if p_err:
            return {
                "ok": False,
                "action": action,
                "repo_root": str(repo_root),
                "blocked_by_guardrail": True,
                "error_code": "ERR_PATH_BLOCKED",
                "error": f"Path `{rel_p}` blocked by guardrail: {p_err}",
            }
    return None


def _coerce_paths(raw: Any) -> Tuple[List[str], Optional[str]]:
    if raw is None or raw == "":
        return [], None
    items: List[Any]
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return [], None
        if s.startswith("["):
            try:
                parsed = json.loads(s)
            except Exception as exc:
                return [], f"`paths` JSON string is invalid: {exc}"
            if not isinstance(parsed, list):
                return [], "`paths` JSON value must be an array."
            items = parsed
        else:
            items = [s]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        return [], "`paths` must be a string or list of path strings."

    cleaned: List[str] = []
    for idx, el in enumerate(items):
        p_s = str(el or "").strip()
        if not p_s:
            continue
        if any(ch in p_s for ch in ("\x00", "\r", "\n")):
            return [], f"`paths[{idx}]` contains forbidden control characters."
        if p_s.startswith("-"):
            return [], f"`paths[{idx}]` cannot start with '-' (option injection blocked)."
        cleaned.append(p_s)
    return cleaned, None


_GIT_ENV_SCOPE: contextvars.ContextVar[Tuple[Optional[Path], Optional[Path]]] = contextvars.ContextVar(
    "_cosmos_git_env_scope",
    default=(None, None),
)


def _git_env(
    state_root: Optional[Path] = None,
    product_root: Optional[Path] = None,
    *,
    readonly: bool = False,
    case_insensitive: Optional[bool] = None,
) -> Dict[str, str]:
    from cosmos_mcp.core.env_profile import get_env_ci, merge_host_and_custom_env, set_env_ci

    sc_state, sc_prod = _GIT_ENV_SCOPE.get()
    eff_state = state_root if state_root is not None else sc_state
    eff_prod = product_root if product_root is not None else sc_prod
    eff_ci = (sys.platform == "win32") if case_insensitive is None else bool(case_insensitive)
    base = dict(os.environ)
    env, custom_path_dirs, host_path_dirs = merge_host_and_custom_env(
        base,
        state_root=eff_state,
        product_root=eff_prod,
        include_custom_env=(not readonly),
    )
    sep = os.pathsep
    existing_path = get_env_ci(env, "PATH", "", case_insensitive=eff_ci)
    path_parts = custom_path_dirs + host_path_dirs + ([existing_path] if existing_path else [])
    seen_p = set()
    dedup_p: List[str] = []
    for part in sep.join(path_parts).split(sep):
        if not part:
            continue
        pk = part.lower() if eff_ci else part
        if pk not in seen_p:
            seen_p.add(pk)
            dedup_p.append(part)
    if dedup_p:
        set_env_ci(env, "PATH", sep.join(dedup_p), case_insensitive=eff_ci)
    set_env_ci(env, "GIT_TERMINAL_PROMPT", "0", case_insensitive=eff_ci)
    set_env_ci(env, "GCM_INTERACTIVE", "never", case_insensitive=eff_ci)
    set_env_ci(env, "GIT_PAGER", "cat", case_insensitive=eff_ci)
    set_env_ci(env, "LC_ALL", "C.UTF-8", case_insensitive=eff_ci)
    set_env_ci(env, "LANG", "C.UTF-8", case_insensitive=eff_ci)
    set_env_ci(env, "PYTHONUTF8", "1", case_insensitive=eff_ci)
    return env


def _path_under_roots(target: Path, roots: Sequence[Path]) -> bool:
    t_res = canonical_realpath(target)
    t_key = os.path.normcase(str(t_res))
    for rt in roots:
        r_res = canonical_realpath(rt)
        r_key = os.path.normcase(str(r_res))
        if t_key == r_key:
            return True
        sep = os.sep
        if t_key.startswith(r_key.rstrip("\\/") + sep):
            return True
    return False


def _run_git_raw(
    git_exe: str,
    repo_dir: Path,
    args: Sequence[str],
    *,
    readonly: bool,
    timeout_seconds: float,
    input_bytes: Optional[bytes] = None,
) -> Tuple[int, str, str, bool]:
    prefix: List[str] = ["-c", "core.quotePath=false"]
    if readonly:
        prefix.extend(["-c", "core.fsmonitor=false", "-c", "core.hooksPath="])
    argv = [git_exe, *prefix, "-C", str(repo_dir), *args]
    run_kw: Dict[str, Any] = {
        "capture_output": True,
        "env": _git_env(readonly=readonly),
        "timeout": max(3.0, min(float(timeout_seconds), 120.0)),
        "creationflags": win32_no_window_flags(),
    }
    if input_bytes is not None:
        run_kw["input"] = input_bytes
    else:
        run_kw["stdin"] = subprocess.DEVNULL
    try:
        proc = subprocess.run(argv, **run_kw)
    except subprocess.TimeoutExpired:
        return -9, "", f"git command timed out after {timeout_seconds}s", True
    except OSError as exc:
        return -1, "", f"Failed executing git: {exc}", False
    out_s = decode_process_bytes(proc.stdout or b"")
    err_s = decode_process_bytes(proc.stderr or b"")
    return int(proc.returncode), out_s, err_s, False


def _resolve_git_repo(
    cwd: Union[Path, str],
    guard: WorkspaceGuard,
    git_exe: str,
    *,
    write_mode: bool,
) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
    raw_cwd = str(cwd or "").strip()
    if not raw_cwd:
        if guard.workspace_roots:
            raw_cwd = str(guard.workspace_roots[0])
        else:
            raw_cwd = str(Path.cwd().resolve())

    r_info = heal_and_resolve_path(
        raw_cwd,
        guard,
        mode=("write" if write_mode else "read"),
        must_exist=True,
        expect_dir=True,
        tool_name="git_ops",
    )
    if not r_info["ok"]:
        err_out: Dict[str, Any] = {
            "ok": False,
            "blocked_by_guardrail": bool(r_info.get("blocked_by_guardrail")),
            "error": str(r_info.get("error") or f"Invalid cwd: {raw_cwd}"),
        }
        if r_info.get("error_code"):
            err_out["error_code"] = r_info["error_code"]
        return None, err_out

    cwd_p: Path = r_info["path"]
    rc, out_s, err_s, timed_out = _run_git_raw(
        git_exe,
        cwd_p,
        ["rev-parse", "--show-toplevel"],
        readonly=True,
        timeout_seconds=10.0,
    )
    if timed_out or rc != 0 or not out_s.strip():
        return None, {
            "ok": False,
            "cwd": str(cwd_p),
            "error_code": "ERR_NOT_A_GIT_REPO",
            "error": (err_s or out_s or f"Directory is not inside a Git repository: {cwd_p}").strip(),
        }

    repo_root = canonical_realpath(out_s.strip().splitlines()[0].strip())
    mode_lbl = "write" if write_mode else "read"
    root_err = guard.check_path_access(repo_root, mode=mode_lbl, tool_name="git_ops")
    if root_err:
        return None, {
            "ok": False,
            "blocked_by_guardrail": True,
            "error_code": "ERR_WORKSPACE_BOUNDARY",
            "repo_root": str(repo_root),
            "error": f"Git repository root `{repo_root}` is outside permitted workspace scope: {root_err}",
        }

    conf = get_active_session_confinement()
    if conf is not None:
        lock_mode = str(conf.get("lock_mode") or "unlocked").strip().lower()
        locked_roots = [canonical_realpath(r) for r in (conf.get("locked_roots") or []) if str(r).strip()]
        if lock_mode == "full_jail" and locked_roots and not _path_under_roots(repo_root, locked_roots):
            sid = str(conf.get("session_id") or "current")
            return None, {
                "ok": False,
                "blocked_by_guardrail": True,
                "error_code": ERR_SESSION_DIRECTORY_LOCKED,
                "repo_root": str(repo_root),
                "error": (
                    f"[SESSION DIRECTORY LOCK] ({ERR_SESSION_DIRECTORY_LOCKED}): Session `{sid}` cannot operate on "
                    f"Git repository root `{repo_root}` outside locked directories."
                ),
            }
    return repo_root, None


def _get_current_branch(git_exe: str, repo_root: Path) -> str:
    rc, out_s, _err_s, _to = _run_git_raw(
        git_exe,
        repo_root,
        ["symbolic-ref", "--short", "-q", "HEAD"],
        readonly=True,
        timeout_seconds=10.0,
    )
    if rc == 0:
        return out_s.strip()
    return ""


def _parse_porcelain_v2_status(raw: str) -> Dict[str, Any]:
    branch = ""
    head_oid = ""
    upstream = ""
    ahead = 0
    behind = 0
    staged: List[str] = []
    modified: List[str] = []
    deleted: List[str] = []
    untracked: List[str] = []
    renamed: List[Dict[str, str]] = []
    conflicts: List[str] = []

    for line in (raw or "").splitlines():
        if line.startswith("# branch.oid "):
            head_oid = line[len("# branch.oid ") :].strip()
        elif line.startswith("# branch.head "):
            branch = line[len("# branch.head ") :].strip()
        elif line.startswith("# branch.upstream "):
            upstream = line[len("# branch.upstream ") :].strip()
        elif line.startswith("# branch.ab "):
            parts = line[len("# branch.ab ") :].split()
            for part in parts:
                if part.startswith("+") and part[1:].isdigit():
                    ahead = int(part[1:])
                elif part.startswith("-") and part[1:].isdigit():
                    behind = int(part[1:])
        elif line.startswith("1 "):
            fields = line.split(" ", 8)
            if len(fields) >= 9:
                xy = fields[1]
                p = fields[8]
                x, y = (xy[0], xy[1]) if len(xy) >= 2 else (".", ".")
                if x != ".":
                    staged.append(p)
                if y == "D":
                    deleted.append(p)
                elif y != ".":
                    modified.append(p)
        elif line.startswith("2 "):
            fields = line.split(" ", 9)
            if len(fields) >= 10:
                xy = fields[1]
                pair = fields[9].split("\t", 1)
                new_p = pair[0]
                old_p = pair[1] if len(pair) > 1 else ""
                renamed.append({"path": new_p, "orig_path": old_p, "xy": xy})
                x, y = (xy[0], xy[1]) if len(xy) >= 2 else (".", ".")
                if x != ".":
                    staged.append(new_p)
                if y == "D":
                    deleted.append(new_p)
                elif y != ".":
                    modified.append(new_p)
        elif line.startswith("u "):
            fields = line.split(" ", 10)
            if len(fields) >= 11:
                conflicts.append(fields[10])
        elif line.startswith("? "):
            untracked.append(line[2:])

    total = len(set(staged + modified + deleted + untracked + conflicts + [r["path"] for r in renamed]))
    return {
        "branch": branch,
        "head_oid": head_oid,
        "upstream": upstream,
        "ahead": ahead,
        "behind": behind,
        "staged": staged,
        "modified": modified,
        "deleted": deleted,
        "untracked": untracked,
        "renamed": renamed,
        "conflicts": conflicts,
        "clean": total == 0,
        "total_changes": total,
    }


def _truncate_text(text: str, cap: int, guard: WorkspaceGuard) -> Tuple[str, bool, int, int]:
    redacted = guard.redact_sensitive_output(text or "")
    orig_len = len(redacted)
    eff_cap = max(1000, min(int(cap or DEFAULT_GIT_DIFF_MAX_CHARS), MAX_GIT_DIFF_CHARS))
    if orig_len <= eff_cap:
        return redacted, False, orig_len, orig_len
    trimmed = redacted[:eff_cap] + f"\n... [git output truncated: kept {eff_cap}/{orig_len} chars]"
    return trimmed, True, orig_len, eff_cap


def _build_diff_target_args(
    *,
    staged: bool,
    base_ref: str,
    target_ref: str,
    paths: Sequence[str],
) -> Tuple[List[str], Optional[str]]:
    b_ref, err_b = _validate_git_token(base_ref, "base_ref", allow_empty=True)
    if err_b:
        return [], err_b
    t_ref, err_t = _validate_git_token(target_ref, "target_ref", allow_empty=True)
    if err_t:
        return [], err_t
    args: List[str] = []
    if staged:
        args.append("--cached")
    if b_ref and t_ref:
        args.append(f"{b_ref}..{t_ref}")
    elif b_ref:
        args.append(b_ref)
    elif t_ref:
        args.append(t_ref)
    if paths:
        args.append("--")
        args.extend(paths)
    return args, None


def run_git_ops(
    action: str = "status",
    cwd: Union[Path, str] = "",
    *,
    paths: Any = None,
    staged: bool = False,
    base_ref: str = "",
    target_ref: str = "",
    context_lines: int = 3,
    max_chars: int = DEFAULT_GIT_DIFF_MAX_CHARS,
    limit: int = 20,
    ref: str = "",
    author: str = "",
    grep: str = "",
    since: str = "",
    all: bool = False,
    message: str = "",
    amend: bool = False,
    allow_empty: bool = False,
    remote: str = "origin",
    branch: str = "",
    new_name: str = "",
    create: bool = False,
    start_point: str = "",
    set_upstream: bool = False,
    force_with_lease: bool = False,
    force: bool = False,
    confirm_protected: bool = False,
    ff_only: bool = True,
    rebase: bool = False,
    stash_action: str = "push",
    stash_ref: str = "",
    include_untracked: bool = False,
    branch_action: str = "list",
    timeout_seconds: float = 0.0,
    guard: Optional[WorkspaceGuard] = None,
) -> Dict[str, Any]:
    """Execute structured, shell-free Git operations with mixed L1/L3 permission guardrails."""
    g = _default_guard(guard)
    act = (action or "status").strip().lower()
    if act not in GIT_ALL_ACTIONS:
        return {
            "ok": False,
            "action": act,
            "error_code": "INVALID_PARAMETER",
            "error": f"Unsupported git_ops action `{action}`. Choose from: {', '.join(GIT_ALL_ACTIONS)}.",
        }

    is_write = act in GIT_WRITE_ACTIONS
    if is_write:
        if g.tier in ("L1", "L2"):
            return {
                "ok": False,
                "action": act,
                "blocked_by_guardrail": True,
                "error_code": "ERR_TIER_DENIED",
                "error": f"[GUARD TIER POLICY]: Tier {g.tier} prohibits mutating git_ops action `{act}`.",
            }
        conf_g = get_active_session_confinement()
        if conf_g is not None:
            sid_g = str(conf_g.get("session_id") or "current")
            if str(conf_g.get("max_tier") or "inherit").strip().lower() == "readonly":
                return {
                    "ok": False,
                    "action": act,
                    "blocked_by_guardrail": True,
                    "error_code": ERR_SESSION_READONLY_LOCKED,
                    "error": f"[SESSION READONLY LOCK] ({ERR_SESSION_READONLY_LOCKED}): Session `{sid_g}` prohibits mutating git_ops action `{act}`.",
                }
            if not bool(conf_g.get("allow_native_shell", True)):
                return {
                    "ok": False,
                    "action": act,
                    "blocked_by_guardrail": True,
                    "error_code": ERR_SESSION_SHELL_DISABLED,
                    "error": f"[SESSION SHELL DISABLED] ({ERR_SESSION_SHELL_DISABLED}): Session `{sid_g}` disables mutating git_ops action `{act}`.",
                }

    git_exe = shutil.which("git")
    if not git_exe:
        return {
            "ok": False,
            "action": act,
            "error_code": "ERR_GIT_NOT_FOUND",
            "error": "`git` executable was not found on PATH.",
        }

    scope_tok = _GIT_ENV_SCOPE.set((g.effective_state_root(), g.product_root))
    try:
        return _run_git_ops_scoped(
            act=act,
            is_write=is_write,
            git_exe=git_exe,
            g=g,
            cwd=cwd,
            paths=paths,
            staged=staged,
            base_ref=base_ref,
            target_ref=target_ref,
            context_lines=context_lines,
            max_chars=max_chars,
            limit=limit,
            ref=ref,
            author=author,
            grep=grep,
            since=since,
            all=all,
            message=message,
            amend=amend,
            allow_empty=allow_empty,
            remote=remote,
            branch=branch,
            new_name=new_name,
            create=create,
            start_point=start_point,
            set_upstream=set_upstream,
            force_with_lease=force_with_lease,
            force=force,
            confirm_protected=confirm_protected,
            ff_only=ff_only,
            rebase=rebase,
            stash_action=stash_action,
            stash_ref=stash_ref,
            include_untracked=include_untracked,
            branch_action=branch_action,
            timeout_seconds=timeout_seconds,
        )
    finally:
        _GIT_ENV_SCOPE.reset(scope_tok)


def _run_git_ops_scoped(
    *,
    act: str,
    is_write: bool,
    git_exe: str,
    g: WorkspaceGuard,
    cwd: Union[Path, str],
    paths: Any,
    staged: bool,
    base_ref: str,
    target_ref: str,
    context_lines: int,
    max_chars: int,
    limit: int,
    ref: str,
    author: str,
    grep: str,
    since: str,
    all: bool,
    message: str,
    amend: bool,
    allow_empty: bool,
    remote: str,
    branch: str,
    new_name: str,
    create: bool,
    start_point: str,
    set_upstream: bool,
    force_with_lease: bool,
    force: bool,
    confirm_protected: bool,
    ff_only: bool,
    rebase: bool,
    stash_action: str,
    stash_ref: str,
    include_untracked: bool,
    branch_action: str,
    timeout_seconds: float,
) -> Dict[str, Any]:
    repo_root, repo_err = _resolve_git_repo(cwd, g, git_exe, write_mode=is_write)
    if repo_err is not None or repo_root is None:
        return {**(repo_err or {"ok": False, "error": "Failed to resolve Git repository."}), "action": act}

    eff_timeout = float(timeout_seconds or (DEFAULT_GIT_TIMEOUT_RW if is_write else DEFAULT_GIT_TIMEOUT_RO))
    clean_paths, paths_err = _coerce_paths(paths)
    if paths_err:
        return {"ok": False, "action": act, "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": paths_err}
    if clean_paths and act in ("diff", "diff_stat", "log", "add", "stash"):
        p_blk = _validate_repo_relative_paths(
            clean_paths, repo_root, g, write_mode=is_write, action=act
        )
        if p_blk is not None:
            return p_blk

    if act == "status":
        rc, out_s, err_s, timed_out = _run_git_raw(
            git_exe,
            repo_root,
            ["status", "--porcelain=v2", "--branch", "-uall"],
            readonly=True,
            timeout_seconds=eff_timeout,
        )
        if rc != 0:
            return {
                "ok": False,
                "action": "status",
                "repo_root": str(repo_root),
                "timed_out": timed_out,
                "error": g.redact_sensitive_output((err_s or out_s).strip()),
            }
        parsed = _parse_porcelain_v2_status(out_s)
        return {"ok": True, "action": "status", "repo_root": str(repo_root), "cwd": str(repo_root), **parsed}

    if act == "diff":
        clamped_ctx = max(0, min(int(context_lines if context_lines is not None else 3), 20))
        target_args, t_err = _build_diff_target_args(
            staged=bool(staged), base_ref=base_ref, target_ref=target_ref, paths=clean_paths
        )
        if t_err:
            return {"ok": False, "action": "diff", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": t_err}
        rc, out_s, err_s, timed_out = _run_git_raw(
            git_exe,
            repo_root,
            ["diff", f"-U{clamped_ctx}", *target_args],
            readonly=True,
            timeout_seconds=eff_timeout,
        )
        if rc != 0:
            return {
                "ok": False,
                "action": "diff",
                "repo_root": str(repo_root),
                "timed_out": timed_out,
                "error": g.redact_sensitive_output((err_s or out_s).strip()),
            }
        diff_txt, trunc, orig_c, ret_c = _truncate_text(out_s, max_chars, g)
        return {
            "ok": True,
            "action": "diff",
            "repo_root": str(repo_root),
            "cwd": str(repo_root),
            "staged": bool(staged),
            "diff": diff_txt,
            "truncated": trunc,
            "original_chars": orig_c,
            "returned_chars": ret_c,
        }

    if act == "diff_stat":
        target_args, t_err = _build_diff_target_args(
            staged=bool(staged), base_ref=base_ref, target_ref=target_ref, paths=clean_paths
        )
        if t_err:
            return {"ok": False, "action": "diff_stat", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": t_err}
        rc_n, out_n, err_n, timed_out = _run_git_raw(
            git_exe, repo_root, ["diff", "--numstat", *target_args], readonly=True, timeout_seconds=eff_timeout
        )
        if rc_n != 0:
            return {
                "ok": False,
                "action": "diff_stat",
                "repo_root": str(repo_root),
                "timed_out": timed_out,
                "error": g.redact_sensitive_output((err_n or out_n).strip()),
            }
        _rc_s, out_s, _err_s, _to_s = _run_git_raw(
            git_exe, repo_root, ["diff", "--stat", *target_args], readonly=True, timeout_seconds=eff_timeout
        )
        files_list: List[Dict[str, Any]] = []
        tot_ins = 0
        tot_del = 0
        for ln in out_n.splitlines():
            parts = ln.split("\t", 2)
            if len(parts) != 3:
                continue
            ins_s, del_s, fp_s = parts
            is_bin = (ins_s == "-" or del_s == "-")
            ins_v = 0 if is_bin else int(ins_s)
            del_v = 0 if is_bin else int(del_s)
            tot_ins += ins_v
            tot_del += del_v
            files_list.append({"path": fp_s, "insertions": ins_v, "deletions": del_v, "binary": is_bin})
        return {
            "ok": True,
            "action": "diff_stat",
            "repo_root": str(repo_root),
            "cwd": str(repo_root),
            "staged": bool(staged),
            "files_changed": len(files_list),
            "insertions": tot_ins,
            "deletions": tot_del,
            "files": files_list,
            "summary": g.redact_sensitive_output(out_s.strip()),
        }

    if act == "log":
        eff_limit = max(1, min(int(limit or 20), MAX_GIT_LOG_LIMIT))
        clean_ref, err_ref = _validate_git_token(ref, "ref", allow_empty=True)
        if err_ref:
            return {"ok": False, "action": "log", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_ref}
        cmd_log = [
            "log",
            f"-n{eff_limit}",
            "--format=%H%x1f%h%x1f%an%x1f%ae%x1f%aI%x1f%s%x1f%D%x1e",
        ]
        if author:
            if any(ch in author for ch in ("\x00", "\r", "\n")):
                return {"ok": False, "action": "log", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": "Invalid `author` filter."}
            cmd_log.append(f"--author={author}")
        if grep:
            if any(ch in grep for ch in ("\x00", "\r", "\n")):
                return {"ok": False, "action": "log", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": "Invalid `grep` filter."}
            cmd_log.append(f"--grep={grep}")
        if since:
            if any(ch in since for ch in ("\x00", "\r", "\n")):
                return {"ok": False, "action": "log", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": "Invalid `since` filter."}
            cmd_log.append(f"--since={since}")
        if clean_ref:
            cmd_log.append(clean_ref)
        if clean_paths:
            cmd_log.append("--")
            cmd_log.extend(clean_paths)
        rc, out_s, err_s, timed_out = _run_git_raw(
            git_exe, repo_root, cmd_log, readonly=True, timeout_seconds=eff_timeout
        )
        if rc != 0:
            return {
                "ok": False,
                "action": "log",
                "repo_root": str(repo_root),
                "timed_out": timed_out,
                "error": g.redact_sensitive_output((err_s or out_s).strip()),
            }
        commits: List[Dict[str, Any]] = []
        for raw_rec in out_s.split("\x1e"):
            rec_s = raw_rec.strip("\r\n")
            if not rec_s:
                continue
            cols = rec_s.split("\x1f")
            if len(cols) >= 6:
                commits.append(
                    {
                        "sha": cols[0],
                        "short_sha": cols[1],
                        "author": cols[2],
                        "email": cols[3],
                        "date": cols[4],
                        "subject": g.redact_sensitive_output(cols[5]),
                        "refs": cols[6] if len(cols) > 6 else "",
                    }
                )
        return {
            "ok": True,
            "action": "log",
            "repo_root": str(repo_root),
            "cwd": str(repo_root),
            "count": len(commits),
            "commits": commits,
        }

    if act == "add":
        if not clean_paths and not all:
            return {
                "ok": False,
                "action": "add",
                "repo_root": str(repo_root),
                "error_code": "INVALID_PARAMETER",
                "error": "Provide explicit `paths` or set `all=True` when action='add'.",
            }
        if clean_paths:
            add_args = ["add", "--", *clean_paths]
        else:
            rc_p, out_p, _err_p, _to_p = _run_git_raw(
                git_exe, repo_root, ["status", "--porcelain=v2", "-uall"], readonly=True, timeout_seconds=eff_timeout
            )
            if rc_p == 0 and out_p:
                parsed_p = _parse_porcelain_v2_status(out_p)
                cand_all: List[str] = []
                for k_lst in ("modified", "deleted", "untracked", "conflicts", "staged"):
                    for p_it in parsed_p.get(k_lst) or []:
                        if p_it not in cand_all:
                            cand_all.append(p_it)
                for ren in parsed_p.get("renamed") or []:
                    for rk in ("path", "orig_path"):
                        rv = ren.get(rk) or ""
                        if rv and rv not in cand_all:
                            cand_all.append(rv)
                if cand_all:
                    all_blk = _validate_repo_relative_paths(
                        cand_all, repo_root, g, write_mode=True, action="add"
                    )
                    if all_blk is not None:
                        return all_blk
            add_args = ["add", "-A"]
        rc, out_s, err_s, timed_out = _run_git_raw(
            git_exe, repo_root, add_args, readonly=False, timeout_seconds=eff_timeout
        )
        if rc != 0:
            return {
                "ok": False,
                "action": "add",
                "repo_root": str(repo_root),
                "timed_out": timed_out,
                "error": g.redact_sensitive_output((err_s or out_s).strip()),
            }
        _rc_st, out_st, _err_st, _to_st = _run_git_raw(
            git_exe, repo_root, ["diff", "--cached", "--name-only"], readonly=True, timeout_seconds=10.0
        )
        staged_list = [ln.strip() for ln in out_st.splitlines() if ln.strip()]
        return {
            "ok": True,
            "action": "add",
            "repo_root": str(repo_root),
            "cwd": str(repo_root),
            "staged": staged_list,
            "staged_count": len(staged_list),
        }

    if act == "commit":
        cur_branch = _get_current_branch(git_exe, repo_root)
        if amend and _is_protected_branch(cur_branch):
            return {
                "ok": False,
                "action": "commit",
                "repo_root": str(repo_root),
                "blocked_by_guardrail": True,
                "error_code": "ERR_GIT_PROTECTED_BRANCH",
                "error": f"Amending commits on protected branch `{cur_branch}` is blocked.",
            }
        msg_str = "" if message is None else str(message)
        if not msg_str.strip() and not amend:
            return {
                "ok": False,
                "action": "commit",
                "repo_root": str(repo_root),
                "error_code": "INVALID_PARAMETER",
                "error": "`message` is required when action='commit'.",
            }
        commit_args = ["commit"]
        if amend:
            commit_args.append("--amend")
        if allow_empty:
            commit_args.append("--allow-empty")
        in_bytes: Optional[bytes] = None
        if msg_str.strip():
            commit_args.extend(["-F", "-"])
            in_bytes = msg_str.encode("utf-8")
        else:
            commit_args.append("--no-edit")
        rc, out_s, err_s, timed_out = _run_git_raw(
            git_exe,
            repo_root,
            commit_args,
            readonly=False,
            timeout_seconds=eff_timeout,
            input_bytes=in_bytes,
        )
        if rc != 0:
            return {
                "ok": False,
                "action": "commit",
                "repo_root": str(repo_root),
                "timed_out": timed_out,
                "stdout": g.redact_sensitive_output(out_s.strip()),
                "error": g.redact_sensitive_output((err_s or out_s).strip()),
            }
        _rc_h, out_h, _e_h, _t_h = _run_git_raw(
            git_exe, repo_root, ["rev-parse", "HEAD"], readonly=True, timeout_seconds=10.0
        )
        _rc_sub, out_sub, _e_sub, _t_sub = _run_git_raw(
            git_exe, repo_root, ["log", "-1", "--format=%s"], readonly=True, timeout_seconds=10.0
        )
        sha_full = out_h.strip()
        return {
            "ok": True,
            "action": "commit",
            "repo_root": str(repo_root),
            "cwd": str(repo_root),
            "branch": cur_branch,
            "sha": sha_full,
            "short_sha": sha_full[:7],
            "subject": g.redact_sensitive_output(out_sub.strip()),
            "amend": bool(amend),
            "stdout": g.redact_sensitive_output(out_s.strip()),
        }

    if act == "push":
        eff_remote, err_rem = _validate_remote_name(remote or "origin")
        if err_rem:
            return {"ok": False, "action": "push", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_rem}
        cur_branch = _get_current_branch(git_exe, repo_root)
        eff_branch_raw = branch if str(branch or "").strip() else cur_branch
        if not eff_branch_raw:
            return {
                "ok": False,
                "action": "push",
                "repo_root": str(repo_root),
                "error_code": "INVALID_PARAMETER",
                "error": "HEAD is detached; pass an explicit `branch` to push.",
            }
        eff_branch, br_err_d = _validate_push_branch(eff_branch_raw)
        if br_err_d is not None:
            return {"ok": False, "action": "push", "repo_root": str(repo_root), **br_err_d}
        if force:
            return {
                "ok": False,
                "action": "push",
                "repo_root": str(repo_root),
                "blocked_by_guardrail": True,
                "error_code": "ERR_GIT_FORCE_PUSH_BLOCKED",
                "error": "Bare `--force` push is prohibited; use `force_with_lease=True` on non-protected branches.",
            }
        if _is_protected_branch(eff_branch):
            if force_with_lease:
                return {
                    "ok": False,
                    "action": "push",
                    "repo_root": str(repo_root),
                    "blocked_by_guardrail": True,
                    "error_code": "ERR_GIT_PROTECTED_BRANCH",
                    "error": f"Force-with-lease push to protected branch `{eff_branch}` is prohibited.",
                }
            if not confirm_protected:
                return {
                    "ok": False,
                    "action": "push",
                    "repo_root": str(repo_root),
                    "blocked_by_guardrail": True,
                    "error_code": "ERR_GIT_PROTECTED_BRANCH",
                    "error": (
                        f"Direct push to protected branch `{eff_branch}` is blocked by default; "
                        "push a feature branch / open a PR, or pass `confirm_protected=True` only when explicitly authorized."
                    ),
                }
        push_args = ["push"]
        if set_upstream:
            push_args.append("-u")
        if force_with_lease:
            push_args.append("--force-with-lease")
        push_args.extend([eff_remote, eff_branch])
        rc, out_s, err_s, timed_out = _run_git_raw(
            git_exe, repo_root, push_args, readonly=False, timeout_seconds=eff_timeout
        )
        if rc != 0:
            return {
                "ok": False,
                "action": "push",
                "repo_root": str(repo_root),
                "remote": eff_remote,
                "branch": eff_branch,
                "timed_out": timed_out,
                "stdout": g.redact_sensitive_output(out_s.strip()),
                "error": g.redact_sensitive_output((err_s or out_s).strip()),
            }
        return {
            "ok": True,
            "action": "push",
            "repo_root": str(repo_root),
            "cwd": str(repo_root),
            "remote": eff_remote,
            "branch": eff_branch,
            "set_upstream": bool(set_upstream),
            "force_with_lease": bool(force_with_lease),
            "stdout": g.redact_sensitive_output(out_s.strip()),
            "stderr": g.redact_sensitive_output(err_s.strip()),
        }

    if act == "pull":
        eff_remote, err_rem = _validate_remote_name(remote, allow_empty=True)
        if err_rem:
            return {"ok": False, "action": "pull", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_rem}
        eff_branch, err_br = _validate_git_token(branch, "branch", allow_empty=True)
        if err_br:
            return {"ok": False, "action": "pull", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_br}
        pull_args = ["pull"]
        if rebase:
            pull_args.append("--rebase")
        elif ff_only:
            pull_args.append("--ff-only")
        if eff_branch:
            pull_args.extend([eff_remote or "origin", eff_branch])
        elif eff_remote:
            pull_args.append(eff_remote)
        rc, out_s, err_s, timed_out = _run_git_raw(
            git_exe, repo_root, pull_args, readonly=False, timeout_seconds=eff_timeout
        )
        if rc != 0:
            return {
                "ok": False,
                "action": "pull",
                "repo_root": str(repo_root),
                "timed_out": timed_out,
                "stdout": g.redact_sensitive_output(out_s.strip()),
                "error": g.redact_sensitive_output((err_s or out_s).strip()),
            }
        return {
            "ok": True,
            "action": "pull",
            "repo_root": str(repo_root),
            "cwd": str(repo_root),
            "stdout": g.redact_sensitive_output(out_s.strip()),
            "stderr": g.redact_sensitive_output(err_s.strip()),
        }

    if act == "stash":
        sa = (stash_action or "push").strip().lower()
        if sa not in ("push", "list", "pop", "apply", "show", "drop", "clear"):
            return {
                "ok": False,
                "action": "stash",
                "repo_root": str(repo_root),
                "error_code": "INVALID_PARAMETER",
                "error": f"Invalid `stash_action` `{stash_action}`; expected push|list|pop|apply|show|drop|clear.",
            }
        if sa in ("drop", "clear") and bool(getattr(g, "block_destructive_commands", True)):
            return {
                "ok": False,
                "action": "stash",
                "stash_action": sa,
                "repo_root": str(repo_root),
                "blocked_by_guardrail": True,
                "error_code": "ERR_GIT_DESTRUCTIVE_BLOCKED",
                "error": f"Destructive `git stash {sa}` is blocked by destructive-command guardrails.",
            }
        clean_sref, err_sr = _validate_git_token(stash_ref, "stash_ref", allow_empty=True)
        if err_sr:
            return {"ok": False, "action": "stash", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_sr}
        if clean_sref and not _STASH_REF_RE.fullmatch(clean_sref):
            return {
                "ok": False,
                "action": "stash",
                "repo_root": str(repo_root),
                "error_code": "INVALID_PARAMETER",
                "error": f"Invalid `stash_ref` `{clean_sref}`; expected format `stash@{{N}}`.",
            }
        if sa == "push":
            st_args = ["stash", "push"]
            if include_untracked:
                st_args.append("-u")
            if message and str(message).strip():
                st_args.extend(["-m", str(message).strip()])
            if clean_paths:
                st_args.append("--")
                st_args.extend(clean_paths)
        elif sa == "list":
            st_args = ["stash", "list"]
        elif sa == "clear":
            st_args = ["stash", "clear"]
        else:
            st_args = ["stash", sa]
            if clean_sref:
                st_args.append(clean_sref)
        rc, out_s, err_s, timed_out = _run_git_raw(
            git_exe, repo_root, st_args, readonly=(sa in ("list", "show")), timeout_seconds=eff_timeout
        )
        if rc != 0:
            return {
                "ok": False,
                "action": "stash",
                "stash_action": sa,
                "repo_root": str(repo_root),
                "timed_out": timed_out,
                "error": g.redact_sensitive_output((err_s or out_s).strip()),
            }
        res_st: Dict[str, Any] = {
            "ok": True,
            "action": "stash",
            "stash_action": sa,
            "repo_root": str(repo_root),
            "cwd": str(repo_root),
            "stdout": g.redact_sensitive_output(out_s.strip()),
            "stderr": g.redact_sensitive_output(err_s.strip()),
        }
        if sa == "list":
            entries = [g.redact_sensitive_output(ln) for ln in out_s.splitlines() if ln.strip()]
            res_st["entries"] = entries
            res_st["count"] = len(entries)
        return res_st

    if act == "checkout":
        if force:
            return {
                "ok": False,
                "action": "checkout",
                "repo_root": str(repo_root),
                "blocked_by_guardrail": True,
                "error_code": "ERR_GIT_DESTRUCTIVE_BLOCKED",
                "error": "Force checkout (`-f`) is prohibited to avoid losing uncommitted changes.",
            }
        if clean_paths:
            return {
                "ok": False,
                "action": "checkout",
                "repo_root": str(repo_root),
                "blocked_by_guardrail": True,
                "error_code": "ERR_GIT_DESTRUCTIVE_BLOCKED",
                "error": "Discarding working-tree files via `checkout -- <paths>` is prohibited; use `stash` or `manage_files`.",
            }
        eff_target_raw = branch if str(branch or "").strip() else ref
        eff_target, err_tgt = _validate_git_token(eff_target_raw, "branch")
        if err_tgt:
            return {"ok": False, "action": "checkout", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_tgt}
        prev_branch = _get_current_branch(git_exe, repo_root)
        co_args = ["checkout"]
        if create:
            co_args.extend(["-b", eff_target])
            sp_clean, err_sp = _validate_git_token(start_point, "start_point", allow_empty=True)
            if err_sp:
                return {"ok": False, "action": "checkout", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_sp}
            if sp_clean:
                co_args.append(sp_clean)
        else:
            co_args.append(eff_target)
        rc, out_s, err_s, timed_out = _run_git_raw(
            git_exe, repo_root, co_args, readonly=False, timeout_seconds=eff_timeout
        )
        if rc != 0:
            return {
                "ok": False,
                "action": "checkout",
                "repo_root": str(repo_root),
                "timed_out": timed_out,
                "error": g.redact_sensitive_output((err_s or out_s).strip()),
            }
        return {
            "ok": True,
            "action": "checkout",
            "repo_root": str(repo_root),
            "cwd": str(repo_root),
            "previous_branch": prev_branch,
            "branch": _get_current_branch(git_exe, repo_root) or eff_target,
            "created": bool(create),
            "stdout": g.redact_sensitive_output((out_s or err_s).strip()),
        }

    # act == "branch"
    ba = (branch_action or "list").strip().lower()
    if ba not in ("list", "create", "rename", "delete"):
        return {
            "ok": False,
            "action": "branch",
            "repo_root": str(repo_root),
            "error_code": "INVALID_PARAMETER",
            "error": f"Invalid `branch_action` `{branch_action}`; expected list|create|rename|delete.",
        }
    if ba == "list":
        rc, out_s, err_s, timed_out = _run_git_raw(
            git_exe,
            repo_root,
            ["branch", "--format=%(HEAD)%09%(refname:short)%09%(objectname:short)%09%(upstream:short)"],
            readonly=True,
            timeout_seconds=eff_timeout,
        )
        if rc != 0:
            return {
                "ok": False,
                "action": "branch",
                "branch_action": "list",
                "repo_root": str(repo_root),
                "timed_out": timed_out,
                "error": g.redact_sensitive_output((err_s or out_s).strip()),
            }
        branches: List[Dict[str, Any]] = []
        current_br = ""
        for ln in out_s.splitlines():
            cols = ln.split("\t")
            if len(cols) < 2:
                continue
            is_cur = cols[0].strip() == "*"
            name_b = cols[1].strip()
            if is_cur:
                current_br = name_b
            branches.append(
                {
                    "name": name_b,
                    "current": is_cur,
                    "short_sha": cols[2].strip() if len(cols) > 2 else "",
                    "upstream": cols[3].strip() if len(cols) > 3 else "",
                }
            )
        return {
            "ok": True,
            "action": "branch",
            "branch_action": "list",
            "repo_root": str(repo_root),
            "cwd": str(repo_root),
            "current_branch": current_br,
            "count": len(branches),
            "branches": branches,
        }

    if ba == "create":
        br_name, err_br = _validate_git_token(branch, "branch")
        if err_br:
            return {"ok": False, "action": "branch", "branch_action": "create", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_br}
        sp_clean, err_sp = _validate_git_token(start_point, "start_point", allow_empty=True)
        if err_sp:
            return {"ok": False, "action": "branch", "branch_action": "create", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_sp}
        b_args = ["branch", br_name] + ([sp_clean] if sp_clean else [])
        rc, out_s, err_s, timed_out = _run_git_raw(git_exe, repo_root, b_args, readonly=False, timeout_seconds=eff_timeout)
        if rc != 0:
            return {"ok": False, "action": "branch", "branch_action": "create", "repo_root": str(repo_root), "timed_out": timed_out, "error": g.redact_sensitive_output((err_s or out_s).strip())}
        return {"ok": True, "action": "branch", "branch_action": "create", "repo_root": str(repo_root), "cwd": str(repo_root), "branch": br_name}

    if ba == "rename":
        new_br, err_nn = _validate_git_token(new_name, "new_name")
        if err_nn:
            return {"ok": False, "action": "branch", "branch_action": "rename", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_nn}
        old_br, err_ob = _validate_git_token(branch, "branch", allow_empty=True)
        if err_ob:
            return {"ok": False, "action": "branch", "branch_action": "rename", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_ob}
        target_old = old_br or _get_current_branch(git_exe, repo_root)
        if _is_protected_branch(target_old):
            return {
                "ok": False,
                "action": "branch",
                "branch_action": "rename",
                "repo_root": str(repo_root),
                "blocked_by_guardrail": True,
                "error_code": "ERR_GIT_PROTECTED_BRANCH",
                "error": f"Renaming protected branch `{target_old}` is blocked.",
            }
        b_args = ["branch", "-m", *([old_br] if old_br else []), new_br]
        rc, out_s, err_s, timed_out = _run_git_raw(git_exe, repo_root, b_args, readonly=False, timeout_seconds=eff_timeout)
        if rc != 0:
            return {"ok": False, "action": "branch", "branch_action": "rename", "repo_root": str(repo_root), "timed_out": timed_out, "error": g.redact_sensitive_output((err_s or out_s).strip())}
        return {"ok": True, "action": "branch", "branch_action": "rename", "repo_root": str(repo_root), "cwd": str(repo_root), "old_name": target_old, "new_name": new_br}

    # ba == "delete"
    br_del, err_bd = _validate_git_token(branch, "branch")
    if err_bd:
        return {"ok": False, "action": "branch", "branch_action": "delete", "repo_root": str(repo_root), "error_code": "INVALID_PARAMETER", "error": err_bd}
    if force:
        return {
            "ok": False,
            "action": "branch",
            "branch_action": "delete",
            "repo_root": str(repo_root),
            "blocked_by_guardrail": True,
            "error_code": "ERR_GIT_DESTRUCTIVE_BLOCKED",
            "error": "Force branch deletion (`-D`) is prohibited; only safe merged deletion (`-d`) is allowed.",
        }
    if _is_protected_branch(br_del):
        return {
            "ok": False,
            "action": "branch",
            "branch_action": "delete",
            "repo_root": str(repo_root),
            "blocked_by_guardrail": True,
            "error_code": "ERR_GIT_PROTECTED_BRANCH",
            "error": f"Deleting protected branch `{br_del}` is blocked.",
        }
    rc, out_s, err_s, timed_out = _run_git_raw(git_exe, repo_root, ["branch", "-d", br_del], readonly=False, timeout_seconds=eff_timeout)
    if rc != 0:
        return {"ok": False, "action": "branch", "branch_action": "delete", "repo_root": str(repo_root), "timed_out": timed_out, "error": g.redact_sensitive_output((err_s or out_s).strip())}
    return {"ok": True, "action": "branch", "branch_action": "delete", "repo_root": str(repo_root), "cwd": str(repo_root), "deleted_branch": br_del, "stdout": g.redact_sensitive_output(out_s.strip())}
