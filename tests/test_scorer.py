"""Unit tests for the Expected Value (EV) bounty scoring engine."""

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from bounty_hunter.config import load_settings
from bounty_hunter.ledger import Ledger
from bounty_hunter.models import BountyCandidate
from bounty_hunter.triage.scorer import score_bounty, triage_candidates


def _settings():
    return load_settings(Path(__file__).resolve().parents[1])


def test_score_bounty_banned_zeroes_ev_and_disqualifies() -> None:
    cand = BountyCandidate(
        platform="algora",
        repo="org/repo",
        issue_number=1,
        title="[$500] Add plugin support",
        url="https://github.com/org/repo/issues/1",
        payout_usd=500.0,
        payout_verified=True,
        policy_status="banned",
    )
    scored = score_bounty(cand, _settings())
    assert scored.ev_score == 0.0
    assert scored.win_probability == 0.0
    assert scored.status == "disqualified"


def test_score_bounty_unpriced_has_zero_ev() -> None:
    cand = BountyCandidate(
        platform="github_bounty",
        repo="org/repo",
        issue_number=2,
        title="Fix CLI argument parsing",
        url="https://github.com/org/repo/issues/2",
        payout_usd=None,
        stack_profile="python",
        test_commands=["pytest"],
    )
    scored = score_bounty(cand, _settings())
    assert scored.ev_score == 0.0
    assert scored.status == "triaged"


def test_score_bounty_competition_and_testability_affect_ev_and_ranking() -> None:
    settings = _settings()
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)

    clean_testable = BountyCandidate(
        platform="algora",
        repo="org/clean",
        issue_number=10,
        title="Fix bug in token parser",
        url="https://github.com/org/clean/issues/10",
        body="Steps to reproduce:\n```python\nassert False\n```\n" + ("details " * 50),
        updated_at="2026-11-24T12:00:00Z",
        payout_usd=200.0,
        payout_verified=True,
        stack_profile="python",
        test_commands=["pytest"],
        competing_prs=0,
    )
    crowded_unknown = BountyCandidate(
        platform="algora",
        repo="org/crowded",
        issue_number=11,
        title="Refactor protocol consensus engine",
        url="https://github.com/org/crowded/issues/11",
        body="Short spec",
        updated_at="2026-01-01T12:00:00Z",
        payout_usd=200.0,
        payout_verified=True,
        stack_profile="unknown",
        test_commands=[],
        competing_prs=2,
        attempt_comments=2,
    )

    s_clean = score_bounty(clean_testable, settings, now=now)
    s_crowded = score_bounty(crowded_unknown, settings, now=now)

    assert s_clean.win_probability > s_crowded.win_probability
    assert s_clean.effort_hours < s_crowded.effort_hours
    assert s_clean.ev_score > s_crowded.ev_score


def test_score_bounty_enforces_min_payout_excluded_repo_and_swarm_penalty() -> None:
    settings = _settings()

    micro = BountyCandidate(
        platform="algora",
        repo="org/micro",
        issue_number=1,
        title="[$1] Fix typo",
        url="https://github.com/org/micro/issues/1",
        payout_usd=1.0,
        payout_verified=True,
    )
    scored_micro = score_bounty(micro, settings)
    assert scored_micro.ev_score == 0.0
    assert scored_micro.ev_breakdown.get("below_min_payout") is True

    excluded = BountyCandidate(
        platform="algora",
        repo="UnsafeLabs/Bounty-Hunters",
        issue_number=859,
        title="[$90] System tray icon",
        url="https://github.com/UnsafeLabs/Bounty-Hunters/issues/859",
        payout_usd=90.0,
        payout_verified=True,
    )
    scored_excluded = score_bounty(excluded, settings)
    assert scored_excluded.policy_status == "banned"
    assert scored_excluded.status == "disqualified"
    assert scored_excluded.ev_score == 0.0

    quiet = BountyCandidate(
        platform="algora",
        repo="org/quiet",
        issue_number=2,
        title="Fix bug",
        url="https://github.com/org/quiet/issues/2",
        payout_usd=200.0,
        payout_verified=True,
        comments_count=4,
    )
    noisy = quiet.model_copy(update={"issue_number": 3, "comments_count": 75})
    assert score_bounty(noisy, settings).win_probability < score_bounty(quiet, settings).win_probability
    assert score_bounty(noisy, settings).ev_breakdown.get("swarm_magnet_penalty") == 0.3


