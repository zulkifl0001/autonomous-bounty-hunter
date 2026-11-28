"""Ephemeral Docker sandbox runner with strict host, secret, and network isolation."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

from bounty_hunter.config import Settings, load_settings

PROFILE_DOCKERFILES: dict[str, str] = {
    "node": "Dockerfile.node",
    "python": "Dockerfile.python",
    "go": "Dockerfile.go",
    "rust": "Dockerfile.rust",
    "web3": "Dockerfile.web3",
}

FORBIDDEN_SECRET_PATTERN = re.compile(
    r"(?:GITHUB.*TOKEN|GH_TOKEN|API_KEY|SECRET|PASSWORD|PRIVATE_KEY|STRIPE)",
    re.IGNORECASE,
)
SAFE_VOLUME_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,63}$")


class DockerSandbox:
    """Runs untrusted third-party repository cloning, installs, and tests inside Docker."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or load_settings()

    @staticmethod
    def safe_bounty_dir_name(bounty_id: str) -> str:
        return re.sub(r"[^A-Za-z0-9_.-]+", "_", bounty_id).strip("_") or "bounty"

    def image_name(self, profile: str) -> str:
        if profile not in PROFILE_DOCKERFILES:
            raise ValueError(f"Unsupported sandbox profile: {profile}")
        return f"bounty-sandbox-{profile}:latest"

    def dockerfile_path(self, profile: str) -> Path:
        if profile not in PROFILE_DOCKERFILES:
            raise ValueError(f"Unsupported sandbox profile: {profile}")
        return self.settings.sandbox_images_dir / PROFILE_DOCKERFILES[profile]

    def check_docker(self) -> dict[str, Any]:
        """Inspect Docker binary, daemon availability, and sandbox Dockerfiles without raising."""
        docker_bin = shutil.which("docker")
        dockerfiles = {
            profile: self.dockerfile_path(profile).exists()
            for profile in PROFILE_DOCKERFILES
        }

        if not docker_bin:
            return {
                "installed": False,
                "daemon_running": False,
                "version": None,
                "server_version": None,
                "dockerfiles": dockerfiles,
                "error": "Docker binary not found in PATH.",
                "hint": "Install Docker Desktop and restart your shell.",
            }

        version = None
        try:
            ver_proc = subprocess.run(
                [docker_bin, "--version"],
                capture_output=True,
                text=True,
                timeout=8,
                encoding="utf-8",
                errors="replace",
            )
            if ver_proc.returncode == 0:
                version = ver_proc.stdout.strip()
        except Exception as exc:
            return {
                "installed": True,
                "daemon_running": False,
                "version": None,
                "server_version": None,
                "dockerfiles": dockerfiles,
                "error": str(exc),
                "hint": "Start Docker Desktop before building or running sandboxes.",
            }

        try:
            info_proc = subprocess.run(
                [docker_bin, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=8,
                encoding="utf-8",
                errors="replace",
            )
            if info_proc.returncode == 0:
                return {
                    "installed": True,
                    "daemon_running": True,
                    "version": version,
                    "server_version": info_proc.stdout.strip(),
                    "dockerfiles": dockerfiles,
                    "error": None,
                    "hint": "Docker daemon is ready.",
                }
            err_msg = (info_proc.stderr or info_proc.stdout or "Docker daemon unreachable").strip()
            return {
                "installed": True,
                "daemon_running": False,
                "version": version,
                "server_version": None,
                "dockerfiles": dockerfiles,
                "error": err_msg.splitlines()[0],
                "hint": "Start Docker Desktop on Windows to enable sandboxed builds and tests.",
            }
        except Exception as exc:
            return {
                "installed": True,
                "daemon_running": False,
                "version": version,
                "server_version": None,
                "dockerfiles": dockerfiles,
                "error": str(exc),
                "hint": "Start Docker Desktop on Windows to enable sandboxed builds and tests.",
            }

    @staticmethod
    def sanitized_host_env() -> dict[str, str]:
        """Strip credentials from subprocess env so host tokens are never exposed."""
        return {
            k: v
            for k, v in os.environ.items()
            if not FORBIDDEN_SECRET_PATTERN.search(k)
        }

    @staticmethod
    def validate_named_volume(volume_name: str, container_path: str | None = None) -> None:
        if not SAFE_VOLUME_NAME_RE.match(volume_name) or ".." in volume_name:
            raise ValueError(f"Unsafe Docker volume name rejected: {volume_name!r}")
        if container_path is not None:
            if (
                not container_path.startswith("/workspace/")
                or ".." in container_path
                or ":" in container_path
            ):
                raise ValueError(f"Unsafe container mount path rejected: {container_path!r}")

    def build_docker_run_cmd(
        self,
        image: str,
        workdir: Path | str,
        command: str,
        network_enabled: bool = False,
        extra_env: dict[str, str] | None = None,
        named_volumes: dict[str, str] | None = None,
    ) -> list[str]:
        """Construct a hardened ephemeral docker run command."""
        abs_workdir = Path(workdir).resolve()
        cmd = [
            "docker",
            "run",
            "--rm",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            f"--memory={self.settings.sandbox.memory_limit}",
            f"--cpus={self.settings.sandbox.cpu_limit}",
            f"--pids-limit={self.settings.sandbox.pids_limit}",
            "-e",
            "CI=true",
            "-e",
            "HOME=/tmp",
        ]

        if not network_enabled:
            cmd.append("--network=none")

        for key, value in (extra_env or {}).items():
            if FORBIDDEN_SECRET_PATTERN.search(key):
                raise ValueError(f"Refusing to pass sensitive environment variable into sandbox: {key}")
            cmd.extend(["-e", f"{key}={value}"])

        cmd.extend(["-v", f"{abs_workdir}:/workspace:rw"])

        for vol_name, container_path in (named_volumes or {}).items():
            self.validate_named_volume(vol_name, container_path)
            cmd.extend(["-v", f"{vol_name}:{container_path}:rw"])

        cmd.extend(
            [
                "-w",
                "/workspace",
                image,
                "sh",
                "-lc",
                command,
            ]
        )
        return cmd

    def prepare_named_volume(
        self, volume_name: str, profile: str
    ) -> subprocess.CompletedProcess[str]:
        """Initialize an empty Docker named volume owned by the non-root sandbox user."""
        self.validate_named_volume(volume_name)
        return subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network=none",
                "--user",
                "root",
                "-v",
                f"{volume_name}:/vol:rw",
                self.image_name(profile),
                "sh",
                "-lc",
                "chown sandbox:sandbox /vol",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env=self.sanitized_host_env(),
            encoding="utf-8",
            errors="replace",
        )

    def remove_named_volume(self, volume_name: str) -> None:
        """Delete a temporary Docker named volume cleanly."""
        self.validate_named_volume(volume_name)
        subprocess.run(
            ["docker", "volume", "rm", "-f", volume_name],
            capture_output=True,
            text=True,
            timeout=30,
            env=self.sanitized_host_env(),
            encoding="utf-8",
            errors="replace",
        )

    def prepare_workdir(self, bounty_id: str) -> Path:
        safe_name = self.safe_bounty_dir_name(bounty_id)
        repo_dir = self.settings.sandbox_runs_dir / safe_name / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        return repo_dir

    def cleanup_workdir(self, bounty_id: str) -> None:
        safe_name = self.safe_bounty_dir_name(bounty_id)
        target = self.settings.sandbox_runs_dir / safe_name
        if target.exists():
            def _handle_readonly(func, path, exc):
                try:
                    os.chmod(path, stat.S_IWRITE)
                    func(path)
                except OSError:
                    pass

            shutil.rmtree(target, onexc=_handle_readonly)

    def ensure_image(self, profile: str) -> subprocess.CompletedProcess[str]:
        image = self.image_name(profile)
        dockerfile = self.dockerfile_path(profile)
        return subprocess.run(
            ["docker", "build", "-t", image, "-f", str(dockerfile), str(dockerfile.parent)],
            capture_output=True,
            text=True,
            timeout=600,
            env=self.sanitized_host_env(),
            encoding="utf-8",
            errors="replace",
        )

    def clone_and_install(
        self,
        bounty_id: str,
        repo_url: str,
        profile: str,
        install_cmd: str = "",
        branch: str | None = None,
        named_volumes: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Clone a public repo and install dependencies inside a network-enabled container."""
        workdir = self.prepare_workdir(bounty_id)
        branch_flag = f"--branch {shlex.quote(branch)} " if branch else ""
        shell_steps = [
            f"if [ ! -d .git ]; then git clone --depth 1 {branch_flag}{shlex.quote(repo_url)} .; fi"
        ]
        if install_cmd.strip():
            shell_steps.append(install_cmd.strip())
        cmd = self.build_docker_run_cmd(
            image=self.image_name(profile),
            workdir=workdir,
            command=" && ".join(shell_steps),
            network_enabled=True,
            named_volumes=named_volumes,
        )
        timeout = (
            self.settings.sandbox.clone_timeout_sec + self.settings.sandbox.install_timeout_sec
        )
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=self.sanitized_host_env(),
            encoding="utf-8",
            errors="replace",
        )

    def run_tests(
        self,
        bounty_id: str,
        profile: str,
        test_cmd: str,
        named_volumes: dict[str, str] | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Execute tests inside an offline (--network=none) ephemeral container."""
        workdir = self.prepare_workdir(bounty_id)
        cmd = self.build_docker_run_cmd(
            image=self.image_name(profile),
            workdir=workdir,
            command=test_cmd,
            network_enabled=False,
            extra_env=extra_env,
            named_volumes=named_volumes,
        )
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=self.settings.sandbox.test_timeout_sec,
            env=self.sanitized_host_env(),
            encoding="utf-8",
            errors="replace",
        )
