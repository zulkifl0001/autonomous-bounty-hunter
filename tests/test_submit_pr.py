"""Unit tests for gated automated PR submission (`submit-pr`)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner
import httpx
import pytest

from bounty_hunter.cli import _extract_pr_body, cli
from bounty_hunter.config import load_settings
from bounty_hunter.ledger import Ledger
from bounty_hunter.models import BountyCandidate
from bounty_hunter.scouts.github_client import GitHubClient


def test_github_client_create_pr_rejects_private_repo() -> None:
    calls: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.method == "GET" and request.url.path == "/repos/org/priv":
            return httpx.Response(200, json={"full_name": "org/priv", "private": True})
        return httpx.Response(500)

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    gh = GitHubClient(token="ghp_test", client=client)
    try:
        with pytest.raises(PermissionError):
            gh.create_pull_request("org/priv", "t", "u:b", "main", "body")
        assert calls == [("GET", "https://api.github.com/repos/org/priv")]
    finally:
        gh.close()


def test_github_client_create_pr_succeeds_on_public_repo() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/repos/org/pub":
            return httpx.Response(200, json={"full_name": "org/pub", "private": False})
        if request.method == "POST" and request.url.path == "/repos/org/pub/pulls":
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["title"] == "fix: bug"
            assert payload["head"] == "user:fix-1"
            assert payload["base"] == "main"
            return httpx.Response(
                201,
                json={"number": 42, "html_url": "https://github.com/org/pub/pull/42"},
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    gh = GitHubClient(token="ghp_test", client=client)
    try:
        pr = gh.create_pull_request("org/pub", "fix: bug", "user:fix-1", "main", "Fixes #1")
        assert pr["number"] == 42
        assert pr["html_url"] == "https://github.com/org/pub/pull/42"
    finally:
        gh.close()


def test_extract_pr_body_handles_staged_draft_and_plain_markdown() -> None:
    staged = "# PR Draft\n\n**Title:** `foo`\n\n---\n\n## PR Body\n\n### Root Cause\nBug.\n\nFixes #1\n"
    assert _extract_pr_body(staged) == "### Root Cause\nBug.\n\nFixes #1"
    plain = "### Root Cause\nPlain.\n"
    assert _extract_pr_body(plain) == "### Root Cause\nPlain."


def _seed_ledger(tmp_path: Path, *, policy_status: str = "neutral", approved: int = 0) -> tuple:
    settings = load_settings(Path(__file__).resolve().parents[1])
    settings.root_dir = tmp_path
    settings.github_token = "ghp_test"
    settings.autonomy.graduated_human_approvals_required = 3
    ledger = Ledger(settings.db_path, settings)
    ledger.upsert_bounties(
        [
            BountyCandidate(
                platform="algora",
                repo="org/pub",
                issue_number=7,
                title="Fix bug",
                url="https://github.com/org/pub/issues/7",
                payout_usd=100.0,
                payout_verified=True,
                policy_status=policy_status,
                status="disqualified" if policy_status == "banned" else "active",
            )
        ]
    )
    if approved > 0:
        with ledger._connect() as conn:
            ledger._set_state(conn, "approved_prs_count", str(approved), "2026-11-26T00:00:00+00:00")
    return settings, ledger


def test_cli_submit_pr_blocks_banned_and_requires_graduated_approval(tmp_path: Path) -> None:
    body_file = tmp_path / "PR_DRAFT.md"
    body_file.write_text("## PR Body\n\nFixes #7\n", encoding="utf-8")

    # 1. Banned repo is blocked
    settings_banned, ledger_banned = _seed_ledger(tmp_path / "banned", policy_status="banned")
    runner = CliRunner()
    with patch("bounty_hunter.cli._build_context", return_value=(settings_banned, ledger_banned)):
        res = runner.invoke(
            cli,
            [
                "submit-pr",
                "org/pub",
                "7",
                "--title",
                "fix",
                "--head",
                "u:b",
                "--body-file",
                str(body_file),
            ],
        )
    assert res.exit_code == 2
    assert "Blocked:" in res.output

    # 2. Graduated (2/3) without --human-approved is blocked
    settings_grad, ledger_grad = _seed_ledger(tmp_path / "grad", approved=2)
    with patch("bounty_hunter.cli._build_context", return_value=(settings_grad, ledger_grad)):
        res2 = runner.invoke(
            cli,
            [
                "submit-pr",
                "org/pub",
                "7",
                "--title",
                "fix",
                "--head",
                "u:b",
                "--body-file",
                str(body_file),
            ],
        )
    assert res2.exit_code == 2
    assert "Needs human approval" in res2.output


def test_cli_submit_pr_autonomous_succeeds_after_3_approvals(tmp_path: Path) -> None:
    body_file = tmp_path / "PR_DRAFT.md"
    body_file.write_text("# Draft\n\n## PR Body\n\n### Fix\nDone.\n\nFixes #7\n", encoding="utf-8")
    settings, ledger = _seed_ledger(tmp_path, approved=3)

    runner = CliRunner()
    with patch("bounty_hunter.cli._build_context", return_value=(settings, ledger)), patch(
        "bounty_hunter.cli.GitHubClient.create_pull_request",
        return_value={"number": 99, "html_url": "https://github.com/org/pub/pull/99"},
    ) as mock_create:
        res = runner.invoke(
            cli,
            [
                "submit-pr",
                "org/pub",
                "7",
                "--title",
                "fix: bug (#7)",
                "--head",
                "zulkifl0001:fix-7",
                "--body-file",
                str(body_file),
                "--ai-disclosed",
            ],
        )

    assert res.exit_code == 0, res.output
    mock_create.assert_called_once_with(
        repo="org/pub",
        title="fix: bug (#7)",
        head="zulkifl0001:fix-7",
        base="main",
        body="### Fix\nDone.\n\nFixes #7",
        draft=False,
    )
    out = json.loads(res.output)
    assert out["pr_url"] == "https://github.com/org/pub/pull/99"
    assert out["pr_number"] == 99
    assert out["status"] == "open"
    assert settings.dashboard_path.exists()


def test_create_issue_refuses_private_repo() -> None:
    calls: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.method == "GET" and request.url.path == "/repos/org/priv":
            return httpx.Response(200, json={"full_name": "org/priv", "private": True})
        return httpx.Response(500)

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    gh = GitHubClient(token="ghp_test", client=client)
    try:
        with pytest.raises(PermissionError):
            gh.create_issue("org/priv", "Bug title", "Bug body")
        assert calls == [("GET", "https://api.github.com/repos/org/priv")]
    finally:
        gh.close()


def test_create_issue_cli_opens_and_registers_public_issue(tmp_path: Path) -> None:
    body_file = tmp_path / "ISSUE_BODY.md"
    body_file.write_text("### Repro\n`let s = []int{1}; _ = s.pop()`\n", encoding="utf-8")
    settings, ledger = _seed_ledger(tmp_path, approved=3)

    runner = CliRunner()
    with patch("bounty_hunter.cli._build_context", return_value=(settings, ledger)), patch(
        "bounty_hunter.cli.GitHubClient.create_issue",
        return_value={"number": 5001, "html_url": "https://github.com/org/pub/issues/5001"},
    ) as mock_issue:
        res = runner.invoke(
            cli,
            [
                "create-issue",
                "org/pub",
                "--title",
                "[soundness] slice pop",
                "--body-file",
                str(body_file),
                "--payout-usd",
                "45.0",
                "--register",
            ],
        )

    assert res.exit_code == 0, res.output
    mock_issue.assert_called_once()
    out = json.loads(res.output)
    assert out["issue_number"] == 5001
    assert out["html_url"] == "https://github.com/org/pub/issues/5001"
    saved = ledger.get_bounty("org/pub", 5001)
    assert saved is not None
    assert saved.status == "triaged"
    assert saved.payout_usd == 45.0


def test_commit_files_to_branch_refuses_private_repo() -> None:
    calls: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        if request.method == "GET" and request.url.path == "/repos/org/priv":
            return httpx.Response(200, json={"full_name": "org/priv", "private": True})
        return httpx.Response(500)

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    gh = GitHubClient(token="ghp_test", client=client)
    try:
        with pytest.raises(PermissionError):
            gh.commit_files_to_branch(
                "org/priv",
                "fix/test",
                {"a.txt": b"hello\n"},
                "msg",
            )
        assert calls == [("GET", "https://api.github.com/repos/org/priv")]
    finally:
        gh.close()
