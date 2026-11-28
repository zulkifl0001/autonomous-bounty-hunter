"""Unit tests for Docker sandbox hardening and offline daemon handling."""

from pathlib import Path
from unittest.mock import patch

import pytest

from bounty_hunter.config import load_settings
from bounty_hunter.sandbox.runner import DockerSandbox


def _sandbox(tmp_path: Path) -> DockerSandbox:
    settings = load_settings(Path(__file__).resolve().parents[1])
    return DockerSandbox(settings=settings)


def test_build_docker_run_cmd_enforces_hardening_and_offline_tests(tmp_path: Path) -> None:
    sb = _sandbox(tmp_path)
    cmd = sb.build_docker_run_cmd(
        image="bounty-sandbox-python:latest",
        workdir=tmp_path,
        command="pytest -q",
        network_enabled=False,
    )
    assert cmd[:4] == ["docker", "run", "--rm", "--cap-drop=ALL"]
    assert "--security-opt=no-new-privileges:true" in cmd
    assert "--network=none" in cmd
    assert "--memory=4g" in cmd
    assert "--cpus=2" in cmd
    assert "--pids-limit=256" in cmd
    assert "CI=true" in cmd
    assert "HOME=/tmp" in cmd
    assert any(part.endswith(":/workspace:rw") for part in cmd)


def test_build_docker_run_cmd_allows_network_when_explicitly_enabled(tmp_path: Path) -> None:
    sb = _sandbox(tmp_path)
    cmd = sb.build_docker_run_cmd(
        image="bounty-sandbox-node:latest",
        workdir=tmp_path,
        command="npm ci",
        network_enabled=True,
    )
    assert "--network=none" not in cmd


def test_build_docker_run_cmd_blocks_secret_env_vars(tmp_path: Path) -> None:
    sb = _sandbox(tmp_path)
    with pytest.raises(ValueError, match="Refusing to pass sensitive"):
        sb.build_docker_run_cmd(
            image="bounty-sandbox-python:latest",
            workdir=tmp_path,
            command="env",
            extra_env={"GITHUB_TOKEN": "ghp_secret123"},
        )


def test_sanitized_host_env_strips_tokens(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")
    monkeypatch.setenv("GITHUB_PERSONAL_ACCESS_TOKEN", "ghp_mcp")
    monkeypatch.setenv("SAFE_VAR", "ok")
    clean = DockerSandbox.sanitized_host_env()
    assert "GITHUB_TOKEN" not in clean
    assert "GITHUB_PERSONAL_ACCESS_TOKEN" not in clean
    assert clean.get("SAFE_VAR") == "ok"


def test_check_docker_handles_daemon_offline_gracefully(tmp_path: Path) -> None:
    sb = _sandbox(tmp_path)

    class FakeProc:
        def __init__(self, code: int, out: str = "", err: str = "") -> None:
            self.returncode = code
            self.stdout = out
            self.stderr = err

    with patch("shutil.which", return_value="docker"), patch(
        "subprocess.run",
        side_effect=[
            FakeProc(0, out="Docker version 28.0.0"),
            FakeProc(1, err="error during connect: pipe/dockerDesktopLinuxEngine missing"),
        ],
    ):
        status = sb.check_docker()

    assert status["installed"] is True
    assert status["daemon_running"] is False
    assert "Docker Desktop" in status["hint"]
    assert all(status["dockerfiles"].values())


def test_build_docker_run_cmd_supports_safe_named_volumes_and_rejects_host_paths(tmp_path: Path) -> None:
    sb = _sandbox(tmp_path)
    cmd = sb.build_docker_run_cmd(
        image="bounty-sandbox-node:latest",
        workdir=tmp_path,
        command="npm test",
        named_volumes={"bounty_dukapay_backend_nm": "/workspace/backend/node_modules"},
    )
    assert "bounty_dukapay_backend_nm:/workspace/backend/node_modules:rw" in cmd

    for bad_vol, bad_target in [
        (r"C:\Users\zulkifl", "/workspace/backend/node_modules"),
        ("/etc", "/workspace/backend/node_modules"),
        ("bad..vol", "/workspace/backend/node_modules"),
        ("valid_vol", "/etc/passwd"),
        ("valid_vol", "/workspace/../etc"),
    ]:
        with pytest.raises(ValueError, match="Unsafe"):
            sb.build_docker_run_cmd(
                image="bounty-sandbox-node:latest",
                workdir=tmp_path,
                command="ls",
                named_volumes={bad_vol: bad_target},
            )
