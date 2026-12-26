"""Tests for the Python-backed interactive `panel` subcommand and GitHub overwrite updater."""
from __future__ import annotations

import argparse
import io
from pathlib import Path
import subprocess
import sys
import urllib.request
import zipfile

import pytest

from cosmos_mcp.launcher import cli


class _FakeUrlopenResp:
    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self) -> "_FakeUrlopenResp":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False


def _build_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_update_install_dir_from_github_zip_preserves_runtime_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_dir = tmp_path / "app"
    install_dir.mkdir()
    (install_dir / "README.md").write_text("old", encoding="utf-8")
    (install_dir / "python-embed").mkdir()
    (install_dir / "python-embed" / "keep.txt").write_text("keep-embed", encoding="utf-8")
    (install_dir / ".venv").mkdir()
    (install_dir / ".venv" / "keep.txt").write_text("keep-venv", encoding="utf-8")

    payload = _build_zip(
        {
            "WebAI2PC-main/README.md": b"new-readme",
            "WebAI2PC-main/src/cosmos_mcp/hello.py": b"VAL = 1\n",
            "WebAI2PC-main/python-embed/keep.txt": b"overwritten",
            "WebAI2PC-main/.venv/keep.txt": b"overwritten",
        }
    )
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: _FakeUrlopenResp(payload))

    res = cli.update_install_dir_from_github(install_dir, repo="Latticect/WebAI2PC", branch="main")
    assert res["ok"] is True
    assert res["method"] == "zip"
    assert res["copied"] == 2
    assert (install_dir / "README.md").read_text(encoding="utf-8") == "new-readme"
    assert (install_dir / "src" / "cosmos_mcp" / "hello.py").read_text(encoding="utf-8") == "VAL = 1\n"
    assert (install_dir / "python-embed" / "keep.txt").read_text(encoding="utf-8") == "keep-embed"
    assert (install_dir / ".venv" / "keep.txt").read_text(encoding="utf-8") == "keep-venv"


def test_update_install_dir_from_github_rejects_path_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_dir = tmp_path / "app_bad"
    install_dir.mkdir()
    payload = _build_zip({"WebAI2PC-main/../../escape.txt": b"boom"})
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: _FakeUrlopenResp(payload))

    res = cli.update_install_dir_from_github(install_dir, repo="Latticect/WebAI2PC", branch="main")
    assert res["ok"] is False
    assert "不安全" in str(res.get("error") or "")
    assert not (tmp_path / "escape.txt").exists()


def _make_panel_args(state_dir: Path) -> argparse.Namespace:
    return argparse.Namespace(
        subcommand="panel",
        state_dir=str(state_dir),
        prefix="pc",
        port=0,
        json=False,
        no_browser=True,
        open_browser=False,
    )


def test_cmd_panel_non_interactive_exits_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COSMOS_NO_MENU", "1")
    monkeypatch.setattr(cli, "_cmd_setup_or_start", lambda args, is_setup=False: 0)
    assert cli._cmd_panel(_make_panel_args(tmp_path / "st")) == 0


def test_cmd_panel_interactive_choices_and_eof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("COSMOS_NO_MENU", raising=False)
    monkeypatch.delenv("COSMOS_NO_PAUSE", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "_cmd_setup_or_start", lambda args, is_setup=False: 0)

    calls: list[list[str]] = []

    def _fake_run(cmd: list[str], check: bool = False) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", _fake_run)

    inputs = iter(["3", "2", "0"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))
    assert cli._cmd_panel(_make_panel_args(tmp_path / "st")) == 0
    assert calls[0][-1] == "status"
    assert calls[1][-1] == "stop"

    # EOF must exit cleanly without looping
    def _raise_eof(_prompt: str = "") -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", _raise_eof)
    assert cli._cmd_panel(_make_panel_args(tmp_path / "st")) == 0
    assert "已退出管理面板" in capsys.readouterr().out
