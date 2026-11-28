"""Repository runtime stack and test command detector."""

from __future__ import annotations

import json

from bounty_hunter.models import StackDetection
from bounty_hunter.scouts.github_client import GitHubClient

STACK_MANIFEST_PATHS: tuple[str, ...] = (
    "foundry.toml",
    "hardhat.config.ts",
    "hardhat.config.js",
    "Cargo.toml",
    "go.mod",
    "pyproject.toml",
    "requirements.txt",
    "package.json",
    "pnpm-lock.yaml",
    "yarn.lock",
)


def detect_stack_from_files(
    files: dict[str, str], repo_language: str = ""
) -> StackDetection:
    """Map discovered manifest files and GitHub language metadata to a Docker sandbox profile."""
    found = sorted(files.keys())

    if "foundry.toml" in files:
        return StackDetection(
            stack_profile="web3",
            test_commands=["forge test"],
            manifests_found=found,
        )
    if "hardhat.config.ts" in files or "hardhat.config.js" in files:
        return StackDetection(
            stack_profile="web3",
            test_commands=["npx hardhat test"],
            manifests_found=found,
        )
    if "Cargo.toml" in files:
        return StackDetection(
            stack_profile="rust",
            test_commands=["cargo test"],
            manifests_found=found,
        )
    if "go.mod" in files:
        return StackDetection(
            stack_profile="go",
            test_commands=["go test ./..."],
            manifests_found=found,
        )
    if "pyproject.toml" in files or "requirements.txt" in files:
        return StackDetection(
            stack_profile="python",
            test_commands=["pytest"],
            manifests_found=found,
        )
    if "package.json" in files:
        test_cmds: list[str] = []
        pm = "npm"
        if "pnpm-lock.yaml" in files:
            pm = "pnpm"
        elif "yarn.lock" in files:
            pm = "yarn"
        try:
            pkg = json.loads(files["package.json"])
            pkg_mgr = str(pkg.get("packageManager", ""))
            if pkg_mgr.startswith("pnpm"):
                pm = "pnpm"
            elif pkg_mgr.startswith("yarn"):
                pm = "yarn"
            test_script = str((pkg.get("scripts") or {}).get("test", "")).strip()
            if test_script and "no test specified" not in test_script.lower():
                test_cmds.append(f"{pm} test")
            elif (pkg.get("scripts") or {}).get("lint"):
                test_cmds.append(f"{pm} run lint")
        except ValueError:
            test_cmds.append(f"{pm} test")

        if not test_cmds:
            test_cmds.append(f"{pm} test")
        return StackDetection(
            stack_profile="node",
            test_commands=test_cmds,
            manifests_found=found,
        )

    lang = (repo_language or "").strip().lower()
    lang_map = {
        "typescript": ("node", ["npm test"]),
        "javascript": ("node", ["npm test"]),
        "python": ("python", ["pytest"]),
        "go": ("go", ["go test ./..."]),
        "rust": ("rust", ["cargo test"]),
        "solidity": ("web3", ["forge test"]),
        "cairo": ("web3", ["scarb test"]),
    }
    if lang in lang_map:
        profile, cmds = lang_map[lang]
        return StackDetection(stack_profile=profile, test_commands=cmds, manifests_found=found)

    return StackDetection(stack_profile="unknown", test_commands=[], manifests_found=found)


def inspect_repo_stack(
    client: GitHubClient,
    repo: str,
    branch: str = "main",
    repo_language: str = "",
    branch_verified: bool = False,
) -> StackDetection:
    """Fetch repository build manifests via raw.githubusercontent.com (zero API quota)."""
    files: dict[str, str] = {}
    for path in STACK_MANIFEST_PATHS:
        content = client.fetch_raw_file(
            repo, branch, path, fallback_branches=not branch_verified
        )
        if content is not None:
            files[path] = content
    return detect_stack_from_files(files, repo_language=repo_language)
