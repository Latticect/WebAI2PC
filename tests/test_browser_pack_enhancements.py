"""Unit and live E2E tests for Phase 3.2 `browser_use` enhancements."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

import pytest

from cosmos_mcp.core.guard import WorkspaceGuard
from cosmos_mcp.core.net_power import ERR_SSRF_BLOCKED
from cosmos_mcp.core.proc import win32_no_window_flags
from cosmos_mcp.packs.browser import (
    BROWSER_USE_ACTIONS,
    BrowserPackPlugin,
    _normalize_pw_key,
    _parse_and_validate_attach_cdp_target,
    _parse_cdp_key_chord,
    find_system_chromium_binary,
)


def _make_plugin(tmp_path: Path, *, backend: str = "cdp", mcp_port: int = 18096, allow_loopback_dev: bool = True):
    ws = tmp_path / "ws"
    state_dir = tmp_path / "state"
    ws.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    guard = WorkspaceGuard(
        workspace_roots=[ws],
        restrict_to_workspace=True,
        state_root=state_dir,
        tool_prefix="pc",
    )
    plugin = BrowserPackPlugin(
        guard=guard,
        state_root=state_dir,
        mcp_port=mcp_port,
        backend=backend,
        allow_loopback_dev=allow_loopback_dev,
    )
    return ws, state_dir, guard, plugin


_TEST_HTML = """<!doctype html>
<html>
<head><meta charset="utf-8"><title>Browser Enhancements Test</title></head>
<body>
  <input id="up" type="file" style="display:none" />
  <input id="key-box" type="text" />
  <div id="key-out"></div>
  <div id="dlg-out"></div>
  <button id="btn-alert" onclick="alert('hi alert'); document.getElementById('dlg-out').textContent='alert-done';">Alert</button>
  <button id="btn-confirm" onclick="document.getElementById('dlg-out').textContent = confirm('ok?') ? 'confirmed' : 'dismissed';">Confirm</button>
  <button id="btn-prompt" onclick="document.getElementById('dlg-out').textContent = String(prompt('name?'));">Prompt</button>
  <button id="btn-log" onclick="console.error('err token sk-1234567890abcdef1234567890abcdef'); setTimeout(() => { throw new Error('boom pageerror'); }, 10);">Log</button>
  <button id="btn-net" onclick="fetch('/api/ok'); fetch('/api/missing');">Net</button>
  <script>
    document.getElementById('key-box').addEventListener('keydown', (e) => {
      document.getElementById('key-out').textContent = e.key + (e.ctrlKey ? '+ctrl' : '');
    });
  </script>
