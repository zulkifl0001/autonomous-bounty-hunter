"""Unit tests for SQLite ledger, caps, graduated autonomy, and circuit breakers."""

from pathlib import Path

import pytest

from bounty_hunter.config import load_settings
from bounty_hunter.ledger import Ledger
from bounty_hunter.models import BountyCandidate


def _make_ledger(tmp_path: Path) -> Ledger:
    settings = load_settings(Path(__file__).resolve().parents[1])
    return Ledger(tmp_path / "ledger.db", settings=settings)


def _cand(repo: str, num: int, status: str = "triaged", policy: str = "neutral") -> BountyCandidate:
    return BountyCandidate(
        id=f"{repo}#{num}",
        platform="algora",
        repo=repo,
        issue_number=num,
        title=f"Fix issue {num}",
        url=f"https://github.com/{repo}/issues/{num}",
        payout_usd=150.0,
        payout_verified=True,
        policy_status=policy,
        stack_profile="python",
        test_commands=["pytest"],
        win_probability=0.65,
        effort_hours=3.0,
        ev_score=32.5,
        status=status,
    )


def test_upsert_preserves_active_status(tmp_path: Path) -> None:
    ledger = _make_ledger(tmp_path)
    ledger.upsert_bounties([_cand("org/repo", 1, status="triaged")])
    ledger.mark_active("org/repo", 1)

    # Rescouting the same issue must not overwrite its 'active' lock
    ledger.upsert_bounties([_cand("org/repo", 1, status="scouted")])
    saved = ledger.get_bounty("org/repo", 1)
    assert saved is not None
    assert saved.status == "active"


def test_concurrency_cap_max_two_active(tmp_path: Path) -> None:
    ledger = _make_ledger(tmp_path)
    ledger.upsert_bounties(
        [_cand("org/a", 1), _cand("org/b", 2), _cand("org/c", 3)]
    )
    ledger.mark_active("org/a", 1)
    ledger.mark_active("org/b", 2)

    with pytest.raises(ValueError, match="Max concurrent"):
        ledger.mark_active("org/c", 3)

    gate = ledger.check_submission_gate("org/c", 3)
    assert gate.allowed is False
    assert any("Concurrency limit" in r for r in gate.reasons)


def test_graduated_autonomy_transitions_after_three_human_approvals(tmp_path: Path) -> None:
    ledger = _make_ledger(tmp_path)
    ledger.settings.autonomy.graduated_human_approvals_required = 3
    ledger.settings.limits.max_prs_per_24h = 3
    ledger.upsert_bounties(
        [_cand("org/r", 1), _cand("org/r", 2), _cand("org/r", 3), _cand("org/r", 4)]
    )

    # First 3 require human approval
    for idx in range(1, 4):
        gate = ledger.check_submission_gate("org/r", idx)
        assert gate.allowed is True
        assert gate.requires_human_approval is True
        res = ledger.record_pr(
            "org/r", idx, f"https://github.com/org/r/pull/{100 + idx}", human_approved=True
        )
        assert res["status"] == "open"
        # Resolve PR #1..2 or just test daily cap separately; resolve to keep clean
        ledger.record_pr_outcome(res["pr_id"], "merged", payout_usd=100.0)

    # Note: 3 PRs already submitted in last 24h -> daily cap blocks PR #4, while autonomy_mode is autonomous!
    gate4 = ledger.check_submission_gate("org/r", 4)
    assert gate4.requires_human_approval is False
    assert gate4.autonomy_mode.startswith("autonomous")
    assert gate4.allowed is False
    assert any("Daily PR cap" in r for r in gate4.reasons)

    # With max_prs_per_24h = 0 (unlimited), PR #4 is allowed.
    ledger.settings.limits.max_prs_per_24h = 0
    gate4_unlimited = ledger.check_submission_gate("org/r", 4)
    assert gate4_unlimited.allowed is True


def test_banned_repo_blocked_by_gate(tmp_path: Path) -> None:
    ledger = _make_ledger(tmp_path)
    ledger.upsert_bounties([_cand("org/ban", 9, status="disqualified", policy="banned")])
    gate = ledger.check_submission_gate("org/ban", 9)
    assert gate.allowed is False
    assert any("AI policy" in r for r in gate.reasons)


def test_circuit_breaker_trips_on_three_rejections_and_complaint(tmp_path: Path) -> None:
    ledger = _make_ledger(tmp_path)
    ledger.upsert_bounties(
        [_cand("org/cb", 1), _cand("org/cb", 2), _cand("org/cb", 3), _cand("org/cb", 4)]
    )

    for idx in range(1, 4):
        res = ledger.record_pr(
            "org/cb", idx, f"https://github.com/org/cb/pull/{idx}", human_approved=True
        )
        outcome = ledger.record_pr_outcome(res["pr_id"], "closed_without_merge")

    assert outcome["circuit_breaker"]["tripped"] is True
    assert outcome["circuit_breaker"]["consecutive_rejections"] == 3

    gate = ledger.check_submission_gate("org/cb", 4)
    assert gate.allowed is False
    assert any("Circuit breaker" in r for r in gate.reasons)

    reset_cb = ledger.reset_circuit_breaker("Audited diffs and updated checklists")
    assert reset_cb.tripped is False
    assert reset_cb.consecutive_rejections == 0

    # Immediate trip on maintainer complaint
    ledger2 = _make_ledger(tmp_path / "sub")
    ledger2.upsert_bounties([_cand("org/c2", 1)])
    res2 = ledger2.record_pr("org/c2", 1, "https://github.com/org/c2/pull/1", human_approved=True)
    out2 = ledger2.record_pr_outcome(res2["pr_id"], "closed_without_merge", complaint=True)
    assert out2["circuit_breaker"]["tripped"] is True
    assert out2["circuit_breaker"]["maintainer_complaint"] is True


def test_generate_dashboard_writes_markdown(tmp_path: Path) -> None:
    ledger = _make_ledger(tmp_path)
    ledger.upsert_bounties([_cand("org/dash", 42)])
    out_file = ledger.generate_dashboard(tmp_path / "DASHBOARD.md")
    text = out_file.read_text(encoding="utf-8")
    assert "Autonomous Bounty Hunter" in text
    assert "org/dash#42" in text
    assert "System Status" in text
