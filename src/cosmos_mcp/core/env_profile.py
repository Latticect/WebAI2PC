"""Pure-stdlib host shell/system environment snapshot & AI custom env manager (`cosmos_mcp.core.env_profile`).

Provides:
1. Cross-platform host environment snapshot probing with thread-safe caching:
   - POSIX (macOS / Linux): captures user login shell env (`$SHELL` / `pwd` / `zsh` / `bash` / `sh`)
     using unique begin/end markers to ignore rc banners/MOTD, with process-group kill on timeout.
   - Windows: reads `HKLM` + `HKCU` environment keys from the registry via `winreg`, expands
     `REG_EXPAND_SZ` / `%VAR%` references, and only spawns PowerShell (without `-NoProfile`)
     when a non-empty user `$PROFILE` file exists.
2. Dedicated AI-writable custom environment store (`<state_root>/custom_env.json`):
   - Atomic UTF-8 JSON persistence (`0o600` on POSIX) with mtime/size-keyed in-memory cache.
   - Strict key/value validation blocking dangerous loader/guard prefixes (`COSMOS_*`, `LOCALPC_*`,
     `LD_PRELOAD`, `DYLD_INSERT_LIBRARIES`, `PYTHONSTARTUP`, `PYTHONHOME`, `BASH_ENV`, etc.).
3. Non-blocking status summary (`get_env_status_summary`), explicit refresh (`refresh_environment`),
   and deterministic merging (`merge_host_and_custom_env`) for subprocess builders.

Strictly depends only on the Python >=3.9 standard library (and optional `cosmos_mcp.core.guard`
path-stripping helper via lazy import).
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union

CUSTOM_ENV_FILENAME = "custom_env.json"
DEFAULT_HOST_ENV_PROBE_TIMEOUT_SEC = 5.0
DEFAULT_HOST_ENV_REFRESH_INTERVAL_SEC = 300.0
MIN_HOST_ENV_REFRESH_INTERVAL_SEC = 10.0
MAX_HOST_ENV_REFRESH_INTERVAL_SEC = 86400.0
MAX_CUSTOM_ENV_VARS = 256
MAX_CUSTOM_ENV_VALUE_CHARS = 32768

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_WIN_EXPAND_VAR_RE = re.compile(r"%([^%]+)%")

_BLOCKED_CUSTOM_ENV_PREFIXES: Tuple[str, ...] = ("COSMOS_", "LOCALPC_")
_BLOCKED_CUSTOM_ENV_KEYS = frozenset(
    {
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "LD_AUDIT",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "DYLD_FRAMEWORK_PATH",
        "PYTHONSTARTUP",
        "PYTHONHOME",
        "BASH_ENV",
        "ENV",
        "ZDOTDIR",
        "IFS",
        "SHELLOPTS",
        "BASHOPTS",
        "GIT_EXTERNAL_DIFF",
        "GIT_SSH_COMMAND",
        "GIT_SSH",
        "GIT_EXEC_PATH",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_TEMPLATE_DIR",
        "GIT_ASKPASS",
        "SSH_ASKPASS",
        "GIT_PAGER",
        "GIT_EDITOR",
        "GIT_SEQUENCE_EDITOR",
    }
)

_HOST_PROBE_SKIP_KEYS = frozenset(
    {
        "_",
        "SHLVL",
        "PWD",
        "OLDPWD",
        "PS1",
        "PS2",
        "PS3",
        "PS4",
        "PROMPT",
        "RPROMPT",
        "PROMPT_COMMAND",
        "RANDOM",
        "SECONDS",
        "LINENO",
        "BASH_EXECUTION_STRING",
        "FUNCNAME",
        "__PYVENV_LAUNCHER__",
        "TERM_SESSION_ID",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "CONDA_DEFAULT_ENV",
        "PYTHONHOME",
        "PYTHONIOENCODING",
        "PYTHONUTF8",
        "TMP",
        "TEMP",
        "TMPDIR",
    }
)
_HOST_PROBE_SKIP_PREFIXES: Tuple[str, ...] = ("COSMOS_", "LOCALPC_", "PYTEST_")
_CRITICAL_NONEMPTY_KEYS = frozenset({"HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "COMSPEC"})

_HOST_ENV_LOCK = threading.Lock()
_HOST_ENV_PROBE_LOCK = threading.Lock()
_HOST_ENV_CACHE: Optional[Dict[str, str]] = None
_HOST_ENV_META: Dict[str, Any] = {
    "loaded": False,
    "platform": sys.platform,
    "source": "",
    "shell": "",
    "count": 0,
    "loaded_at": "",
    "duration_ms": 0,
    "error": "",
}

_CUSTOM_ENV_LOCK = threading.RLock()
# resolved_path -> (mtime_ns, size, parsed_vars, updated_at, load_error)
_CUSTOM_ENV_CACHE: Dict[str, Tuple[int, int, Dict[str, str], str, str]] = {}

_AUTO_REFRESHER_LOCK = threading.Lock()
_ACTIVE_AUTO_REFRESHER: Optional["HostEnvAutoRefresher"] = None


def _is_win() -> bool:
    return sys.platform == "win32"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _is_truthy(val: Optional[str]) -> bool:
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def _probe_timeout_sec() -> float:
    raw = str(os.environ.get("COSMOS_HOST_ENV_PROBE_TIMEOUT") or "").strip()
    if raw:
        try:
            v = float(raw)
            return max(1.0, min(15.0, v))
        except ValueError:
            pass
    return DEFAULT_HOST_ENV_PROBE_TIMEOUT_SEC


def resolve_host_env_refresh_interval_sec(interval_sec: Optional[float] = None) -> float:
    """Resolve periodic host-env refresh interval in seconds (`0.0` disables periodic refresh)."""
    if interval_sec is not None:
        val = float(interval_sec)
        return 0.0 if val <= 0 else val
    raw = str(os.environ.get("COSMOS_HOST_ENV_REFRESH_INTERVAL") or "").strip()
    if not raw:
        return DEFAULT_HOST_ENV_REFRESH_INTERVAL_SEC
    if raw.lower() in ("0", "off", "false", "no", "disabled", "none"):
        return 0.0
    try:
        parsed = float(raw)
    except ValueError:
        return DEFAULT_HOST_ENV_REFRESH_INTERVAL_SEC
    if parsed <= 0:
        return 0.0
    return max(MIN_HOST_ENV_REFRESH_INTERVAL_SEC, min(MAX_HOST_ENV_REFRESH_INTERVAL_SEC, parsed))


def _ci_find_key(env: Mapping[str, str], key: str) -> Optional[str]:
    if key in env:
        return key
    if _is_win():
        kl = key.lower()
        for existing in env:
            if existing.lower() == kl:
                return existing
    return None


def get_env_ci(
    env: Mapping[str, str],
    key: str,
    default: str = "",
    *,
    case_insensitive: Optional[bool] = None,
) -> str:
    """Get an environment variable value (case-insensitive on Windows or when requested)."""
    ci = _is_win() if case_insensitive is None else bool(case_insensitive)
    if key in env:
        return env[key]
    if ci:
        kl = key.lower()
        for existing in env:
            if existing.lower() == kl:
                return env[existing]
    return default


def set_env_ci(
    env: Dict[str, str],
    key: str,
    value: str,
    *,
    case_insensitive: Optional[bool] = None,
) -> None:
    """Set an environment variable, removing case-variant duplicates on Windows or when requested."""
    ci = _is_win() if case_insensitive is None else bool(case_insensitive)
    if ci:
        kl = key.lower()
        for existing in [k for k in env if k.lower() == kl and k != key]:
            env.pop(existing, None)
    env[key] = value


def _ci_get(env: Mapping[str, str], key: str, default: str = "") -> str:
    return get_env_ci(env, key, default)


def _ci_set(env: Dict[str, str], key: str, value: str) -> None:
    set_env_ci(env, key, value)


def _ci_pop(env: Dict[str, str], key: str) -> Optional[str]:
    if _is_win():
        kl = key.lower()
        val: Optional[str] = None
        for existing in [k for k in list(env.keys()) if k.lower() == kl]:
            val = env.pop(existing, val)
        return val
    return env.pop(key, None)


def _should_skip_host_key(key: str) -> bool:
    if not key:
        return True
    ku = key.upper()
    if ku in _HOST_PROBE_SKIP_KEYS:
        return True
    if any(ku.startswith(pref) for pref in _HOST_PROBE_SKIP_PREFIXES):
        return True
    return False


def validate_custom_env_key(key: str) -> Optional[str]:
    """Validate an AI-writable custom environment variable name; return error string or None."""
    if not isinstance(key, str):
        return "Environment variable name must be a string."
    if not key or not _ENV_KEY_RE.fullmatch(key):
        return f"Invalid environment variable name `{key}` (expected ^[A-Za-z_][A-Za-z0-9_]{{0,127}}$)."
    ku = key.upper()
    if any(ku.startswith(pref) for pref in _BLOCKED_CUSTOM_ENV_PREFIXES):
        return f"Environment variable `{key}` is blocked (reserved prefix)."
    if ku in _BLOCKED_CUSTOM_ENV_KEYS:
        return f"Environment variable `{key}` is blocked for security reasons."
    return None


def validate_custom_env_value(value: Any) -> Optional[str]:
    """Validate a custom environment variable value; return error string or None."""
    if not isinstance(value, str):
        return "Environment variable value must be a string."
    if "\x00" in value:
        return "Environment variable value cannot contain NUL bytes."
    if len(value) > MAX_CUSTOM_ENV_VALUE_CHARS:
        return f"Environment variable value exceeds maximum length ({MAX_CUSTOM_ENV_VALUE_CHARS} chars)."
    return None


def parse_delimited_env_json(
    raw_output: str,
    begin_marker: str,
    end_marker: str,
) -> Optional[Dict[str, str]]:
    """Extract a JSON object emitted between the last `begin_marker` and following `end_marker`."""
    if not raw_output or not begin_marker or not end_marker:
        return None
    start_idx = raw_output.rfind(begin_marker)
    if start_idx < 0:
        return None
    payload_start = start_idx + len(begin_marker)
    end_idx = raw_output.find(end_marker, payload_start)
    if end_idx < 0:
        return None
    raw_json = raw_output[payload_start:end_idx].strip()
    if not raw_json:
        return None
    try:
        parsed = json.loads(raw_json)
    except Exception:
        return None
    if not isinstance(parsed, dict):
        return None
    out: Dict[str, str] = {}
    for k, v in parsed.items():
        ks = str(k)
        if not ks:
            continue
        out[ks] = str(v)
    return out


def _filter_host_probe_env(raw: Mapping[str, str]) -> Dict[str, str]:
    filtered: Dict[str, str] = {}
    for k, v in raw.items():
        ks = str(k)
        if _should_skip_host_key(ks):
            continue
        filtered[ks] = str(v)
    return filtered


def _strip_internal_venv_from_env(
    env: Dict[str, str],
    *,
    state_root: Optional[Path] = None,
    product_root: Optional[Path] = None,
) -> Dict[str, str]:
    clean = dict(env)
    _ci_pop(clean, "VIRTUAL_ENV")
    _ci_pop(clean, "PYTHONHOME")
    raw_path = _ci_get(clean, "PATH", "")
    if raw_path:
        try:
            from cosmos_mcp.core.guard import get_stripped_host_path

            stripped = get_stripped_host_path(
                raw_path,
                state_root=state_root,
                product_root=product_root,
            )
            _ci_set(clean, "PATH", stripped)
        except Exception:
            pass
    return clean


def _resolve_posix_shell() -> str:
    env_sh = str(os.environ.get("SHELL") or "").strip()
    if env_sh and os.path.isfile(env_sh) and os.access(env_sh, os.X_OK):
        return env_sh
    with contextlib.suppress(Exception):
        import pwd

        pw_sh = str(pwd.getpwuid(os.getuid()).pw_shell or "").strip()
        if pw_sh and os.path.isfile(pw_sh) and os.access(pw_sh, os.X_OK):
            return pw_sh
    for cand in ("zsh", "bash", "sh"):
        found = shutil.which(cand)
        if found:
            return found
    return "/bin/sh"


def _run_posix_shell_probe_attempt(
    argv: Sequence[str],
    probe_env: Dict[str, str],
    begin_marker: str,
    end_marker: str,
    timeout_sec: float,
) -> Tuple[Optional[Dict[str, str]], str]:
    proc: Optional[subprocess.Popen[bytes]] = None
    try:
        proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=probe_env,
            start_new_session=True,
        )
        stdout_b, _stderr_b = proc.communicate(timeout=timeout_sec)
        stdout_s = (stdout_b or b"").decode("utf-8", errors="replace")
        parsed = parse_delimited_env_json(stdout_s, begin_marker, end_marker)
        if parsed is not None:
            return parsed, ""
        return None, f"marker_missing(rc={proc.returncode})"
    except subprocess.TimeoutExpired:
        if proc is not None:
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                proc.communicate(timeout=1.0)
        return None, f"timeout({timeout_sec:.1f}s)"
    except Exception as exc:
        if proc is not None:
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                proc.wait(timeout=0.5)
        return None, f"{type(exc).__name__}: {exc}"


def _bash_profile_sources_bashrc(home_dir: Path) -> bool:
    """Return True if the active bash login profile already sources `~/.bashrc`."""
    for name in (".bash_profile", ".bash_login", ".profile"):
        cand = home_dir / name
        try:
            if not cand.is_file():
                continue
            text = cand.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for line in text.splitlines():
            stripped = line.lstrip()
            if not stripped or stripped.startswith("#"):
                continue
            if "bashrc" in stripped:
                return True
        return False
    return False


def _probe_posix_login_env(
    *,
    state_root: Optional[Path] = None,
    product_root: Optional[Path] = None,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    t0 = time.monotonic()
    timeout_sec = _probe_timeout_sec()
    shell_exe = _resolve_posix_shell()
    sh_name = Path(shell_exe).name.lower()
    probe_env = _strip_internal_venv_from_env(
        os.environ.copy(),
        state_root=state_root,
        product_root=product_root,
    )
    nonce = secrets.token_hex(8)
    begin_m = f"__COSMOS_ENV_BEGIN_{nonce}__"
    end_m = f"__COSMOS_ENV_END_{nonce}__"
    py_dump = (
        f"import json, os, sys; "
        f"sys.stdout.write({begin_m!r} + json.dumps(dict(os.environ)) + {end_m!r}); "
        f"sys.stdout.flush()"
    )
    dump_cmd = f"{shlex.quote(sys.executable)} -B -S -c {shlex.quote(py_dump)}"

    attempts: List[Tuple[str, List[str]]] = []
    if sh_name == "bash":
        bash_script = (
            'if [ -r "$HOME/.bashrc" ]; then . "$HOME/.bashrc" >/dev/null 2>&1 || true; fi; '
            + dump_cmd
        )
        home_raw = str(probe_env.get("HOME") or "").strip()
        home_dir = Path(home_raw) if home_raw else Path.home()
        first_cmd = dump_cmd if _bash_profile_sources_bashrc(home_dir) else bash_script
        attempts.append(("posix_bash_login_interactive", [shell_exe, "-l", "-i", "-c", first_cmd]))
        attempts.append(("posix_bash_login", [shell_exe, "-l", "-c", bash_script]))
    elif sh_name == "zsh":
        attempts.append(("posix_zsh_login_interactive", [shell_exe, "-l", "-i", "-c", dump_cmd]))
        attempts.append(("posix_zsh_login", [shell_exe, "-l", "-c", dump_cmd]))
    else:
        attempts.append(("posix_shell_login", [shell_exe, "-l", "-c", dump_cmd]))
        attempts.append(("posix_shell", [shell_exe, "-c", dump_cmd]))

    errors: List[str] = []
    for source_label, argv in attempts:
        parsed, err = _run_posix_shell_probe_attempt(argv, probe_env, begin_m, end_m, timeout_sec)
        if parsed is not None:
            filtered = _filter_host_probe_env(parsed)
            dur_ms = int(round((time.monotonic() - t0) * 1000))
            return filtered, {
                "loaded": True,
                "platform": sys.platform,
                "source": source_label,
                "shell": shell_exe,
                "count": len(filtered),
                "loaded_at": _utc_now_iso(),
                "duration_ms": dur_ms,
                "error": "",
            }
        errors.append(f"{source_label}:{err}")

    dur_ms = int(round((time.monotonic() - t0) * 1000))
    return {}, {
        "loaded": False,
        "platform": sys.platform,
        "source": "posix_probe_failed",
        "shell": shell_exe,
        "count": 0,
        "loaded_at": _utc_now_iso(),
        "duration_ms": dur_ms,
        "error": "; ".join(errors),
    }


def _dedup_path_entries(entries: Sequence[str], *, sep: str, case_insensitive: bool) -> List[str]:
    seen = set()
    out: List[str] = []
    for raw in entries:
        for part in str(raw or "").split(sep):
            tok = part.strip()
            if not tok:
                continue
            key = tok.lower() if case_insensitive else tok
            if key not in seen:
                seen.add(key)
                out.append(tok)
    return out


def _expand_win_percent_vars(value: str, env_lookup_ci: Mapping[str, str]) -> str:
    if "%" not in value:
        return value

    def _repl(match: re.Match[str]) -> str:
        name = match.group(1)
        val = env_lookup_ci.get(name.lower())
        return val if val is not None else match.group(0)

    out = value
    for _ in range(3):
        nxt = _WIN_EXPAND_VAR_RE.sub(_repl, out)
        if nxt == out:
            break
        out = nxt
    return out


def merge_windows_registry_and_profile_env(
    machine_env: Mapping[str, str],
    user_env: Mapping[str, str],
    profile_env: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Merge Windows HKLM, HKCU, and optional PowerShell profile environments deterministically.

    - `Path` / `PATH`: concatenates Machine + User + Profile with case-insensitive deduplication.
    - Other variables: User overrides Machine, and Profile overrides User (case-insensitive keys).
    - Expands remaining `%VAR%` references using the merged environment map.
    """
    merged_ci: Dict[str, Tuple[str, str]] = {}
    path_parts: List[str] = []
    path_key_name = "PATH"

    for layer in (machine_env, user_env, profile_env or {}):
        for raw_k, raw_v in layer.items():
            ks = str(raw_k or "").strip()
            if not ks:
                continue
            vs = str(raw_v)
            kl = ks.lower()
            if kl == "path":
                if vs.strip():
                    path_parts.append(vs)
                continue
            merged_ci[kl] = (ks, vs)

    if path_parts:
        deduped = _dedup_path_entries(path_parts, sep=";", case_insensitive=True)
        merged_ci["path"] = (path_key_name, ";".join(deduped))

    lookup_ci: Dict[str, str] = {k.lower(): str(v) for k, v in os.environ.items()}
    for kl, (_, vs) in merged_ci.items():
        lookup_ci[kl] = vs

    out: Dict[str, str] = {}
    for kl, (orig_k, raw_v) in merged_ci.items():
        expanded = _expand_win_percent_vars(raw_v, lookup_ci)
        if kl == "path":
            deduped = _dedup_path_entries([expanded], sep=";", case_insensitive=True)
            out[orig_k] = ";".join(deduped)
        else:
            out[orig_k] = expanded
    return out


