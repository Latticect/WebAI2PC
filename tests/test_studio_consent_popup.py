"""Tests for Studio popup Allow/Deny OAuth consent approval (retaining 20-char backup password)."""
from __future__ import annotations

from pathlib import Path
import re
import time
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient

from cosmos_mcp.launcher.app import create_standalone_app


def _extract_consent_hidden_fields(html: str) -> tuple[str, str]:
    t_m = re.search(r'name="ticket"\s+value="([^"]+)"', html)
    c_m = re.search(r'name="csrf"\s+value="([^"]+)"', html)
    assert t_m and c_m, "Missing ticket/csrf hidden inputs on /consent page"
    return t_m.group(1), c_m.group(1)


def _start_oauth_consent(client: TestClient, state: str = "st_popup_1") -> tuple[str, str, str]:
    reg = client.post(
        "/register",
        json={
            "client_name": "Gemini Test Client",
            "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert reg.status_code in (200, 201), reg.text
    cid = reg.json()["client_id"]
    auth_r = client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": cid,
            "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
            "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
            "code_challenge_method": "S256",
            "state": state,
        },
        follow_redirects=False,
    )
    assert auth_r.status_code in (302, 303), auth_r.text
    loc = auth_r.headers["location"]
    parsed = urlsplit(loc)
    consent_r = client.get(f"{parsed.path}?{parsed.query}")
    assert consent_r.status_code == 200, consent_r.text
    assert "connect-src 'self'" in (consent_r.headers.get("content-security-policy") or "")
    ticket, csrf = _extract_consent_hidden_fields(consent_r.text)
    return ticket, csrf, consent_r.text