def test_score_bounty_wildcard_owner_exclusion_disqualifies() -> None:
    settings = _settings()
    for repo in ("IES-BoilerRoom/Furnace", "ClankerNation/OpenAgents"):
        cand = BountyCandidate(
            platform="algora",
            repo=repo,
            issue_number=1,
            title="[$250] Synthetic bounty",
            url=f"https://github.com/{repo}/issues/1",
            payout_usd=250.0,
            payout_verified=True,
        )
        scored = score_bounty(cand, settings)
        assert scored.policy_status == "banned"
        assert scored.status == "disqualified"
        assert scored.ev_score == 0.0


def test_score_bounty_disqualifies_crowded_3_plus_prs() -> None:
    settings = _settings()
    crowded = BountyCandidate(
        platform="bountyhub",
        repo="org/repo",
        issue_number=10,
        title="[$150] Fix parser edge case",
        url="https://github.com/org/repo/issues/10",
        payout_usd=150.0,
        payout_verified=True,
        competing_prs=3,
    )
    scored_crowded = score_bounty(crowded, settings)
    assert scored_crowded.status == "disqualified"
    assert scored_crowded.ev_score == 0.0
    assert "crowded_competing_prs" in str(scored_crowded.ev_breakdown.get("reason"))

    borderline = crowded.model_copy(update={"issue_number": 11, "competing_prs": 2})
    scored_ok = score_bounty(borderline, settings)
    assert scored_ok.status == "triaged"
    assert scored_ok.ev_score > 0.0


def test_score_bounty_ranks_fixed_payout_above_ladder_same_nominal() -> None:
    settings = _settings()
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    base = dict(
        repo="org/repo",
        title="Fix bug",
        url="https://github.com/org/repo/issues/1",
        updated_at="2026-11-24T12:00:00Z",
        payout_usd=100.0,
        payout_verified=True,
    )
    fixed = score_bounty(BountyCandidate(platform="bountyhub", issue_number=1, **base), settings, now=now)
    ladder = score_bounty(BountyCandidate(platform="github_bounty", issue_number=2, **base), settings, now=now)
    assert fixed.ev_score > ladder.ev_score
    assert fixed.ev_breakdown.get("fixed_payout") is True
    assert ladder.ev_breakdown.get("fixed_payout") is False


