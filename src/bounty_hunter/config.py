"""Configuration loader for the Autonomous Bounty Hunter."""

from __future__ import annotations

from collections.abc import Iterable
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field


class AutonomyConfig(BaseModel):
    graduated_human_approvals_required: int = 3


class LimitsConfig(BaseModel):
    max_concurrent_bounties: int = 2
    max_prs_per_24h: int = 0


class CircuitBreakerConfig(BaseModel):
    max_consecutive_rejections: int = 3


class ScheduleConfig(BaseModel):
    cadence_minutes: int = 60


class PlatformsConfig(BaseModel):
    phase1: list[str] = Field(
        default_factory=lambda: [
            "algora",
            "polar",
            "opire",
            "bountyhub",
            "devpool",
            "expensify",
            "paraspell",
            "issuehunt",
            "onlydust",
            "github_bounty",
        ]
    )
    phase2: list[str] = Field(default_factory=lambda: ["superteam", "dework"])


class SandboxConfig(BaseModel):
    memory_limit: str = "4g"
    cpu_limit: str = "2"
    pids_limit: int = 256
    clone_timeout_sec: int = 180
    install_timeout_sec: int = 600
    test_timeout_sec: int = 300


class FilteringConfig(BaseModel):
    min_payout_usd: float = 25.0
    max_comments_swarm_magnet: int = 50
    max_competing_prs: int = 2
    fixed_payout_platforms: list[str] = Field(
        default_factory=lambda: ["algora", "opire", "bountyhub", "polar", "devpool", "expensify", "paraspell"]
    )
    fixed_payout_priority_boost: float = 1.35
    excluded_repos: list[str] = Field(default_factory=list)


class Settings(BaseModel):
    """Top-level configuration loaded from config/settings.yaml and .env."""

    root_dir: Path
    autonomy: AutonomyConfig = Field(default_factory=AutonomyConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    circuit_breaker: CircuitBreakerConfig = Field(default_factory=CircuitBreakerConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    platforms: PlatformsConfig = Field(default_factory=PlatformsConfig)
    crypto_usd_estimates: dict[str, float] = Field(
        default_factory=lambda: {
            "USDC": 1.0,
            "USDT": 1.0,
            "DAI": 1.0,
            "USD": 1.0,
            "ETH": 2500.0,
            "SOL": 150.0,
            "STRK": 0.5,
        }
    )
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    filtering: FilteringConfig = Field(default_factory=FilteringConfig)
    algora_watchlist_orgs: list[str] = Field(default_factory=list)
    github_token: str | None = None

    @property
    def db_path(self) -> Path:
        return self.root_dir / "data" / "ledger.db"

    @property
    def dashboard_path(self) -> Path:
        return self.root_dir / "DASHBOARD.md"

    @property
    def sandbox_runs_dir(self) -> Path:
        return self.root_dir / "sandbox_runs"

    @property
    def sandbox_images_dir(self) -> Path:
        return Path(__file__).resolve().parent / "sandbox" / "images"


def is_repo_excluded(repo: str, excluded_patterns: Iterable[str]) -> bool:
    """Return True if repo matches an exact owner/repo or owner/* wildcard exclusion."""
    repo_lower = (repo or "").strip().lower()
    if not repo_lower:
        return False
    for pat in excluded_patterns:
        p = (pat or "").strip().lower()
        if not p:
            continue
        if repo_lower == p or (p.endswith("/*") and repo_lower.startswith(p[:-1])):
            return True
    return False


def find_root_dir(start: Path | None = None) -> Path:
    """Locate project root containing config/settings.yaml or pyproject.toml."""
    current = (start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / "config" / "settings.yaml").exists() or (
            candidate / "pyproject.toml"
        ).exists():
            return candidate
    return Path(__file__).resolve().parents[2]


def load_settings(root_dir: Path | None = None) -> Settings:
    """Load YAML configuration and optional .env overrides."""
    resolved_root = (root_dir or find_root_dir()).resolve()
    env_file = resolved_root / ".env"
    if env_file.exists():
        load_dotenv(dotenv_path=env_file, override=False)

    yaml_path = resolved_root / "config" / "settings.yaml"
    raw_data: dict = {}
    if yaml_path.exists():
        raw_data = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}

    token = os.getenv("GITHUB_TOKEN") or os.getenv("GITHUB_PERSONAL_ACCESS_TOKEN") or None
    if token is not None:
        token = token.strip() or None

    return Settings(root_dir=resolved_root, github_token=token, **raw_data)
