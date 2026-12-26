"""Tests verifying Studio login password (`COSMOS_STUDIO_PASSWORD` / `studio_auth.json`) is separate from the 20-char OAuth backup password."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import secrets

import pytest
from starlette.testclient import TestClient

from cosmos_mcp.launcher.app import create_standalone_app


def _hash_pw(pw: str) -> tuple[str, str]:
    salt_b = secrets.token_bytes(16)
    return hashlib.scrypt(pw.encode("utf-8"), salt=salt_b, n=16384, r=8, p=1).hex(), salt_b.hex()


def _extract_csrf(html: str) -> str:
    m = re.search(r'"csrf_token"\s*:\s*"([^"]+)"', html)
    assert m, "Missing csrf_token in Studio boot JSON"
    return m.group(1)


def test_studio_env_password_is_strictly_separated_from_oauth_backup_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    st_dir = tmp_path / "state"
    studio_pw = "MySeparateStudioPass!2026"
    monkeypatch.setenv("COSMOS_STUDIO_PASSWORD", studio_pw)

    port = 18620
    app = create_standalone_app(
        workspace=str(ws_dir),
        state_dir=str(st_dir),
        port=port,
        tunnel_mode="local",
    )
    provider = app.state.provider
    # Read the generated 20-char OAuth backup password
    from cosmos_mcp.studio.routes import _extract_saved_connection_password
    backup_pw = _extract_saved_connection_password(st_dir, "pc")
    assert backup_pw and backup_pw != studio_pw

    # OAuth owner auth still accepts backup password and rejects Studio password
    assert provider.authenticate_owner(backup_pw) is True
    assert provider.authenticate_owner(studio_pw) is False

    with TestClient(app, base_url=f"http://127.0.0.1:{port}", client=("127.0.0.1", 52200)) as client:
        csrf = _extract_csrf(client.get("/").text)

        # Studio unlock rejects 20-char backup password
        r_bad = client.post(
            "/api/studio/unlock",
            headers={"X-Studio-Csrf": csrf},
            json={"password": backup_pw},
        )
        assert r_bad.status_code == 403, r_bad.text

        # Studio unlock accepts separate COSMOS_STUDIO_PASSWORD
        r_ok = client.post(
            "/api/studio/unlock",
            headers={"X-Studio-Csrf": csrf},
            json={"password": studio_pw},
        )
        assert r_ok.status_code == 200 and r_ok.json()["ok"] is True


def test_studio_auth_json_hash_and_docker_env_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("COSMOS_STUDIO_PASSWORD", raising=False)
    ws_dir = tmp_path / "ws2"
    ws_dir.mkdir()
    st_dir = tmp_path / "state2"
    (st_dir / "secrets").mkdir(parents=True)
    custom_pw = "HashOnlyStudioPass#99"
    p_hash, p_salt = _hash_pw(custom_pw)
    (st_dir / "secrets" / "studio_auth.json").write_text(
        json.dumps({"password_hash": p_hash, "salt": p_salt}),
        encoding="utf-8",
    )

    port = 18621
    app = create_standalone_app(
        workspace=str(ws_dir),
        state_dir=str(st_dir),
        port=port,
        tunnel_mode="local",
    )
    with TestClient(app, base_url=f"http://127.0.0.1:{port}", client=("127.0.0.1", 52201)) as client:
        csrf = _extract_csrf(client.get("/").text)
        r_ok = client.post(
            "/api/studio/unlock",
            headers={"X-Studio-Csrf": csrf},
            json={"password": custom_pw},
        )
        assert r_ok.status_code == 200 and r_ok.json()["ok"] is True

    repo_root = Path(__file__).resolve().parents[1]
    assert "COSMOS_STUDIO_PASSWORD=" in (repo_root / ".env.example").read_text(encoding="utf-8")
    assert 'COSMOS_STUDIO_PASSWORD: "${COSMOS_STUDIO_PASSWORD:-}"' in (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
