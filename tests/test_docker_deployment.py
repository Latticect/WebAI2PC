"""Contract tests for full-project Docker & Docker Compose deployment and daemon `--host` binding."""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

from cosmos_mcp.launcher.daemon import StandaloneSupervisorLoop, _normalize_bind_host

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_daemon_bind_host_validation_and_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COSMOS_BIND_HOST", raising=False)
    assert _normalize_bind_host("") == "127.0.0.1"
    assert _normalize_bind_host("127.0.0.1") == "127.0.0.1"
    assert _normalize_bind_host("localhost") == "127.0.0.1"
    assert _normalize_bind_host("0.0.0.0") == "0.0.0.0"

    with pytest.raises(ValueError):
        _normalize_bind_host("192.168.1.5")

    sup_default = StandaloneSupervisorLoop(
        state_root=tmp_path / "st_default",
        runtime_python=sys.executable,
        port=18910,
        no_tray=True,
        enforce_singleton=False,
    )
    assert sup_default.host == "127.0.0.1"

    sup_all = StandaloneSupervisorLoop(
        state_root=tmp_path / "st_all",
        runtime_python=sys.executable,
        host="0.0.0.0",
        port=18911,
        no_tray=True,
        enforce_singleton=False,
    )
    assert sup_all.host == "0.0.0.0"


def test_docker_deployment_files_security_baseline() -> None:
    required = (
        "Dockerfile",
        ".dockerignore",
        "docker-compose.yml",
        ".env.example",
        "docker/entrypoint.sh",
        "docker/Caddyfile",
    )
    for rel in required:
        fp = REPO_ROOT / rel
        assert fp.is_file(), f"Missing Docker deployment file: {rel}"

    entrypoint_bytes = (REPO_ROOT / "docker/entrypoint.sh").read_bytes()
    assert b"\r" not in entrypoint_bytes, "docker/entrypoint.sh must use LF line endings"
    entrypoint_txt = entrypoint_bytes.decode("utf-8")
    assert "exec \"$@\"" in entrypoint_txt
    assert "cosmos_mcp.launcher.daemon" in entrypoint_txt
    assert "/home/cosmos" in entrypoint_txt

    dockerfile_txt = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "USER 1000:1000" in dockerfile_txt
    assert "HEALTHCHECK" in dockerfile_txt
    assert "/healthz" in dockerfile_txt
    assert "/home/cosmos" in dockerfile_txt
    assert "openssh-client" in dockerfile_txt
    assert "git" in dockerfile_txt
    assert "ripgrep" in dockerfile_txt

    compose_txt = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"127.0.0.1:${COSMOS_PORT:-8096}:8096"' in compose_txt
    assert '"cosmos_home:/home/cosmos"' in compose_txt
    assert "cosmos_home:" in compose_txt
    assert 'COSMOS_ANNOTATION_MODE: "${COSMOS_ANNOTATION_MODE:-strict}"' in compose_txt
    assert "no-new-privileges:true" in compose_txt
    assert '- "ALL"' in compose_txt
    assert "init: true" in compose_txt
    assert 'profiles: ["caddy"]' in compose_txt
    assert 'profiles: ["cloudflared"]' in compose_txt

    env_example_txt = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "COSMOS_ANNOTATION_MODE=strict" in env_example_txt

    caddy_txt = (REPO_ROOT / "docker/Caddyfile").read_text(encoding="utf-8")
    assert "/studio/*" in caddy_txt
    assert "/local-admin/*" in caddy_txt
    assert "403" in caddy_txt
    assert "flush_interval -1" in caddy_txt