def _read_winreg_env_key(winreg_mod: Any, hive: int, subkey: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        with winreg_mod.OpenKey(hive, subkey, 0, winreg_mod.KEY_READ) as key_h:
            idx = 0
            while True:
                try:
                    name, val, vtype = winreg_mod.EnumValue(key_h, idx)
                except OSError:
                    break
                idx += 1
                if not name or val is None:
                    continue
                out[str(name)] = str(val)
    except OSError:
        pass
    return out


def _find_windows_ps_profile_files() -> List[Path]:
    home = Path.home()
    docs = home / "Documents"
    cands = [
        docs / "PowerShell" / "profile.ps1",
        docs / "PowerShell" / "Microsoft.PowerShell_profile.ps1",
        docs / "WindowsPowerShell" / "profile.ps1",
        docs / "WindowsPowerShell" / "Microsoft.PowerShell_profile.ps1",
    ]
    found: List[Path] = []
    for p in cands:
        with contextlib.suppress(OSError):
            if p.is_file() and p.stat().st_size > 0:
                found.append(p)
    return found


def _probe_windows_user_env(
    *,
    state_root: Optional[Path] = None,
    product_root: Optional[Path] = None,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    t0 = time.monotonic()
    timeout_sec = _probe_timeout_sec()
    machine_env: Dict[str, str] = {}
    user_env: Dict[str, str] = {}
    profile_env: Dict[str, str] = {}
    shell_used = ""
    sources: List[str] = []
    errors: List[str] = []

    try:
        import winreg

        machine_env = _read_winreg_env_key(
            winreg,
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        )
        user_env = _read_winreg_env_key(winreg, winreg.HKEY_CURRENT_USER, "Environment")
        if machine_env or user_env:
            sources.append("winreg")
    except Exception as exc:
        errors.append(f"winreg:{type(exc).__name__}: {exc}")

    profile_files = _find_windows_ps_profile_files()
    if profile_files:
        pwsh_exe = shutil.which("pwsh.exe") or shutil.which("powershell.exe") or ""
        shell_used = pwsh_exe
        if pwsh_exe:
            nonce = secrets.token_hex(8)
            begin_m = f"__COSMOS_ENV_BEGIN_{nonce}__"
            end_m = f"__COSMOS_ENV_END_{nonce}__"
            py_dump = (
                f"import json, os, sys; "
                f"sys.stdout.write({begin_m!r} + json.dumps(dict(os.environ)) + {end_m!r}); "
                f"sys.stdout.flush()"
            )
            ps_py = sys.executable.replace("'", "''")
            ps_code = py_dump.replace("'", "''")
            ps_cmd = f"& '{ps_py}' -B -S -c '{ps_code}'"
            probe_env = _strip_internal_venv_from_env(
                os.environ.copy(),
                state_root=state_root,
                product_root=product_root,
            )
            create_no_window = 0x08000000
            try:
                proc = subprocess.Popen(
                    [pwsh_exe, "-NonInteractive", "-Command", ps_cmd],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=probe_env,
                    creationflags=create_no_window,
                )
                try:
                    stdout_b, _stderr_b = proc.communicate(timeout=timeout_sec)
                    stdout_s = (stdout_b or b"").decode("utf-8", errors="replace")
                    parsed = parse_delimited_env_json(stdout_s, begin_m, end_m)
                    if parsed is not None:
                        profile_env = parsed
                        sources.append("pwsh_profile")
                    else:
                        errors.append(f"pwsh_profile:marker_missing(rc={proc.returncode})")
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(Exception):
                        proc.kill()
                    with contextlib.suppress(Exception):
                        proc.communicate(timeout=1.0)
                    errors.append(f"pwsh_profile:timeout({timeout_sec:.1f}s)")
            except Exception as exc:
                errors.append(f"pwsh_profile:{type(exc).__name__}: {exc}")

    merged = merge_windows_registry_and_profile_env(machine_env, user_env, profile_env)
    filtered = _filter_host_probe_env(merged)
    dur_ms = int(round((time.monotonic() - t0) * 1000))
    loaded = bool(sources)
    return filtered, {
        "loaded": loaded,
        "platform": sys.platform,
        "source": "+".join(sources) if sources else "win_probe_failed",
        "shell": shell_used,
        "count": len(filtered),
        "loaded_at": _utc_now_iso(),
        "duration_ms": dur_ms,
        "error": "; ".join(errors),
    }


def get_host_env_snapshot(
    *,
    force_refresh: bool = False,
    state_root: Optional[Path] = None,
    product_root: Optional[Path] = None,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Return cached `(env_dict, meta_dict)` from the host login shell or Windows registry/profile."""
    global _HOST_ENV_CACHE, _HOST_ENV_META

    if _is_truthy(os.environ.get("COSMOS_DISABLE_HOST_ENV_PROBE")):
        meta_disabled = {
            "loaded": False,
            "platform": sys.platform,
            "source": "disabled",
            "shell": "",
            "count": 0,
            "loaded_at": _utc_now_iso(),
            "duration_ms": 0,
            "error": "",
        }
        return {}, meta_disabled

    with _HOST_ENV_LOCK:
        if not force_refresh and _HOST_ENV_CACHE is not None:
            return dict(_HOST_ENV_CACHE), dict(_HOST_ENV_META)

    with _HOST_ENV_PROBE_LOCK:
        with _HOST_ENV_LOCK:
            if not force_refresh and _HOST_ENV_CACHE is not None:
                return dict(_HOST_ENV_CACHE), dict(_HOST_ENV_META)

        if _is_win():
            probed_env, probed_meta = _probe_windows_user_env(
                state_root=state_root,
                product_root=product_root,
            )
        else:
            probed_env, probed_meta = _probe_posix_login_env(
                state_root=state_root,
                product_root=product_root,
            )

        with _HOST_ENV_LOCK:
            if (
                not probed_meta.get("loaded")
                and _HOST_ENV_CACHE is not None
                and bool(_HOST_ENV_META.get("loaded"))
            ):
                _HOST_ENV_META["error"] = str(probed_meta.get("error") or "")
                return dict(_HOST_ENV_CACHE), dict(_HOST_ENV_META)
            _HOST_ENV_CACHE = dict(probed_env)
            _HOST_ENV_META = dict(probed_meta)
            return dict(_HOST_ENV_CACHE), dict(_HOST_ENV_META)


class HostEnvAutoRefresher:
    """Daemon thread that probes host env on startup and refreshes it periodically."""

    def __init__(
        self,
        state_root: Optional[Union[str, Path]] = None,
        *,
        product_root: Optional[Path] = None,
        interval_sec: Optional[float] = None,
        probe_on_start: bool = True,
    ) -> None:
        self.state_root: Optional[Path] = Path(state_root) if state_root is not None else None
        self.product_root = product_root
        self.interval_sec: float = resolve_host_env_refresh_interval_sec(interval_sec)
        self.probe_on_start: bool = bool(probe_on_start)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def _run_once(self) -> None:
        if _is_truthy(os.environ.get("COSMOS_DISABLE_HOST_ENV_PROBE")):
            return
        with contextlib.suppress(Exception):
            if self.state_root is not None:
                refresh_environment(self.state_root, product_root=self.product_root)
            else:
                get_host_env_snapshot(force_refresh=True, product_root=self.product_root)

    def _loop(self) -> None:
        if self.probe_on_start and not self._stop_event.is_set():
            self._run_once()
        while self.interval_sec > 0 and not self._stop_event.wait(self.interval_sec):
            self._run_once()

    def start(self) -> "HostEnvAutoRefresher":
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._stop_event.clear()
            th = threading.Thread(
                target=self._loop,
                name="cosmos-host-env-refresh",
                daemon=True,
            )
            self._thread = th
            th.start()
        return self

    def stop(self, timeout: float = 1.0) -> None:
        self._stop_event.set()
        with self._lock:
            th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=timeout)


def start_host_env_auto_refresh(
    state_root: Optional[Union[str, Path]] = None,
    *,
    product_root: Optional[Path] = None,
    interval_sec: Optional[float] = None,
    probe_on_start: bool = True,
) -> HostEnvAutoRefresher:
    """Start (or replace) the singleton background host environment auto-refresher."""
    global _ACTIVE_AUTO_REFRESHER
    with _AUTO_REFRESHER_LOCK:
        prev = _ACTIVE_AUTO_REFRESHER
        _ACTIVE_AUTO_REFRESHER = None
    if prev is not None:
        prev.stop(timeout=1.0)
    refresher = HostEnvAutoRefresher(
        state_root,
        product_root=product_root,
        interval_sec=interval_sec,
        probe_on_start=probe_on_start,
    ).start()
    with _AUTO_REFRESHER_LOCK:
        _ACTIVE_AUTO_REFRESHER = refresher
    return refresher


def stop_host_env_auto_refresh(timeout: float = 1.0) -> None:
    """Stop and clear the singleton background host environment auto-refresher."""
    global _ACTIVE_AUTO_REFRESHER
    with _AUTO_REFRESHER_LOCK:
        prev = _ACTIVE_AUTO_REFRESHER
        _ACTIVE_AUTO_REFRESHER = None
    if prev is not None:
        prev.stop(timeout=timeout)


def reset_host_env_cache() -> None:
    """Clear the cached host environment snapshot (primarily for test isolation)."""
    global _HOST_ENV_CACHE, _HOST_ENV_META
    with _HOST_ENV_LOCK:
        _HOST_ENV_CACHE = None
        _HOST_ENV_META = {
            "loaded": False,
            "platform": sys.platform,
            "source": "",
            "shell": "",
            "count": 0,
            "loaded_at": "",
            "duration_ms": 0,
            "error": "",
        }


# --- Dedicated AI-writable custom environment file (`<state_root>/custom_env.json`) ---

def custom_env_file_path(state_root: Union[str, Path]) -> Path:
    return Path(state_root) / CUSTOM_ENV_FILENAME


def _cache_key_for_path(path: Path) -> str:
    with contextlib.suppress(OSError):
        return str(path.resolve())
    return str(path)


def _parse_custom_env_payload(raw_doc: Any) -> Tuple[Dict[str, str], str, List[str]]:
    if not isinstance(raw_doc, dict):
        return {}, "", ["custom_env.json root must be a JSON object"]
    updated_at = ""
    if "vars" in raw_doc and isinstance(raw_doc.get("vars"), dict):
        vars_raw = raw_doc["vars"]
        updated_at = str(raw_doc.get("updated_at") or "")
    else:
        vars_raw = raw_doc

    clean: Dict[str, str] = {}
    ignored: List[str] = []
    for k, v in vars_raw.items():
        ks = str(k)
        k_err = validate_custom_env_key(ks)
        if k_err:
            ignored.append(ks)
            continue
        v_err = validate_custom_env_value(v)
        if v_err:
            ignored.append(ks)
            continue
        clean[ks] = str(v)
    return clean, updated_at, ignored


def load_custom_env(
    state_root: Union[str, Path],
    *,
    force_reload: bool = False,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Load `<state_root>/custom_env.json` with mtime/size-keyed caching. Never raises."""
    p = custom_env_file_path(state_root)
    ck = _cache_key_for_path(p)
    try:
        st = p.stat()
    except OSError:
        with _CUSTOM_ENV_LOCK:
            _CUSTOM_ENV_CACHE.pop(ck, None)
        return {}, {
            "custom_env_file": str(p),
            "custom_env_exists": False,
            "custom_env_count": 0,
            "custom_env_keys": [],
            "custom_env_updated_at": "",
            "custom_env_error": "",
        }

    mtime_ns = int(st.st_mtime_ns)
    size = int(st.st_size)

    if not force_reload:
        with _CUSTOM_ENV_LOCK:
            cached = _CUSTOM_ENV_CACHE.get(ck)
            if cached is not None and cached[0] == mtime_ns and cached[1] == size:
                c_vars, c_upd, c_err = cached[2], cached[3], cached[4]
                return dict(c_vars), {
                    "custom_env_file": str(p),
                    "custom_env_exists": True,
                    "custom_env_count": len(c_vars),
                    "custom_env_keys": sorted(c_vars.keys()),
                    "custom_env_updated_at": c_upd,
                    "custom_env_error": c_err,
                }

    try:
        raw_text = p.read_text(encoding="utf-8")
        raw_doc = json.loads(raw_text)
        parsed, upd_at, ignored = _parse_custom_env_payload(raw_doc)
        err_msg = ""
        if ignored:
            err_msg = f"Ignored invalid/blocked key(s): {', '.join(ignored[:10])}"
    except Exception as exc:
        parsed = {}
        upd_at = ""
        err_msg = f"{type(exc).__name__}: {exc}"

    with _CUSTOM_ENV_LOCK:
        _CUSTOM_ENV_CACHE[ck] = (mtime_ns, size, dict(parsed), upd_at, err_msg)

    return dict(parsed), {
        "custom_env_file": str(p),
        "custom_env_exists": True,
        "custom_env_count": len(parsed),
        "custom_env_keys": sorted(parsed.keys()),
        "custom_env_updated_at": upd_at,
        "custom_env_error": err_msg,
    }


def _save_custom_env_atomic(path: Path, vars_dict: Dict[str, str]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    updated_at = _utc_now_iso()
    payload = {
        "version": 1,
        "updated_at": updated_at,
        "vars": dict(sorted(vars_dict.items())),
    }
    encoded = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    fd, tmp_name = tempfile.mkstemp(
        prefix=".custom_env.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(encoded)
            fh.flush()
            with contextlib.suppress(OSError):
                os.fsync(fh.fileno())
        if not _is_win():
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise

    ck = _cache_key_for_path(path)
    with contextlib.suppress(OSError):
        st = path.stat()
        with _CUSTOM_ENV_LOCK:
            _CUSTOM_ENV_CACHE[ck] = (int(st.st_mtime_ns), int(st.st_size), dict(vars_dict), updated_at, "")
    return updated_at


def list_custom_env_vars(
    state_root: Union[str, Path],
    *,
    redact_fn: Optional[Callable[[str], str]] = None,
) -> Dict[str, Any]:
    """List variables stored in `<state_root>/custom_env.json` with optional value redaction."""
    cur_vars, meta = load_custom_env(state_root)
    out_vars: Dict[str, str] = {}
    for k in sorted(cur_vars.keys()):
        v = cur_vars[k]
        out_vars[k] = str(redact_fn(v)) if callable(redact_fn) else v
    return {
        "ok": True,
        "action": "list",
        "file": meta["custom_env_file"],
        "exists": meta["custom_env_exists"],
        "count": len(out_vars),
        "keys": list(out_vars.keys()),
        "vars": out_vars,
        "updated_at": meta["custom_env_updated_at"],
        "error": meta["custom_env_error"],
    }


def set_custom_env_vars(
    state_root: Union[str, Path],
    vars_map: Mapping[str, Any],
    *,
    replace_all: bool = False,
) -> Dict[str, Any]:
    """Validate and persist custom environment variables into `<state_root>/custom_env.json`."""
    if not isinstance(vars_map, Mapping):
        return {"ok": False, "action": "set", "error_code": "INVALID_PARAMETER", "error": "`env_vars` must be an object/dict."}

    validated: Dict[str, str] = {}
    for raw_k, raw_v in vars_map.items():
        ks = str(raw_k)
        k_err = validate_custom_env_key(ks)
        if k_err:
            return {"ok": False, "action": "set", "error_code": "INVALID_PARAMETER", "error": k_err, "key": ks}
        v_err = validate_custom_env_value(raw_v)
        if v_err:
            return {"ok": False, "action": "set", "error_code": "INVALID_PARAMETER", "error": f"{ks}: {v_err}", "key": ks}
        validated[ks] = str(raw_v)

    p = custom_env_file_path(state_root)
    with _CUSTOM_ENV_LOCK:
        cur_vars, _ = ({}, {}) if replace_all else load_custom_env(state_root, force_reload=True)
        merged = dict(cur_vars)
        for k, v in validated.items():
            _ci_set(merged, k, v)

        if len(merged) > MAX_CUSTOM_ENV_VARS:
            return {
                "ok": False,
                "action": "set",
                "error_code": "INVALID_PARAMETER",
                "error": f"Too many custom environment variables ({len(merged)}); max is {MAX_CUSTOM_ENV_VARS}.",
            }

        updated_at = _save_custom_env_atomic(p, merged)
    return {
        "ok": True,
        "action": "set",
        "file": str(p),
        "updated_keys": sorted(validated.keys()),
        "replace_all": bool(replace_all),
        "count": len(merged),
        "keys": sorted(merged.keys()),
        "updated_at": updated_at,
    }


def unset_custom_env_vars(
    state_root: Union[str, Path],
    keys: Sequence[str],
) -> Dict[str, Any]:
    """Remove specified keys from `<state_root>/custom_env.json`."""
    if not isinstance(keys, (list, tuple, set)):
        return {"ok": False, "action": "unset", "error_code": "INVALID_PARAMETER", "error": "`env_keys` must be a list of strings."}

    p = custom_env_file_path(state_root)
    with _CUSTOM_ENV_LOCK:
        cur_vars, _ = load_custom_env(state_root, force_reload=True)
        removed: List[str] = []
        for raw_k in keys:
            ks = str(raw_k or "").strip()
            if not ks:
                continue
            if _ci_pop(cur_vars, ks) is not None:
                removed.append(ks)

        updated_at = _save_custom_env_atomic(p, cur_vars)
    return {
        "ok": True,
        "action": "unset",
        "file": str(p),
        "removed_keys": removed,
        "count": len(cur_vars),
        "keys": sorted(cur_vars.keys()),
        "updated_at": updated_at,
    }


def clear_custom_env_vars(state_root: Union[str, Path]) -> Dict[str, Any]:
    """Clear all custom environment variables from `<state_root>/custom_env.json`."""
    p = custom_env_file_path(state_root)
    with _CUSTOM_ENV_LOCK:
        updated_at = _save_custom_env_atomic(p, {})
    return {
        "ok": True,
        "action": "clear",
        "file": str(p),
        "count": 0,
        "keys": [],
        "updated_at": updated_at,
    }


def get_env_status_summary(state_root: Union[str, Path]) -> Dict[str, Any]:
    """Return a strictly non-blocking summary of cached host env + `custom_env.json`."""
    with _HOST_ENV_LOCK:
        h_meta = dict(_HOST_ENV_META)
    with _AUTO_REFRESHER_LOCK:
        active_ref = _ACTIVE_AUTO_REFRESHER
    eff_interval = (
        float(active_ref.interval_sec)
        if active_ref is not None and active_ref.is_running
        else resolve_host_env_refresh_interval_sec()
    )
    _custom_vars, c_meta = load_custom_env(state_root)
    return {
        "host_env_loaded": bool(h_meta.get("loaded")),
        "host_env_count": int(h_meta.get("count") or 0),
        "host_env_source": str(h_meta.get("source") or ""),
        "host_env_shell": str(h_meta.get("shell") or ""),
        "host_env_loaded_at": str(h_meta.get("loaded_at") or ""),
        "host_env_duration_ms": int(h_meta.get("duration_ms") or 0),
        "host_env_error": str(h_meta.get("error") or ""),
        "auto_refresh_interval_sec": eff_interval,
        **c_meta,
    }


def refresh_environment(
    state_root: Union[str, Path],
    *,
    product_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Re-probe host shell/system environment snapshot and force-reload `custom_env.json`."""
    _host_vars, _host_meta = get_host_env_snapshot(
        force_refresh=True,
        state_root=Path(state_root),
        product_root=product_root,
    )
    load_custom_env(state_root, force_reload=True)
    return get_env_status_summary(state_root)


def merge_host_and_custom_env(
    base_env: Dict[str, str],
    *,
    state_root: Optional[Path] = None,
    product_root: Optional[Path] = None,
    exclude_venv: Optional[Path] = None,
    include_custom_env: bool = True,
) -> Tuple[Dict[str, str], List[str], List[str]]:
    """Merge cached host env snapshot and `<state_root>/custom_env.json` onto `base_env`.

    Returns `(merged_env, custom_path_entries, host_path_entries)`.
    Caller is responsible for composing final `PATH` with project `.venv`/`.conda` precedence.
    """
    merged = dict(base_env)
    sep = os.pathsep

    host_vars, _ = get_host_env_snapshot(
        force_refresh=False,
        state_root=state_root,
        product_root=product_root,
    )
    host_raw_path = ""
    for k, v in host_vars.items():
        if _should_skip_host_key(k):
            continue
        ku = k.upper()
        if ku == "PATH":
            host_raw_path = v
            continue
        if ku in _CRITICAL_NONEMPTY_KEYS and not v.strip():
            continue
        _ci_set(merged, k, v)

    host_path_entries: List[str] = []
    if host_raw_path:
        try:
            from cosmos_mcp.core.guard import get_stripped_host_path

            stripped_hp = get_stripped_host_path(
                host_raw_path,
                exclude_venv=exclude_venv,
                state_root=state_root,
                product_root=product_root,
            )
        except Exception:
            stripped_hp = host_raw_path
        host_path_entries = [p for p in stripped_hp.split(sep) if p.strip()]

    custom_path_entries: List[str] = []
    if include_custom_env and state_root is not None:
        custom_vars, _ = load_custom_env(state_root)
        for k, v in custom_vars.items():
            ku = k.upper()
            if ku == "PATH":
                custom_path_entries = [p for p in v.split(sep) if p.strip()]
                continue
            if ku == "PYTHONPATH":
                custom_pp = [p for p in v.split(sep) if p.strip()]
                existing_pp = [p for p in _ci_get(merged, "PYTHONPATH", "").split(sep) if p.strip()]
                dedup_pp = _dedup_path_entries(
                    custom_pp + existing_pp,
                    sep=sep,
                    case_insensitive=_is_win(),
                )
                if dedup_pp:
                    _ci_set(merged, "PYTHONPATH", sep.join(dedup_pp))
                continue
            _ci_set(merged, k, v)

    return merged, custom_path_entries, host_path_entries
