"""Shell-free, read-only host system inspection (`cosmos_mcp.core.sys_inspect`).

Pure Python >=3.10 standard library primitives (zero third-party dependencies):
- `ports`: listening TCP IPv4/IPv6 sockets with PID & executable name.
  - Windows: `iphlpapi.GetExtendedTcpTable` (`AF_INET`/`AF_INET6`, `TCP_TABLE_OWNER_PID_LISTENER`)
  - Linux: `/proc/net/tcp`, `/proc/net/tcp6` (+ best-effort `/proc/<pid>/fd` inode mapping)
  - macOS / fallback: shell-free `lsof -nP -iTCP -sTCP:LISTEN`
- `processes`: privacy-safe process table (`pid`, `ppid`, `exe_name` ONLY; never cmdline/environ).
- `toolchains`: bounded parallel probe of 20 common developer toolchains with sensitive redaction.
- `hardware`: CPU model/cores/arch, memory usage, fixed disks, uptime, optional NVIDIA GPU summary.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import contextlib
import ctypes
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import string
import subprocess
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

from cosmos_mcp.core.os_proc_inspect import iter_process_table
from cosmos_mcp.core.proc import decode_process_bytes, win32_no_window_flags

INSPECT_SECTIONS: Tuple[str, ...] = ("ports", "processes", "toolchains", "hardware")

_DEFAULT_INSPECT_LIMIT: int = 40
_MIN_INSPECT_LIMIT: int = 1
_MAX_INSPECT_LIMIT: int = 200
_MAX_TOOLCHAIN_WORKERS: int = 6
_PROBE_TIMEOUT_SECONDS: float = 2.0
_MAX_VERSION_LEN: int = 120

_TOOLCHAIN_SPECS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("python", ("--version",)),
    ("uv", ("--version",)),
    ("pip", ("--version",)),
    ("node", ("--version",)),
    ("npm", ("--version",)),
    ("pnpm", ("--version",)),
    ("bun", ("--version",)),
    ("git", ("--version",)),
    ("gh", ("--version",)),
    ("go", ("version",)),
    ("rustc", ("--version",)),
    ("cargo", ("--version",)),
    ("java", ("-version",)),
    ("dotnet", ("--version",)),
    ("docker", ("--version",)),
    ("cmake", ("--version",)),
    ("rg", ("--version",)),
    ("ffmpeg", ("-version",)),
    ("cloudflared", ("--version",)),
    ("ssh", ("-V",)),
)

_AF_INET: int = 2
_AF_INET6: int = 23
_TCP_TABLE_OWNER_PID_LISTENER: int = 3
_ERROR_INSUFFICIENT_BUFFER: int = 122
_DRIVE_FIXED: int = 3


def _clamp_limit(raw_limit: Any) -> int:
    try:
        if isinstance(raw_limit, bool):
            return _DEFAULT_INSPECT_LIMIT
        val = int(raw_limit if raw_limit is not None else _DEFAULT_INSPECT_LIMIT)
    except (TypeError, ValueError):
        return _DEFAULT_INSPECT_LIMIT
    if val <= 0:
        return _DEFAULT_INSPECT_LIMIT
    return max(_MIN_INSPECT_LIMIT, min(_MAX_INSPECT_LIMIT, val))


def _redact_text(text: str, guard: Optional[Any]) -> str:
    if not text or guard is None:
        return text
    fn = getattr(guard, "redact_sensitive_output", None)
    if callable(fn):
        try:
            return str(fn(text))
        except Exception:
            return text
    return text


def _which_system_path(name: str) -> Optional[str]:
    """Resolve an executable strictly from absolute entries in PATH (never CWD or relative dirs)."""
    clean_name = str(name or "").strip()
    if not clean_name:
        return None
    raw_path = os.environ.get("PATH", "")
    if not raw_path:
        return None

    is_win = sys.platform == "win32"
    if is_win:
        raw_exts = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        exts: List[str] = []
        for ext in raw_exts.split(";"):
            e = ext.strip().lower()
            if not e:
                continue
            if not e.startswith("."):
                e = f".{e}"
            if e not in exts:
                exts.append(e)
        if not exts:
            exts = [".com", ".exe", ".bat", ".cmd"]
        suffix = Path(clean_name).suffix.lower()
        cand_names = [clean_name] if (suffix and suffix in exts) else [f"{clean_name}{ext}" for ext in exts]
    else:
        cand_names = [clean_name]

    for entry in raw_path.split(os.pathsep):
        d = entry.strip().strip('"')
        if not d or not os.path.isabs(d):
            continue
        base_dir = Path(d)
        for cname in cand_names:
            cand = base_dir / cname
            try:
                if cand.is_file() and (is_win or os.access(cand, os.X_OK)):
                    return str(cand)
            except OSError:
                continue
    return None


def _run_probe_argv(argv: Sequence[str], *, timeout: float = _PROBE_TIMEOUT_SECONDS) -> Tuple[int, str, str]:
    """Run a shell-free argv probe with DEVNULL stdin and no console window on Windows."""
    try:
        proc = subprocess.run(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            creationflags=win32_no_window_flags(),
        )
        out = decode_process_bytes(proc.stdout or b"")
        err = decode_process_bytes(proc.stderr or b"")
        return int(proc.returncode), out, err
    except (OSError, subprocess.SubprocessError, ValueError):
        return -1, "", ""


def parse_inspect_sections(raw: str) -> Tuple[List[str], Optional[str]]:
    """Parse `inspect` parameter into validated, deduplicated section names."""
    clean = str(raw or "").strip()
    if not clean:
        return [], None

    tokens = [tok.strip().lower() for tok in clean.split(",") if tok.strip()]
    if not tokens:
        return (
            [],
            f"Unsupported inspect section(s): {clean!r}. Allowed: {', '.join(INSPECT_SECTIONS)}, all",
        )

    bad = [t for t in tokens if t != "all" and t not in INSPECT_SECTIONS]
    if bad:
        return (
            [],
            f"Unsupported inspect section(s): {', '.join(bad)}. Allowed: {', '.join(INSPECT_SECTIONS)}, all",
        )

    out: List[str] = []
    seen = set()
    for tok in tokens:
        if tok == "all":
            for sec in INSPECT_SECTIONS:
                if sec not in seen:
                    seen.add(sec)
                    out.append(sec)
        elif tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out, None


def _build_pid_name_map() -> Dict[int, str]:
    mapping: Dict[int, str] = {}
    for entry in iter_process_table():
        mapping[int(entry.pid)] = str(entry.exe_name or "")
    return mapping


def _collect_win32_tcp_table(af_family: int, proto: str, pid_names: Dict[int, str]) -> List[Dict[str, Any]]:
    from ctypes import wintypes

    class _MIB_TCPROW_OWNER_PID(ctypes.Structure):
        _fields_ = [
            ("dwState", wintypes.DWORD),
            ("dwLocalAddr", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("dwRemoteAddr", wintypes.DWORD),
            ("dwRemotePort", wintypes.DWORD),
            ("dwOwningPid", wintypes.DWORD),
        ]

    class _MIB_TCP6ROW_OWNER_PID(ctypes.Structure):
        _fields_ = [
            ("ucLocalAddr", ctypes.c_ubyte * 16),
            ("dwLocalScopeId", wintypes.DWORD),
            ("dwLocalPort", wintypes.DWORD),
            ("ucRemoteAddr", ctypes.c_ubyte * 16),
            ("dwRemoteScopeId", wintypes.DWORD),
            ("dwRemotePort", wintypes.DWORD),
            ("dwState", wintypes.DWORD),
            ("dwOwningPid", wintypes.DWORD),
        ]

    row_cls = _MIB_TCPROW_OWNER_PID if af_family == _AF_INET else _MIB_TCP6ROW_OWNER_PID
    row_size = ctypes.sizeof(row_cls)

    iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    iphlpapi.GetExtendedTcpTable.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
        wintypes.ULONG,
        ctypes.c_int,
        wintypes.ULONG,
    ]
    iphlpapi.GetExtendedTcpTable.restype = wintypes.DWORD

    size = wintypes.DWORD(0)
    rc = iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, af_family, _TCP_TABLE_OWNER_PID_LISTENER, 0)
    buf = None
    for _ in range(3):
        if rc != _ERROR_INSUFFICIENT_BUFFER and int(size.value) == 0:
            break
        alloc_size = max(int(size.value), 4 + row_size)
        buf = ctypes.create_string_buffer(alloc_size)
        size = wintypes.DWORD(alloc_size)
        rc = iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False, af_family, _TCP_TABLE_OWNER_PID_LISTENER, 0)
        if rc == 0:
            break
        if rc != _ERROR_INSUFFICIENT_BUFFER:
            return []

    if rc != 0 or buf is None:
        return []

    if len(buf) < 4:
        return []

    num_entries = int(wintypes.DWORD.from_buffer_copy(buf.raw[:4]).value)
    if 4 + num_entries * row_size > len(buf):
        return []

    base_addr = ctypes.addressof(buf) + 4
    rows: List[Dict[str, Any]] = []
    for i in range(num_entries):
        row = row_cls.from_address(base_addr + i * row_size)
        if af_family == _AF_INET:
            raw_addr = bytes(ctypes.c_uint32(row.dwLocalAddr))
            bind_addr = socket.inet_ntop(socket.AF_INET, raw_addr)
        else:
            raw_addr = bytes(row.ucLocalAddr)
            bind_addr = socket.inet_ntop(socket.AF_INET6, raw_addr)
        port = int(socket.ntohs(int(row.dwLocalPort) & 0xFFFF))
        pid = int(row.dwOwningPid)
        rows.append(
            {
                "proto": proto,
                "bind_addr": bind_addr,
                "port": port,
                "pid": pid,
                "exe_name": pid_names.get(pid, ""),
            }
        )
    return rows


def _decode_proc_net_ipv4(hex_addr: str) -> str:
    try:
        raw = bytes.fromhex(hex_addr)
        if len(raw) != 4:
            return hex_addr
        ordered = raw[::-1] if sys.byteorder == "little" else raw
        return socket.inet_ntop(socket.AF_INET, ordered)
    except (ValueError, OSError):
        return hex_addr


def _decode_proc_net_ipv6(hex_addr: str) -> str:
    try:
        raw = bytes.fromhex(hex_addr)
        if len(raw) != 16:
            return hex_addr
        words = [raw[i : i + 4][::-1] if sys.byteorder == "little" else raw[i : i + 4] for i in range(0, 16, 4)]
        return socket.inet_ntop(socket.AF_INET6, b"".join(words))
    except (ValueError, OSError):
        return hex_addr


def _build_linux_inode_pid_map() -> Dict[str, int]:
    mapping: Dict[str, int] = {}
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return mapping
    with contextlib.suppress(OSError):
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            fd_dir = entry / "fd"
            with contextlib.suppress(OSError):
                for fd in fd_dir.iterdir():
                    with contextlib.suppress(OSError):
                        target = fd.readlink().as_posix()
                        if target.startswith("socket:[") and target.endswith("]"):
                            inode = target[8:-1]
                            if inode:
                                mapping[inode] = pid
    return mapping


def _collect_linux_proc_net_ports(pid_names: Dict[int, str]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    inode_to_pid = _build_linux_inode_pid_map()
    for path_str, proto, is_v6 in (
        ("/proc/net/tcp", "tcp4", False),
        ("/proc/net/tcp6", "tcp6", True),
    ):
        net_path = Path(path_str)
        if not net_path.is_file():
            continue
        with contextlib.suppress(OSError):
            lines = net_path.read_text(encoding="utf-8", errors="ignore").splitlines()
            for line in lines[1:]:
                parts = line.split()
                if len(parts) < 10:
                    continue
                if parts[3].upper() != "0A":  # TCP_LISTEN
                    continue
                local = parts[1]
                if ":" not in local:
                    continue
                addr_hex, port_hex = local.rsplit(":", 1)
                try:
                    port = int(port_hex, 16)
                except ValueError:
                    continue
                bind_addr = _decode_proc_net_ipv6(addr_hex) if is_v6 else _decode_proc_net_ipv4(addr_hex)
                inode = parts[9]
                pid = int(inode_to_pid.get(inode, 0))
                rows.append(
                    {
                        "proto": proto,
                        "bind_addr": bind_addr,
                        "port": port,
                        "pid": pid,
                        "exe_name": pid_names.get(pid, "") if pid else "",
                    }
                )
    return rows


def _parse_lsof_field_output(stdout: str, pid_names: Dict[int, str]) -> List[Dict[str, Any]]:
    """Parse machine-readable `lsof -nP -iTCP -sTCP:LISTEN -F pcnt` output."""
    rows: List[Dict[str, Any]] = []
    cur_pid = 0
    cur_cmd = ""
    cur_type = ""
    for line in str(stdout or "").splitlines():
        if not line:
            continue
        tag = line[0]
        val = line[1:]
        if tag == "p":
            try:
                cur_pid = int(val)
            except ValueError:
                cur_pid = 0
            cur_cmd = ""
            cur_type = ""
        elif tag == "c":
            cur_cmd = val
        elif tag == "t":
            cur_type = val
        elif tag == "n":
            if ":" not in val:
                continue
            bind_raw, port_str = val.rsplit(":", 1)
            try:
                port = int(port_str)
            except ValueError:
                continue
            bind_addr = bind_raw.strip("[]")
            proto = "tcp6" if "6" in cur_type.upper() else "tcp4"
            rows.append(
                {
                    "proto": proto,
                    "bind_addr": bind_addr,
                    "port": port,
                    "pid": cur_pid,
                    "exe_name": pid_names.get(cur_pid, cur_cmd) if cur_pid else cur_cmd,
                }
            )
    return rows


def _collect_lsof_ports(pid_names: Dict[int, str]) -> List[Dict[str, Any]]:
    lsof_exe = _which_system_path("lsof")
    if not lsof_exe:
        return []
    rc, stdout, _ = _run_probe_argv([lsof_exe, "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pcnt"], timeout=3.0)
    if rc != 0 or not stdout:
        return []
    return _parse_lsof_field_output(stdout, pid_names)


def inspect_listening_ports(*, filter_text: str = "", limit: int = _DEFAULT_INSPECT_LIMIT) -> Dict[str, Any]:
    """List listening TCP sockets (IPv4/IPv6) with PID & executable name, without spawning a shell."""
    eff_limit = _clamp_limit(limit)
    pid_names = _build_pid_name_map()
    raw_rows: List[Dict[str, Any]] = []

    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            raw_rows.extend(_collect_win32_tcp_table(_AF_INET, "tcp4", pid_names))
        with contextlib.suppress(Exception):
            raw_rows.extend(_collect_win32_tcp_table(_AF_INET6, "tcp6", pid_names))
    elif Path("/proc/net/tcp").is_file() or Path("/proc/net/tcp6").is_file():
        raw_rows.extend(_collect_linux_proc_net_ports(pid_names))
    else:
        raw_rows.extend(_collect_lsof_ports(pid_names))

    dedup: Dict[Tuple[str, str, int, int], Dict[str, Any]] = {}
    for item in raw_rows:
        key = (item["proto"], item["bind_addr"], int(item["port"]), int(item["pid"]))
        if key not in dedup:
            dedup[key] = item

    needle = str(filter_text or "").strip().lower()
    matched: List[Dict[str, Any]] = []
    for item in dedup.values():
        if needle:
            hay = f"{item['port']} {item['pid']} {item['exe_name']} {item['bind_addr']} {item['proto']}".lower()
            if needle not in hay:
                continue
        matched.append(item)

    matched.sort(key=lambda r: (int(r["port"]), str(r["proto"]), int(r["pid"]), str(r["bind_addr"])))
    total = len(matched)
    sliced = matched[:eff_limit]
    return {
        "ok": True,
        "total_count": total,
        "returned_count": len(sliced),
        "truncated": total > len(sliced),
        "ports": sliced,
    }


def inspect_processes(*, filter_text: str = "", limit: int = _DEFAULT_INSPECT_LIMIT) -> Dict[str, Any]:
    """List running processes (`pid`, `ppid`, `exe_name` only — never cmdline or environ)."""
    eff_limit = _clamp_limit(limit)
    needle = str(filter_text or "").strip().lower()

    matched: List[Dict[str, Any]] = []
    name_counts: Counter[str] = Counter()

    for entry in iter_process_table():
        pid = int(entry.pid)
        ppid = int(entry.ppid)
        exe_name = str(entry.exe_name or "")
        if needle:
            hay = f"{exe_name} {pid} {ppid}".lower()
            if needle not in hay:
                continue
        matched.append({"pid": pid, "ppid": ppid, "exe_name": exe_name})
        if exe_name:
            name_counts[exe_name] += 1

    matched.sort(key=lambda r: (str(r["exe_name"]).lower(), int(r["pid"])))
    total = len(matched)
    sliced = matched[:eff_limit]
    top_by_name = [{"exe_name": name, "count": cnt} for name, cnt in name_counts.most_common(10)]
    return {
        "ok": True,
        "total_count": total,
        "returned_count": len(sliced),
        "truncated": total > len(sliced),
        "top_by_name": top_by_name,
        "processes": sliced,
    }


def _first_nonempty_line(text: str) -> str:
    for line in str(text or "").splitlines():
        s = line.strip()
        if s:
            return s[:_MAX_VERSION_LEN]
    return ""


def _probe_single_toolchain(name: str, args: Tuple[str, ...], guard: Optional[Any]) -> Dict[str, Any]:
    exe = _which_system_path(name)
    is_win_store_stub = bool(
        name == "python"
        and sys.platform == "win32"
        and exe
        and "windowsapps" in exe.lower()
    )
    if name == "python" and (not exe or is_win_store_stub):
        exe = sys.executable

    if not exe:
        return {"name": name, "installed": False, "path": "", "version": ""}

    rc, stdout, stderr = _run_probe_argv([exe, *args], timeout=_PROBE_TIMEOUT_SECONDS)
    combined = f"{stdout}\n{stderr}".strip()
    version_line = _first_nonempty_line(combined)

    if name == "python" and (rc != 0 or not version_line or "python was not found" in combined.lower()):
        exe = sys.executable
        rc, stdout, stderr = _run_probe_argv([exe, *args], timeout=_PROBE_TIMEOUT_SECONDS)
        combined = f"{stdout}\n{stderr}".strip()
        version_line = _first_nonempty_line(combined) or f"Python {platform.python_version()}"
        rc = 0

    installed = bool(rc == 0)
    if name == "python":
        installed = True
        if not version_line:
            version_line = f"Python {platform.python_version()}"

    return {
        "name": name,
        "installed": installed,
        "path": _redact_text(str(exe), guard),
        "version": _redact_text(version_line, guard) if installed else "",
    }


def inspect_toolchains(*, filter_text: str = "", guard: Optional[Any] = None) -> Dict[str, Any]:
    """Probe curated developer toolchains in bounded parallel without spawning a shell."""
    needle = str(filter_text or "").strip().lower()
    specs = [spec for spec in _TOOLCHAIN_SPECS if (not needle or needle in spec[0].lower())]
    if not specs:
        return {"ok": True, "checked_count": 0, "installed_count": 0, "toolchains": []}

    workers = max(1, min(_MAX_TOOLCHAIN_WORKERS, len(specs)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(lambda s: _probe_single_toolchain(s[0], s[1], guard), specs))

    installed_count = sum(1 for r in rows if r["installed"])
    return {
        "ok": True,
        "checked_count": len(rows),
        "installed_count": installed_count,
        "toolchains": rows,
    }


def _read_cpu_model() -> str:
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                model = str(val or "").strip()
                if model:
                    return model
    elif sys.platform.startswith("linux"):
        cpuinfo = Path("/proc/cpuinfo")
        if cpuinfo.is_file():
            with contextlib.suppress(OSError):
                for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.lower().startswith("model name"):
                        _, _, rhs = line.partition(":")
                        model = rhs.strip()
                        if model:
                            return model
    elif sys.platform == "darwin":
        rc, stdout, _ = _run_probe_argv(["sysctl", "-n", "machdep.cpu.brand_string"], timeout=1.5)
        if rc == 0 and stdout.strip():
            return stdout.strip()
    return str(platform.processor() or "").strip()


def _read_memory_info() -> Dict[str, Any]:
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            from ctypes import wintypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_uint64),
                    ("ullAvailPhys", ctypes.c_uint64),
                    ("ullTotalPageFile", ctypes.c_uint64),
                    ("ullAvailPageFile", ctypes.c_uint64),
                    ("ullTotalVirtual", ctypes.c_uint64),
                    ("ullAvailVirtual", ctypes.c_uint64),
                    ("ullAvailExtendedVirtual", ctypes.c_uint64),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            if k32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                total_b = int(stat.ullTotalPhys)
                avail_b = int(stat.ullAvailPhys)
                used_pct = ((total_b - avail_b) / total_b * 100.0) if total_b > 0 else 0.0
                return {
                    "total_gb": round(total_b / (1024 ** 3), 2),
                    "available_gb": round(avail_b / (1024 ** 3), 2),
                    "used_percent": round(used_pct, 1),
                }
    elif Path("/proc/meminfo").is_file():
        with contextlib.suppress(OSError):
            kv: Dict[str, int] = {}
            for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                m = re.match(r"^(\w+):\s+(\d+)\s*kB", line)
                if m:
                    kv[m.group(1)] = int(m.group(2)) * 1024
            total_b = kv.get("MemTotal", 0)
            avail_b = kv.get("MemAvailable", kv.get("MemFree", 0))
            if total_b > 0:
                used_pct = (total_b - avail_b) / total_b * 100.0
                return {
                    "total_gb": round(total_b / (1024 ** 3), 2),
                    "available_gb": round(avail_b / (1024 ** 3), 2),
                    "used_percent": round(used_pct, 1),
                }
    elif sys.platform == "darwin":
        rc_t, out_t, _ = _run_probe_argv(["sysctl", "-n", "hw.memsize"], timeout=1.5)
        if rc_t == 0 and out_t.strip().isdigit():
            total_b = int(out_t.strip())
            avail_b = 0
            rc_v, out_v, _ = _run_probe_argv(["vm_stat"], timeout=1.5)
            if rc_v == 0 and out_v:
                page_size = 4096
                m_ps = re.search(r"page size of (\d+) bytes", out_v)
                if m_ps:
                    page_size = int(m_ps.group(1))
                free_pages = 0
                for key in ("Pages free", "Pages inactive", "Pages speculative"):
                    m_pg = re.search(rf"{re.escape(key)}:\s+(\d+)", out_v)
                    if m_pg:
                        free_pages += int(m_pg.group(1))
                avail_b = free_pages * page_size
            info: Dict[str, Any] = {"total_gb": round(total_b / (1024 ** 3), 2)}
            if avail_b > 0:
                used_pct = (total_b - avail_b) / total_b * 100.0 if total_b > 0 else 0.0
                info["available_gb"] = round(avail_b / (1024 ** 3), 2)
                info["used_percent"] = round(used_pct, 1)
            return info
    return {}


def _read_disks_info(workspace: str) -> List[Dict[str, Any]]:
    disks: List[Dict[str, Any]] = []
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetLogicalDrives.restype = ctypes.c_uint32
            k32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
            k32.GetDriveTypeW.restype = ctypes.c_uint32
            mask = int(k32.GetLogicalDrives())
            for idx, letter in enumerate(string.ascii_uppercase):
                if not (mask & (1 << idx)):
                    continue
                root = f"{letter}:\\"
                if int(k32.GetDriveTypeW(root)) != _DRIVE_FIXED:
                    continue
                with contextlib.suppress(OSError):
                    usage = shutil.disk_usage(root)
                    total_b = int(usage.total)
                    free_b = int(usage.free)
                    used_pct = ((total_b - free_b) / total_b * 100.0) if total_b > 0 else 0.0
                    disks.append(
                        {
                            "mount": root,
                            "total_gb": round(total_b / (1024 ** 3), 2),
                            "free_gb": round(free_b / (1024 ** 3), 2),
                            "used_percent": round(used_pct, 1),
                        }
                    )
        return disks

    candidates: List[str] = ["/"]
    if workspace and Path(workspace).exists():
        candidates.append(workspace)
    seen_devs = set()
    for cand in candidates:
        with contextlib.suppress(OSError):
            st = Path(cand).stat()
            if st.st_dev in seen_devs:
                continue
            seen_devs.add(st.st_dev)
            usage = shutil.disk_usage(cand)
            total_b = int(usage.total)
            free_b = int(usage.free)
            used_pct = ((total_b - free_b) / total_b * 100.0) if total_b > 0 else 0.0
            disks.append(
                {
                    "mount": cand,
                    "total_gb": round(total_b / (1024 ** 3), 2),
                    "free_gb": round(free_b / (1024 ** 3), 2),
                    "used_percent": round(used_pct, 1),
                }
            )
    return disks


def _read_uptime_seconds() -> Optional[int]:
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetTickCount64.restype = ctypes.c_uint64
            return int(k32.GetTickCount64() // 1000)
    elif Path("/proc/uptime").is_file():
        with contextlib.suppress(OSError, ValueError):
            first = Path("/proc/uptime").read_text(encoding="utf-8", errors="ignore").split()[0]
            return int(float(first))
    return None


def _read_gpus_info(guard: Optional[Any]) -> List[Dict[str, Any]]:
    smi = _which_system_path("nvidia-smi")
    if not smi:
        return []
    rc, stdout, _ = _run_probe_argv(
        [smi, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
        timeout=_PROBE_TIMEOUT_SECONDS,
    )
    if rc != 0 or not stdout.strip():
        return []
    gpus: List[Dict[str, Any]] = []
    for line in stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        gpus.append(
            {
                "name": _redact_text(parts[0], guard),
                "memory_total_mb": int(parts[1]) if parts[1].isdigit() else parts[1],
                "memory_used_mb": int(parts[2]) if parts[2].isdigit() else parts[2],
            }
        )
    return gpus


def inspect_hardware(*, workspace: str = "", guard: Optional[Any] = None) -> Dict[str, Any]:
    """Return read-only CPU, memory, fixed disk, uptime, and optional NVIDIA GPU summary."""
    return {
        "ok": True,
        "os": platform.platform(),
        "cpu": {
            "cpu_count": int(os.cpu_count() or 0),
            "arch": str(platform.machine() or ""),
            "model": _read_cpu_model(),
        },
        "memory": _read_memory_info(),
        "disks": _read_disks_info(workspace),
        "uptime_seconds": _read_uptime_seconds(),
        "gpus": _read_gpus_info(guard),
    }


def run_system_inspect(
    inspect: str,
    *,
    inspect_filter: str = "",
    inspect_limit: int = _DEFAULT_INSPECT_LIMIT,
    workspace: str = "",
    guard: Optional[Any] = None,
) -> Dict[str, Any]:
    """Dispatch requested read-only system inspect sections."""
    sections, err = parse_inspect_sections(inspect)
    if err:
        return {
            "ok": False,
            "error_code": "INVALID_PARAMETER",
            "error": err,
            "allowed_sections": [*INSPECT_SECTIONS, "all"],
        }
    clean_filter = str(inspect_filter or "").strip()
    eff_limit = _clamp_limit(inspect_limit)
    res: Dict[str, Any] = {
        "ok": True,
        "sections": sections,
        "filter": clean_filter,
        "limit": eff_limit,
    }
    for sec in sections:
        if sec == "ports":
            res["ports"] = inspect_listening_ports(filter_text=clean_filter, limit=eff_limit)
        elif sec == "processes":
            res["processes"] = inspect_processes(filter_text=clean_filter, limit=eff_limit)
        elif sec == "toolchains":
            res["toolchains"] = inspect_toolchains(filter_text=clean_filter, guard=guard)
        elif sec == "hardware":
            res["hardware"] = inspect_hardware(workspace=workspace, guard=guard)
    return res