def test_triage_candidates_filters_404_closed_and_crowded_before_enrichment(tmp_path: Path) -> None:
    settings = _settings()
    settings.root_dir = tmp_path
    ledger = Ledger(settings.db_path, settings)
    ledger.upsert_bounties(
        [
            BountyCandidate(
                platform="bountyhub",
                repo="org/missing",
                issue_number=1,
                title="Missing 404 issue",
                url="https://github.com/org/missing/issues/1",
                payout_usd=500.0,
                payout_verified=True,
            ),
            BountyCandidate(
                platform="bountyhub",
                repo="org/closed",
                issue_number=2,
                title="Closed issue",
                url="https://github.com/org/closed/issues/2",
                payout_usd=400.0,
                payout_verified=True,
            ),
            BountyCandidate(
                platform="bountyhub",
                repo="org/crowded",
                issue_number=3,
                title="Crowded issue",
                url="https://github.com/org/crowded/issues/3",
                payout_usd=300.0,
                payout_verified=True,
            ),
            BountyCandidate(
                platform="algora",
                repo="org/clean",
                issue_number=4,
                title="Clean uncrowded issue",
                url="https://github.com/org/clean/issues/4",
                payout_usd=150.0,
                payout_verified=True,
            ),
        ]
    )

    gh = MagicMock()
    gh.warnings = []
    gh.token = None
    gh.verify_issue_status.side_effect = lambda repo, num: {
        ("org/missing", 1): "not_found",
        ("org/closed", 2): "closed",
        ("org/crowded", 3): "open",
        ("org/clean", 4): "open",
    }[(repo, num)]
    gh.count_competing_prs.side_effect = lambda repo, num, prefer_web=False: {
        ("org/crowded", 3): 5,
        ("org/clean", 4): 0,
    }[(repo, num)]
    gh.get_repo_meta.return_value = {"stargazers_count": 50, "language": "Python", "default_branch": "main"}
    gh.fetch_raw_file.return_value = None

    res = triage_candidates(ledger, gh, settings, enrich_top=5, verify_limit=10)
    assert res["closed_or_missing"] == 2
    assert res["crowded_disqualified"] == 1
    assert res["enriched"] == 1
    assert [item["id"] for item in res["top_ev"]] == ["org/clean#4"]


def test_score_bounty_devpool_time_label_and_expensify_staff_assignee() -> None:
    settings = _settings()
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)

    devpool_cand = BountyCandidate(
        platform="devpool",
        repo="acme/devpool-app",
        issue_number=44,
        title="Dismiss stale toast",
        url="https://github.com/acme/devpool-app/issues/44",
        labels=["Price: 75 USD", "Time: <2 Hours"],
        updated_at="2026-11-24T12:00:00Z",
        payout_usd=75.0,
        payout_verified=True,
    )
    scored_dp = score_bounty(devpool_cand, settings, now=now)
    assert scored_dp.effort_hours == 2.0
    assert scored_dp.ev_score > 0.0

    exp_cand = BountyCandidate(
        platform="expensify",
        repo="Expensify/App",
        issue_number=107177,
        title="[$250] Fix search",
        url="https://github.com/Expensify/App/issues/107177",
        assignees=["staff-manager"],
        updated_at="2026-11-24T12:00:00Z",
        payout_usd=250.0,
        payout_verified=True,
        claim_model="apply_first",
    )
    scored_exp = score_bounty(exp_cand, settings, now=now)
    assert scored_exp.ev_breakdown.get("competition_penalty") == 0.0


def test_triage_enrichment_per_repo_diversity(tmp_path: Path) -> None:
    settings = _settings()
    settings.root_dir = tmp_path
    ledger = Ledger(settings.db_path, settings)

    cands = [
        BountyCandidate(
            platform="github_bounty",
            repo="org/prolific",
            issue_number=i,
            title=f"Issue {i}",
            url=f"https://github.com/org/prolific/issues/{i}",
            payout_usd=200.0,
            payout_verified=True,
        )
        for i in range(1, 6)
    ] + [
        BountyCandidate(
            platform="devpool",
            repo="org/other",
            issue_number=99,
            title="Other repo issue",
            url="https://github.com/org/other/issues/99",
            payout_usd=100.0,
            payout_verified=True,
        )
    ]
    ledger.upsert_bounties(cands)

    gh = MagicMock()
    gh.warnings = []
    gh.token = None
    gh.verify_issue_status.return_value = "open"
    gh.count_competing_prs.return_value = 0
    gh.get_repo_meta.return_value = {"stargazers_count": 10, "language": "Python", "default_branch": "main"}
    gh.fetch_raw_file.return_value = None

    res = triage_candidates(ledger, gh, settings, enrich_top=4, verify_limit=10)
    assert res["enriched"] == 4
    enriched_repos = [call.args[0] for call in gh.get_repo_meta.call_args_list]
    assert "org/other" in enriched_repos
    assert enriched_repos.count("org/prolific") == 3