def test_studio_popup_approve_deny_and_backup_password(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    st_dir = tmp_path / "state"
    port = 18610
    app = create_standalone_app(
        workspace=str(ws_dir),
        state_dir=str(st_dir),
        port=port,
        tunnel_mode="local",
    )
    with TestClient(app, base_url=f"http://127.0.0.1:{port}", client=("127.0.0.1", 52100)) as client:
        # 0) Root page has modal & 20-char backup password, without 6-digit dynamic pair code box
        root_html = client.get("/").text
        assert 'id="consent-approval-modal"' in root_html
        assert 'id="conn-pw-box"' in root_html
        assert 'id="dynamic-pair-code-box"' not in root_html
        assert 'id="copy-dynamic-code-btn"' not in root_html

        csrf_m = re.search(r'"csrf_token"\s*:\s*"([^"]+)"', root_html)
        assert csrf_m, "Missing Studio CSRF token in boot JSON"
        studio_csrf = csrf_m.group(1)

        # 1) Start OAuth flow -> /consent page must NOT contain 6-digit pair code or one-click allow button
        ticket, form_csrf, consent_html = _start_oauth_consent(client, state="st_allow_1")
        assert 'id="consent-dynamic-code"' not in consent_html
        assert 'id="pair-code-approve-btn"' not in consent_html
        assert 'id="local-bridge-approve-btn"' not in consent_html
        assert 'id="local-bridge-hero"' not in consent_html
        assert 'class="opts-grid"' not in consent_html
        assert 'id="studio-approval-wait-bar"' in consent_html
        assert 'id="consent-password"' in consent_html

        # Direct POST with removed local_bridge / pair_code modes must be rejected
        lb_reject = client.post(
            "/consent",
            headers={"Accept": "application/json", "Origin": f"http://127.0.0.1:{port}"},
            data={"ticket": ticket, "csrf": form_csrf, "auth_mode": "local_bridge"},
            follow_redirects=False,
        )
        assert lb_reject.status_code == 403
        assert lb_reject.json().get("reason") == "one_click_only_in_studio"

        pair_reject = client.post(
            "/consent",
            headers={"Accept": "application/json", "Origin": f"http://127.0.0.1:{port}"},
            data={"ticket": ticket, "csrf": form_csrf, "auth_mode": "pair_code", "pair_code": "123456"},
            follow_redirects=False,
        )
        assert pair_reject.status_code == 403

        poll_r = client.get("/api/studio/poll")
        assert poll_r.status_code == 200
        pending = poll_r.json()["pending_consents"]
        assert len(pending) == 1
        item = pending[0]
        assert item["client_name"] == "Gemini Test Client"
        assert item["redirect_host"] == "chatgpt.com"
        assert "ticket" not in item and "csrf" not in item
        assert ticket not in str(item) and form_csrf not in str(item)
        ticket_ref = item["ticket_ref"]

        # Status endpoint initially returns pending
        st0 = client.get("/consent/status", params={"ticket": ticket})
        assert st0.status_code == 200 and st0.json() == {"status": "pending"}

        # 2) Decision endpoint rejects missing CSRF and foreign Origin
        bad_dec = client.post(
            "/api/studio/consent/decision",
            json={"ticket_ref": ticket_ref, "decision": "allow"},
        )
        assert bad_dec.status_code == 403

        bad_origin = client.post(
            "/api/studio/consent/decision",
            headers={"X-Studio-Csrf": studio_csrf, "Origin": "https://evil.example"},
            json={"ticket_ref": ticket_ref, "decision": "allow"},
        )
        assert bad_origin.status_code == 403

        # 3) Approve via Studio popup API
        ok_dec = client.post(
            "/api/studio/consent/decision",
            headers={"X-Studio-Csrf": studio_csrf},
            json={
                "ticket_ref": ticket_ref,
                "decision": "allow",
                "grant_scope": "readonly",
                "session_ttl": "2h",
            },
        )
        assert ok_dec.status_code == 200 and ok_dec.json()["ok"] is True
        assert ok_dec.json()["pending_consents"] == []

        st1 = client.get("/consent/status", params={"ticket": ticket})
        assert st1.status_code == 200 and st1.json() == {"status": "approved"}

        # 4) /consent POST completes with auth code without password or 6-digit code
        post_ok = client.post(
            "/consent",
            data={
                "ticket": ticket,
                "csrf": form_csrf,
                "auth_mode": "studio_approval",
                "decision": "approve",
            },
            follow_redirects=False,
        )
        assert post_ok.status_code == 302, post_ok.text
        q_ok = parse_qs(urlsplit(post_ok.headers["location"]).query)
        assert "code" in q_ok and q_ok["state"] == ["st_allow_1"]

        # Expired after consumption
        st_done = client.get("/consent/status", params={"ticket": ticket})
        assert st_done.status_code == 200 and st_done.json() == {"status": "expired"}

        # 5) Deny flow
        ticket2, form_csrf2, _ = _start_oauth_consent(client, state="st_deny_1")
        ref2 = client.get("/api/studio/poll").json()["pending_consents"][0]["ticket_ref"]
        deny_dec = client.post(
            "/api/studio/consent/decision",
            headers={"X-Studio-Csrf": studio_csrf},
            json={"ticket_ref": ref2, "decision": "deny"},
        )
        assert deny_dec.status_code == 200 and deny_dec.json()["ok"] is True
        assert client.get("/consent/status", params={"ticket": ticket2}).json() == {"status": "denied"}

        post_deny = client.post(
            "/consent",
            data={
                "ticket": ticket2,
                "csrf": form_csrf2,
                "auth_mode": "studio_approval",
                "decision": "deny",
            },
            follow_redirects=False,
        )
        assert post_deny.status_code == 302
        q_deny = parse_qs(urlsplit(post_deny.headers["location"]).query)
        assert q_deny["error"] == ["access_denied"] and q_deny["state"] == ["st_deny_1"]
        assert time.time() > 0


def test_studio_consent_decision_requires_login_when_separate_password_set(
    tmp_path: Path, monkeypatch
) -> None:
    ws_dir = tmp_path / "ws_auth"
    ws_dir.mkdir()
    st_dir = tmp_path / "state_auth"
    studio_pw = "ConsentAdminPass#2026"
    monkeypatch.setenv("COSMOS_STUDIO_PASSWORD", studio_pw)
    port = 18611
    app = create_standalone_app(
        workspace=str(ws_dir),
        state_dir=str(st_dir),
        port=port,
        tunnel_mode="local",
    )
    with TestClient(app, base_url=f"http://127.0.0.1:{port}", client=("127.0.0.1", 52101)) as client:
        root_html = client.get("/").text
        csrf_m = re.search(r'"csrf_token"\s*:\s*"([^"]+)"', root_html)
        assert csrf_m
        studio_csrf = csrf_m.group(1)

        ticket, form_csrf, _ = _start_oauth_consent(client, state="st_auth_1")

        # Unauthenticated loopback must be blocked when separate Studio password is set
        poll_locked = client.get("/api/studio/poll")
        assert poll_locked.status_code == 403 and poll_locked.json().get("locked") is True

        dec_locked = client.post(
            "/api/studio/consent/decision",
            headers={"X-Studio-Csrf": studio_csrf, "Origin": f"http://127.0.0.1:{port}"},
            json={"ticket_ref": "0" * 24, "decision": "allow"},
        )
        assert dec_locked.status_code == 403 and dec_locked.json().get("locked") is True

        # Unlock with separate Studio password -> now poll & decision succeed
        unlock_r = client.post(
            "/api/studio/unlock",
            headers={"X-Studio-Csrf": studio_csrf, "Origin": f"http://127.0.0.1:{port}"},
            json={"password": studio_pw},
        )
        assert unlock_r.status_code == 200 and unlock_r.json()["ok"] is True

        poll_ok = client.get("/api/studio/poll")
        assert poll_ok.status_code == 200
        ticket_ref = poll_ok.json()["pending_consents"][0]["ticket_ref"]

        dec_ok = client.post(
            "/api/studio/consent/decision",
            headers={"X-Studio-Csrf": studio_csrf, "Origin": f"http://127.0.0.1:{port}"},
            json={"ticket_ref": ticket_ref, "decision": "allow"},
        )
        assert dec_ok.status_code == 200 and dec_ok.json()["ok"] is True

        post_ok = client.post(
            "/consent",
            data={
                "ticket": ticket,
                "csrf": form_csrf,
                "auth_mode": "studio_approval",
                "decision": "approve",
            },
            follow_redirects=False,
        )
        assert post_ok.status_code == 302
        q_ok = parse_qs(urlsplit(post_ok.headers["location"]).query)
        assert "code" in q_ok and q_ok["state"] == ["st_auth_1"]
