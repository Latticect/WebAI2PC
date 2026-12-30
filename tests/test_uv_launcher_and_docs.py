"""Tests for uv-prioritized startup scripts, interactive uv install prompts, bootstrapper uv/pip fallback, and docs."""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from typing import Any, List, Tuple

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from cosmos_mcp.launcher import bootstrap  # noqa: E402


def test_startup_scripts_prioritize_uv_prompt_install_and_preserve_line_endings() -> None:
    bat_bytes = (REPO_ROOT / "一键启动_Cosmos_MCP.bat").read_bytes()
    assert b"\r\n" in bat_bytes and b"\r\r\n" not in bat_bytes
    assert b"\n" not in bat_bytes.replace(b"\r\n", b"")
    bat_txt = bat_bytes.decode("utf-8")

    # uv detection precedes py -3 / PATH python fallback
    idx_uv = bat_txt.index("call :find_uv")
    idx_py_launcher = bat_txt.index("where py 2^>nul")
    idx_path_python = bat_txt.index("where python 2^>nul")
    assert idx_uv < idx_py_launcher < idx_path_python

    # Interactive prompt with strict Y-prefix check, COSMOS_NO_UV_INSTALL guard, lightweight guard, and official URLs
    assert "https://docs.astral.sh/uv/getting-started/installation/" in bat_txt
    assert "https://github.com/astral-sh/uv/releases" in bat_txt
    assert "https://astral.sh/uv/install.ps1" in bat_txt
    assert 'set /p "_COSMOS_INSTALL_UV=' in bat_txt
    assert '"%_COSMOS_INSTALL_UV:~0,1%"=="Y"' in bat_txt
    assert 'COSMOS_NO_UV_INSTALL' in bat_txt
    assert "_COSMOS_LIGHTWEIGHT" in bat_txt

    sh_bytes = (REPO_ROOT / "start_cosmos_mcp.sh").read_bytes()
    assert b"\r" not in sh_bytes
    sh_txt = sh_bytes.decode("utf-8")

    # uv detection precedes python3 fallback in shell script
    idx_sh_uv = sh_txt.index('UV_BIN="$(find_uv || true)"')
    idx_sh_py3 = sh_txt.index('"$(command -v python3 2>/dev/null || true)"')
    assert idx_sh_uv < idx_sh_py3

    # python-embed priority before .venv preserved
    assert sh_txt.index("${STATE_ROOT}/python-embed/bin/python3") < sh_txt.index("${STATE_ROOT}/.venv/bin/python")

    assert "https://docs.astral.sh/uv/getting-started/installation/" in sh_txt
    assert "https://github.com/astral-sh/uv/releases" in sh_txt
    assert "https://astral.sh/uv/install.sh" in sh_txt
    assert "INSTALL_UV_CHOICE" in sh_txt
    assert "COSMOS_NO_UV_INSTALL" in sh_txt
    assert "IS_LIGHTWEIGHT" in sh_txt


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash syntax & E2E checks")
def test_start_cosmos_mcp_sh_uv_priority_lightweight_and_missing_env_e2e(tmp_path: Path) -> None:
    sh_path = REPO_ROOT / "start_cosmos_mcp.sh"
    chk = subprocess.run(["bash", "-n", str(sh_path)], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, chk.stderr

    # 1) Verify start_cosmos_mcp.sh prioritizes `uv python find` and does NOT run `uv python install` for `--version`
    uv_log = tmp_path / "uv_calls.log"
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    fake_uv = fake_bin / "uv"
    fake_uv.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{uv_log}"\n'
        'if [[ "${1:-}" == "python" && "${2:-}" == "find" ]]; then\n'
        f'    printf "%s\\n" "{sys.executable}"\n'
        "    exit 0\n"
        "fi\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o755)

    env = {
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
        "COSMOS_MCP_STATE_DIR": str(tmp_path / "state"),
        "COSMOS_NO_PAUSE": "1",
    }
    proc = subprocess.run(
        ["/bin/bash", str(sh_path), "--version"],
        cwd=str(REPO_ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "cosmos-mcp" in proc.stdout
    uv_calls = uv_log.read_text(encoding="utf-8")
    assert "python find >=3.10,<3.15" in uv_calls
    assert "python install" not in uv_calls

    # 2) Missing both `uv` and compatible `python3`: verify exit 1 with official uv download URLs
    fake_repo = tmp_path / "missing_env_repo"
    (fake_repo / "src" / "cosmos_mcp").mkdir(parents=True)
    (fake_repo / "src" / "cosmos_mcp" / "__init__.py").write_text('__version__ = "1.4.0"\n', encoding="utf-8")
    isolated_sh_txt = (
        sh_path.read_text(encoding="utf-8")
        .replace("/usr/local/bin/python3", str(tmp_path / "nonexistent_py3"))
        .replace("/opt/homebrew/bin/python3", str(tmp_path / "nonexistent_brew_py3"))
        .replace("/usr/local/bin/uv", str(tmp_path / "nonexistent_uv"))
        .replace("/opt/homebrew/bin/uv", str(tmp_path / "nonexistent_brew_uv"))
    )
    isolated_sh = fake_repo / "start_cosmos_mcp.sh"
    isolated_sh.write_text(isolated_sh_txt, encoding="utf-8")
    isolated_sh.chmod(0o755)

    minimal_bin = tmp_path / "minimal_bin"
    minimal_bin.mkdir()
    for tool in ("dirname", "uname", "mkdir"):
        for base in ("/usr/bin", "/bin"):
            cand = Path(base) / tool
            if cand.exists():
                (minimal_bin / tool).symlink_to(cand)
                break

    proc_missing = subprocess.run(
        ["/bin/bash", str(isolated_sh), "--version"],
        cwd=str(fake_repo),
        env={
            "PATH": str(minimal_bin),
            "HOME": str(tmp_path / "empty_home"),
            "COSMOS_MCP_STATE_DIR": str(tmp_path / "empty_state"),
            "COSMOS_NO_PAUSE": "1",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert proc_missing.returncode == 1
    combined = proc_missing.stdout + proc_missing.stderr
    assert "https://docs.astral.sh/uv/getting-started/installation/" in combined
    assert "https://github.com/astral-sh/uv/releases" in combined


def test_bootstrap_uv_fallback_heals_missing_pip_on_demand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_venv_py = tmp_path / "python"
    fake_venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
    healed: List[Path] = []
    calls: List[List[str]] = []

    monkeypatch.setattr(bootstrap, "find_uv_exe", lambda: "/fake/uv")
    monkeypatch.setattr(bootstrap, "find_wheelhouse_dir", lambda: None)
    monkeypatch.setattr(bootstrap, "_has_pip", lambda _p: False)
    monkeypatch.setattr(bootstrap, "heal_missing_pip", lambda p, *_a, **_kw: healed.append(Path(p)) or True)

    def _uv_fail_then_pip_ok(cmd: List[str], **_kwargs: Any) -> Tuple[int, str]:
        calls.append(list(cmd))
        if cmd[0] == "/fake/uv":
            return 1, "uv failed"
        return 0, "pip ok"

    monkeypatch.setattr(bootstrap, "_run_pip_streaming", _uv_fail_then_pip_ok)
    res = bootstrap.pip_install_with_mirror_fallback(fake_venv_py, ["mcp>=1.30.0"])
    assert res["ok"] is True
    assert res["source"] == "default_or_pip_conf"
    assert healed == [fake_venv_py]
    assert any(c[0] == "/fake/uv" for c in calls)
    assert any(c[:4] == [str(fake_venv_py), "-B", "-m", "pip"] for c in calls)


def test_ensure_runtime_environment_uses_uv_venv_without_system_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    st_root = tmp_path / "state_uv_only"
    venv_dir = st_root / ".venv"
    venv_py = bootstrap.venv_python_path(venv_dir, windowless=False)
    uv_cmds: List[List[str]] = []

    monkeypatch.setattr(bootstrap, "sync_portable_app_src", lambda sr: sr / "app_src")
    monkeypatch.setattr(bootstrap, "find_embedded_python_exe", lambda **_kw: None)
    monkeypatch.setattr(bootstrap, "find_uv_exe", lambda: "/fake/uv")
    monkeypatch.setattr(bootstrap, "find_suitable_python", lambda *_a, **_kw: None)
    monkeypatch.setattr(bootstrap, "find_wheelhouse_dir", lambda: None)
    monkeypatch.setattr(bootstrap, "probe_python_version", lambda cmd, **_kw: (str(cmd[0]), (3, 12, 8)))
    monkeypatch.setattr(
        bootstrap,
        "pip_install_with_mirror_fallback",
        lambda *_a, **_kw: {"ok": True, "source": "uv_default_or_env"},
    )
    monkeypatch.setattr(bootstrap, "_write_venv_src_pth", lambda *_a, **_kw: None)

    def _fake_subproc_run(cmd: List[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        uv_cmds.append(list(cmd))
        venv_py.parent.mkdir(parents=True, exist_ok=True)
        venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_subproc_run)

    res = bootstrap.ensure_runtime_environment(st_root, allow_ambient_passthrough=False)
    assert res["ok"] is True
    assert res["mode"] == "venv_bootstrapped"
    assert res["python_version"] == "3.12.8"
    assert res["pip_source"] == "uv_default_or_env"
    assert uv_cmds and uv_cmds[0][:4] == ["/fake/uv", "venv", "--python", "3.12"]


def test_docs_recommend_uv_and_include_download_urls() -> None:
    doc_paths = (
        "README.md",
        "README_CN.md",
        "README_EN.md",
        "docs/AI_SETUP_GUIDE.md",
        "docs/en/AI_SETUP_GUIDE.md",
        "docs/01_网页版Gemini与手机远程连接教程.md",
        "docs/en/01_web_gemini_and_mobile.md",
    )
    for rel in doc_paths:
        txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "https://docs.astral.sh/uv/getting-started/installation/" in txt, f"{rel} missing uv install guide URL"
        assert "https://github.com/astral-sh/uv/releases" in txt, f"{rel} missing uv releases download URL"
        assert "uv run cosmos-mcp" in txt, f"{rel} missing uv run command"
        assert "Cosmos-MCP-v1.2.2-win64-full.zip" not in txt, f"{rel} contains stale v1.2.2 archive name"