</body>
</html>
"""


class _TestHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:
        if self.path == "/":
            body = _TEST_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/ok":
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/missing":
            body = b'{"ok":false}'
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()


def test_parse_cdp_key_chord() -> None:
    enter = _parse_cdp_key_chord("Enter")
    assert enter["key"] == "Enter"
    assert enter["modifiers"] == 0
    assert enter["text"] == "\r"

    esc = _parse_cdp_key_chord("Escape")
    assert esc["key"] == "Escape"
    assert esc["text"] == ""

    ctrl_a = _parse_cdp_key_chord("Control+a")
    assert ctrl_a["key"] == "a"
    assert ctrl_a["modifiers"] == 2
    assert ctrl_a["text"] == ""

    shift_tab = _parse_cdp_key_chord("Shift+Tab")
    assert shift_tab["key"] == "Tab"
    assert shift_tab["modifiers"] == 8

    down = _parse_cdp_key_chord("ArrowDown")
    assert down["windowsVirtualKeyCode"] == 40

    ch = _parse_cdp_key_chord("x")
    assert ch["key"] == "x"
    assert ch["text"] == "x"

    plus = _parse_cdp_key_chord("+")
    assert plus["key"] == "+"
    assert plus["modifiers"] == 0

    ctrl_plus = _parse_cdp_key_chord("Control++")
    assert ctrl_plus["key"] == "+"
    assert ctrl_plus["modifiers"] == 2

    assert _normalize_pw_key("Ctrl+a") == "Control+a"
    assert _normalize_pw_key("Esc") == "Escape"
    assert _normalize_pw_key("Cmd+Shift+k") == "Meta+Shift+k"

    with pytest.raises(ValueError):
        _parse_cdp_key_chord("")


def test_attach_cdp_target_validation_blocks_non_loopback_and_mcp_port_and_disabled_loopback() -> None:
    p, err = _parse_and_validate_attach_cdp_target(
        9222, "", mcp_port=8096, blocked_local_ports=(9999,), allow_loopback_dev=True
    )
    assert p == 9222 and err is None

    p2, err2 = _parse_and_validate_attach_cdp_target(
        0, "http://localhost:9333", mcp_port=8096, blocked_local_ports=(), allow_loopback_dev=True
    )
    assert p2 == 9333 and err2 is None

    for bad_url in ("http://example.com:9222", "http://192.168.1.10:9222", "file:///etc/passwd"):
        bp, berr = _parse_and_validate_attach_cdp_target(
            0, bad_url, mcp_port=8096, blocked_local_ports=(), allow_loopback_dev=True
        )
        assert bp is None and berr is not None and ERR_SSRF_BLOCKED in berr

    mp, merr = _parse_and_validate_attach_cdp_target(
        8096, "", mcp_port=8096, blocked_local_ports=(), allow_loopback_dev=True
    )
    assert mp is None and merr is not None and ERR_SSRF_BLOCKED in merr

    blk, berr2 = _parse_and_validate_attach_cdp_target(
        9999, "", mcp_port=8096, blocked_local_ports=(9999,), allow_loopback_dev=True
    )
    assert blk is None and berr2 is not None and ERR_SSRF_BLOCKED in berr2

    dis, derr = _parse_and_validate_attach_cdp_target(
        9222, "", mcp_port=8096, blocked_local_ports=(), allow_loopback_dev=False
    )
    assert dis is None and derr is not None and ERR_SSRF_BLOCKED in derr


def test_upload_file_blocks_outside_workspace_and_protected_env(tmp_path: Path) -> None:
    import os

    ws, state_dir, _, plugin = _make_plugin(tmp_path)
    outside = tmp_path / "secret.txt"
    outside.write_text("outside", encoding="utf-8")
    env_file = ws / ".env"
    env_file.write_text("API_KEY=secret\n", encoding="utf-8")
    state_file = state_dir / "random.txt"
    state_file.write_text("state", encoding="utf-8")

    res_out = plugin.browser_use(action="upload_file", selector="#up", file_paths=[str(outside)])
    assert res_out["ok"] is False
    assert res_out.get("blocked_by_guardrail") is True

    res_env = plugin.browser_use(action="upload_file", selector="#up", file_paths=[str(env_file)])
    assert res_env["ok"] is False
    assert res_env.get("blocked_by_guardrail") is True

    res_state = plugin.browser_use(action="upload_file", selector="#up", file_paths=[str(state_file)])
    assert res_state["ok"] is False
    assert res_state.get("blocked_by_guardrail") is True

    sym = ws / "innocent.txt"
    try:
        os.symlink(env_file, sym)
    except OSError:
        sym = None
    if sym is not None:
        res_sym = plugin.browser_use(action="upload_file", selector="#up", file_paths=[str(sym)])
        assert res_sym["ok"] is False
        assert res_sym.get("blocked_by_guardrail") is True


def test_browser_use_actions_list_contains_enhancements() -> None:
    for act in ("upload_file", "press_key", "dialog", "console_logs", "network_requests", "attach_cdp"):
        assert act in BROWSER_USE_ACTIONS


@pytest.mark.skipif(find_system_chromium_binary() is None, reason="No system Chromium/Edge/Chrome found")
def test_live_browser_enhancements_e2e(tmp_path: Path) -> None:
    ws, _, guard, plugin = _make_plugin(tmp_path, backend="cdp")
    guard.redact_project_secrets = True
    upload_f = ws / "sample_upload.txt"
    upload_f.write_text("hello upload", encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TestHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base_url = f"http://127.0.0.1:{port}"
    try:
        opened = plugin.browser_use(action="open", url=f"{base_url}/", wait_ms=150)
        assert opened["ok"] is True

        # 1) upload_file on hidden <input type="file">
        up = plugin.browser_use(action="upload_file", selector="#up", file_paths=[str(upload_f)])
        assert up["ok"] is True
        assert up["file_count"] == 1
        assert up["uploaded_files"] == ["sample_upload.txt"]
        fname_eval = plugin.browser_use(
            action="evaluate",
            script="() => document.getElementById('up').files[0]?.name || ''",
        )
        assert fname_eval["result"] == "sample_upload.txt"

        # 2) press_key
        pk = plugin.browser_use(action="press_key", selector="#key-box", key="Enter")
        assert pk["ok"] is True
        k_out = plugin.browser_use(action="evaluate", script="() => document.getElementById('key-out').textContent")
        assert k_out["result"] == "Enter"

        # 3) dialog: alert auto-dismiss (no hang) + pre-armed prompt accept
        plugin.browser_use(action="click", selector="#btn-alert", wait_ms=100)
        dlg_after_alert = plugin.browser_use(action="evaluate", script="() => document.getElementById('dlg-out').textContent")
        assert dlg_after_alert["result"] == "alert-done"

        arm = plugin.browser_use(action="dialog", dialog_action="accept", prompt_text="cosmos")
        assert arm["ok"] is True
        assert arm["next_dialog_rule"]["accept"] is True
        plugin.browser_use(action="click", selector="#btn-prompt", wait_ms=100)
        dlg_after_prompt = plugin.browser_use(action="evaluate", script="() => document.getElementById('dlg-out').textContent")
        assert dlg_after_prompt["result"] == "cosmos"
        dlg_hist = plugin.browser_use(action="dialog", dialog_action="status")
        assert dlg_hist["ok"] is True
        assert any(d["type"] == "prompt" and d["action"] == "accept" for d in dlg_hist["dialogs"])

        # 4) console_logs (error + pageerror + filter + clear)
        plugin.browser_use(action="click", selector="#btn-log", wait_ms=250)
        logs_err = plugin.browser_use(action="console_logs", level="error")
        assert logs_err["ok"] is True
        assert logs_err["returned_count"] >= 1
        assert all("sk-1234567890abcdef1234567890abcdef" not in str(l.get("text") or "") for l in logs_err["logs"])
        logs_all = plugin.browser_use(action="console_logs", clear=True)
        assert any(l["level"] == "pageerror" for l in logs_all["logs"])
        logs_empty = plugin.browser_use(action="console_logs")
        assert logs_empty["total_count"] == 0

        # 5) network_requests (200 + 404 + status_min=400 + no headers)
        plugin.browser_use(action="click", selector="#btn-net", wait_ms=250)
        net_404 = plugin.browser_use(action="network_requests", status_min=400)
        assert net_404["ok"] is True
        assert any("/api/missing" in r["url"] and r["status"] == 404 for r in net_404["requests"])
        assert all("/api/ok" not in r["url"] for r in net_404["requests"])
        for req in net_404["requests"]:
            assert "headers" not in req
            assert "cookie" not in req
    finally:
        plugin.browser_use(action="close")
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(find_system_chromium_binary() is None, reason="No system Chromium/Edge/Chrome found")
def test_attach_cdp_non_destructive_detach(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import cosmos_mcp.packs.browser as browser_mod

    browser_exe = find_system_chromium_binary()
    assert browser_exe is not None
    ext_prof = tmp_path / "ext_profile"
    ext_prof.mkdir(parents=True, exist_ok=True)
    stderr_log = tmp_path / "ext_cdp.log"
    fp = stderr_log.open("wb")
    argv = [
        browser_exe,
        "--headless=new",
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=0",
        f"--user-data-dir={ext_prof}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-gpu",
        "--mute-audio",
        "about:blank",
    ]
    if sys.platform.startswith("linux"):
        argv.append("--no-sandbox")
    popen_kw = {}
    if sys.platform == "win32":
        popen_kw["creationflags"] = win32_no_window_flags()
    ext_proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=fp,
        **popen_kw,
    )
    _, _, _, plugin = _make_plugin(tmp_path, backend="cdp")
    try:
        ext_port = 0
        deadline = time.monotonic() + 15.0
        dt_file = ext_prof / "DevToolsActivePort"
        ws_re = re.compile(r"DevTools listening on ws://127\.0\.0\.1:(\d+)", re.IGNORECASE)
        while time.monotonic() < deadline and ext_port <= 0:
            if dt_file.is_file():
                lines = dt_file.read_text(encoding="utf-8", errors="replace").splitlines()
                if lines and lines[0].strip().isdigit():
                    ext_port = int(lines[0].strip())
                    break
            if stderr_log.is_file():
                m = ws_re.search(stderr_log.read_text(encoding="utf-8", errors="replace"))
                if m:
                    ext_port = int(m.group(1))
                    break
            time.sleep(0.1)
        assert ext_port > 0, "External Chromium CDP port did not start in time"

        att = plugin.browser_use(action="attach_cdp", cdp_port=ext_port)
        assert att["ok"] is True
        assert att["attached"] is True
        assert att["owns_process"] is False
        assert att["backend"] == "cdp_attach"

        monkeypatch.setattr(browser_mod, "find_system_chromium_binary", lambda: None)
        snap = plugin.browser_use(action="snapshot")
        assert snap["ok"] is True

        closed = plugin.browser_use(action="close")
        assert closed["ok"] is True
        assert closed["detached"] is True

        time.sleep(0.3)
        assert ext_proc.poll() is None, "External browser process must stay alive after detach"
    finally:
        plugin.browser_use(action="close")
        if ext_proc.poll() is None:
            ext_proc.terminate()
            try:
                ext_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                ext_proc.kill()
        fp.close()
