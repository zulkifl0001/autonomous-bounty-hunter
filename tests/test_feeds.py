"""Unit tests for Algora, Opire, BountyHub feeds and GitHub verification helpers."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import httpx

from bounty_hunter.config import is_repo_excluded, load_settings
from bounty_hunter.scouts.algora_feed import scout_algora_feed
from bounty_hunter.scouts.bountyhub_feed import scout_bountyhub_feed
from bounty_hunter.scouts.devpool_feed import scout_devpool_feed
from bounty_hunter.scouts.github_client import GitHubClient
from bounty_hunter.scouts.github_search import issue_dict_to_candidate, scout_github_search
from bounty_hunter.scouts.opire_feed import _parse_opire_initial_rewards, scout_opire_feed
from bounty_hunter.scouts.parser import detect_platform


def test_opire_initial_rewards_rsc_parsing() -> None:
    settings = load_settings(Path(__file__).resolve().parents[1])
    sample_html = (
        '<script>self.__next_f.push([1,"c:[\\"$\\",\\"$L19\\",null,'
        '{\\"initialRewards\\":[{\\"id\\":\\"1\\",\\"title\\":\\"Fix parser\\",'
        '\\"url\\":\\"https://github.com/acme/tool/issues/12\\",\\"platform\\":\\"GitHub\\",'
        '\\"claimerUsers\\":[{\\"id\\":\\"u1\\"}],\\"tryingUsers\\":[],'
        '\\"programmingLanguages\\":[\\"Rust\\"],\\"createdAt\\":1780194646040,'
        '\\"pendingPrice\\":{\\"value\\":7500,\\"unit\\":\\"USD_CENT\\"},'
        '\\"project\\":{\\"isPublic\\":true}}]}]\\n"])</script>'
    )
    cands = _parse_opire_initial_rewards(sample_html, settings)
    assert len(cands) == 1
    c = cands[0]
    assert c.id == "acme/tool#12"
    assert c.platform == "opire"
    assert c.payout_usd == 75.0
    assert c.payout_verified is True
    assert c.attempt_comments == 1
    assert c.repo_language == "Rust"


def test_bountyhub_two_page_pagination_and_dedup() -> None:
    settings = load_settings(Path(__file__).resolve().parents[1])
    calls: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        calls.append(page)
        if page == 1:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "p1",
                            "title": "Issue 1",
                            "repositoryFullName": "org/a",
                            "issueNumber": 1,
                            "issueState": "open",
                            "paymentStatus": "PAID",
                            "totalAmount": 100.0,
                        }
                    ],
                    "hasNextPage": True,
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "p2",
                        "title": "Issue 2",
                        "repositoryFullName": "org/b",
                        "issueNumber": 2,
                        "issueState": "open",
                        "paymentStatus": "PROMISED",
                        "totalAmount": 200.0,
                    }
                ],
                "hasNextPage": True,
            },
        )

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        cands, warnings = scout_bountyhub_feed(settings, http_client=client, pages=2)

    assert warnings == []
    assert calls == [1, 2]
    assert [c.id for c in cands] == ["org/a#1", "org/b#2"]


def test_algora_feed_parses_trpc_items_and_empty_list() -> None:
    settings = load_settings(Path(__file__).resolve().parents[1])
    payload = [
        {
            "result": {
                "data": {
                    "json": {
                        "items": [
                            {
                                "status": "open",
                                "reward": {"amount": 25000, "currency": "USD"},
                                "task": {
                                    "url": "https://github.com/calcom/cal.com/issues/999",
                                    "title": "Fix calendar timezone",
                                },
                            }
                        ]
                    }
                }
            }
        }
    ]
    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
    ) as client:
        cands, warnings = scout_algora_feed(settings, http_client=client)

    assert warnings == []
    assert len(cands) == 1
    assert cands[0].id == "calcom/cal.com#999"
    assert cands[0].payout_usd == 250.0
    assert cands[0].payout_verified is True


def test_github_client_verify_issue_status_and_web_pr_count() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/org/missing/issues/1"):
            return httpx.Response(404)
        if url.endswith("/org/closed/issues/2"):
            return httpx.Response(200, text='"state":"CLOSED","stateReason":"COMPLETED"')
        if url.endswith("/org/open/issues/3"):
            return httpx.Response(200, text='"state":"OPEN","stateReason":null')
        if "/org/open/pulls" in url:
            return httpx.Response(
                200,
                text='<a href="/org/open/pull/10">10</a><a href="/org/open/pull/11">11</a><a href="/org/open/pull/10">10</a>',
            )
        return httpx.Response(404)

    gh = GitHubClient(token=None)
    gh._raw_client.close()
    gh._raw_client = httpx.Client(transport=httpx.MockTransport(_handler))
    try:
        assert gh.verify_issue_status("org/missing", 1) == "not_found"
        assert gh.verify_issue_status("org/closed", 2) == "closed"
        assert gh.verify_issue_status("org/open", 3) == "open"
        assert gh.count_competing_prs("org/open", 3, prefer_web=True) == 2
    finally:
        gh.close()


def test_opire_feed_api_filters_closed_and_prs_and_falls_back_to_html() -> None:
    settings = load_settings(Path(__file__).resolve().parents[1])
    api_items = [
        {
            "id": "open-1",
            "title": "Valid open issue",
            "url": "https://github.com/acme/valid/issues/10",
            "platform": "GitHub",
            "claimerUsers": [],
            "tryingUsers": [{"id": "t1"}],
            "programmingLanguages": ["Go"],
            "createdAt": 1780194646040,
            "pendingPrice": {"value": 5000, "unit": "USD_CENT"},
        },
        {
            "id": "closed-2",
            "title": "Closed issue",
            "url": "https://github.com/acme/closed/issues/1",
            "platform": "GitHub",
            "pendingPrice": {"value": 10000, "unit": "USD_CENT"},
        },
        {
            "id": "pr-3",
            "title": "Actually a PR",
            "url": "https://github.com/acme/ispr/issues/3",
            "platform": "GitHub",
            "pendingPrice": {"value": 4200, "unit": "USD_CENT"},
        },
    ]
    gh = MagicMock(spec=GitHubClient)
    gh.rest_remaining = 100

    def _get_issue(repo: str, num: int) -> dict | None:
        if repo == "acme/valid":
            return {
                "number": num,
                "state": "open",
                "title": "Valid open issue",
                "body": "Repro steps here",
                "repository_url": "https://api.github.com/repos/acme/valid",
                "html_url": f"https://github.com/acme/valid/issues/{num}",
                "labels": [],
                "assignees": [],
                "comments": 2,
                "user": {"login": "alice"},
            }
        if repo == "acme/closed":
            return {"number": num, "state": "closed"}
        if repo == "acme/ispr":
            return {"number": num, "state": "open", "pull_request": {"url": "..."}}
        return None

    gh.get_issue.side_effect = _get_issue

    with httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=api_items))
    ) as client:
        cands, warnings = scout_opire_feed(gh, settings, http_client=client)

    assert warnings == []
    assert [c.id for c in cands] == ["acme/valid#10"]
    assert cands[0].payout_usd == 50.0
    assert cands[0].payout_verified is True
    assert cands[0].attempt_comments == 1
    assert cands[0].repo_language == "Go"

    fallback_html = (
        '<script>self.__next_f.push([1,"c:[\\"$\\",\\"$L19\\",null,'
        '{\\"initialRewards\\":[{\\"id\\":\\"fb1\\",\\"title\\":\\"Fallback bug\\",'
        '\\"url\\":\\"https://github.com/acme/fallback/issues/7\\",\\"platform\\":\\"GitHub\\",'
        '\\"claimerUsers\\":[],\\"tryingUsers\\":[],\\"programmingLanguages\\":[\\"Python\\"],'
        '\\"createdAt\\":1780194646040,\\"pendingPrice\\":{\\"value\\":8000,\\"unit\\":\\"USD_CENT\\"},'
        '\\"project\\":{\\"isPublic\\":true}}]}]\\n"])</script>'
    )

    def _fallback_handler(request: httpx.Request) -> httpx.Response:
        if "api.opire.dev" in str(request.url):
            return httpx.Response(503)
        return httpx.Response(200, text=fallback_html)

    with httpx.Client(transport=httpx.MockTransport(_fallback_handler)) as client:
        fb_cands, fb_warnings = scout_opire_feed(gh, settings, http_client=client)

    assert len(fb_cands) == 1
    assert fb_cands[0].id == "acme/fallback#7"
    assert fb_cands[0].payout_usd == 80.0
    assert any("503" in w for w in fb_warnings)


def test_settings_excludes_verified_dead_and_trap_repos() -> None:
    settings = load_settings(Path(__file__).resolve().parents[1])
    for repo in (
        "bad-antics/lateralus-lang",
        "coollabsio/coolify",
        "flowese/UdioWrapper",
        "fluxerapp/fluxer-meta",
        "PhanKhoa95/oss-bot-trap-benchmark",
    ):
        assert is_repo_excluded(repo, settings.filtering.excluded_repos) is True


def test_devpool_feed_parses_price_maps_upstream_and_skips_assigned_or_closed() -> None:
    settings = load_settings(Path(__file__).resolve().parents[1])
    dir_issues = [
        {
            "number": 100,
            "state": "open",
            "title": "Fix health check toast",
            "body": "https://github.com/acme/devpool-app/issues/44",
            "labels": [{"name": "Price: 75 USD"}, {"name": "Time: <1 Hour"}],
            "created_at": "2026-11-20T00:00:00Z",
            "updated_at": "2026-11-21T00:00:00Z",
        },
        {
            "number": 101,
            "state": "open",
            "title": "Already assigned upstream",
            "body": "https://github.com/acme/devpool-app/issues/45",
            "labels": [{"name": "Price: 150 USD"}],
        },
        {
            "number": 102,
            "state": "open",
            "title": "Closed upstream",
            "body": "https://github.com/acme/devpool-app/issues/46",
            "labels": [{"name": "Price: 300 USD"}],
        },
        {
            "number": 103,
            "state": "open",
            "title": "Core-team locked upstream",
            "body": "https://github.com/acme/devpool-app/issues/47",
            "labels": [{"name": "Price: 150 USD"}],
        },
    ]
    gh = MagicMock(spec=GitHubClient)
    gh.rest_remaining = 100
    gh._api_get.return_value = dir_issues

    def _get_issue(repo: str, num: int) -> dict | None:
        if num == 44:
            return {
                "number": 44,
                "state": "open",
                "title": "Dismiss reverted-receipt toasts",
                "body": "Steps to repro",
                "labels": [{"name": "bug"}],
                "assignees": [],
                "comments": 1,
                "user": {"login": "alice"},
                "created_at": "2026-11-20T00:00:00Z",
                "updated_at": "2026-11-22T00:00:00Z",
            }
        if num == 45:
            return {"number": 45, "state": "open", "assignees": [{"login": "bob"}]}
        if num == 46:
            return {"number": 46, "state": "closed", "assignees": []}
        if num == 47:
            return {"number": 47, "state": "open", "assignees": [], "comments": 1}
        return None

    gh.get_issue.side_effect = _get_issue
    gh.get_issue_comments.side_effect = lambda repo, num, per_page=10: (
        [{"body": "External contributors are not eligible for rewards at this time."}]
        if num == 47
        else []
    )
    cands, warnings = scout_devpool_feed(gh, settings, pages=1)
    assert warnings == []
    assert [c.id for c in cands] == ["acme/devpool-app#44"]
    assert cands[0].platform == "devpool"
    assert cands[0].payout_usd == 75.0
    assert cands[0].payout_verified is True
    assert "Time: <1 Hour" in cands[0].labels
    assert "bug" in cands[0].labels


def test_github_client_count_competing_prs_ignores_forks_and_skips_web_fallback_on_rest_success() -> None:
    timeline_events = [
        {
            "event": "cross-referenced",
            "source": {
                "issue": {
                    "state": "open",
                    "repository_url": "https://api.github.com/repos/other-fork/repo",
                    "html_url": "https://github.com/other-fork/repo/pull/2",
                    "pull_request": {"url": "..."},
                }
            },
        },
        {
            "event": "cross-referenced",
            "source": {
                "issue": {
                    "state": "open",
                    "repository_url": "https://api.github.com/repos/acme/app",
                    "html_url": "https://github.com/acme/app/pull/15",
                    "pull_request": {"url": "..."},
                }
            },
        },
    ]

    def _rest_handler(request: httpx.Request) -> httpx.Response:
        if "/issues/1/timeline" in str(request.url):
            return httpx.Response(200, json=timeline_events)
        if "/issues/2/timeline" in str(request.url):
            return httpx.Response(200, json=[])
        if "/issues/3/timeline" in str(request.url):
            return httpx.Response(
                200,
                json=[
                    {
                        "event": "cross-referenced",
                        "source": {
                            "issue": {
                                "state": "closed",
                                "repository_url": "https://api.github.com/repos/acme/app",
                                "html_url": "https://github.com/acme/app/pull/99",
                                "pull_request": {"merged_at": "2026-11-25T00:00:00Z"},
                            }
                        },
                    }
                ],
            )
        return httpx.Response(404)

    gh = GitHubClient(token="dummy-token", client=httpx.Client(transport=httpx.MockTransport(_rest_handler)))
    gh._count_web_prs = MagicMock(side_effect=AssertionError("_count_web_prs should not be called on REST success"))
    try:
        assert gh.count_competing_prs("acme/app", 1) == 1
        assert gh.count_competing_prs("acme/app", 2) == 0
        assert gh.count_competing_prs("acme/app", 3) >= 3
    finally:
        gh.close()


def test_detect_platform_devpool_expensify_issuehunt() -> None:
    settings = load_settings(Path(__file__).resolve().parents[1])
    assert detect_platform("Task", "", ["Price: 150 USD"]) == ("devpool", "solve_first")
    assert detect_platform("Task", "", ["Funded on IssueHunt"], source_hint="issuehunt") == ("issuehunt", "solve_first")
    assert detect_platform("[$250] Fix bug", "", ["Help Wanted", "External"], source_hint="expensify") == ("expensify", "apply_first")

    cand = issue_dict_to_candidate(
        {
            "number": 107177,
            "title": "[$250] Fix recent search",
            "body": "Repro steps",
            "repository_url": "https://api.github.com/repos/Expensify/App",
            "html_url": "https://github.com/Expensify/App/issues/107177",
            "labels": [{"name": "Help Wanted"}, {"name": "External"}],
            "assignees": [{"login": "staff-cplus"}],
            "comments": 5,
            "user": {"login": "reporter"},
        },
        settings,
        source_hint="expensify",
    )
    assert cand is not None
    assert cand.platform == "expensify"
    assert cand.payout_usd == 250.0
    assert cand.payout_verified is True

    ps_cand = issue_dict_to_candidate(
        {
            "number": 2501,
            "title": "[Bug bounty] xcmFormatCheck option is ignored",
            "body": "Repro",
            "repository_url": "https://api.github.com/repos/paraspell/xcm-tools",
            "html_url": "https://github.com/paraspell/xcm-tools/issues/2501",
            "labels": [{"name": "Confirmed bug 🪲"}],
            "assignees": [],
            "comments": 2,
            "user": {"login": "reporter"},
        },
        settings,
        source_hint="paraspell",
    )
    assert ps_cand is not None
    assert ps_cand.platform == "paraspell"
    assert ps_cand.payout_usd == 50.0
    assert ps_cand.payout_verified is True


def test_scout_github_search_skips_go_hybrid_wildcards() -> None:
    settings = load_settings(Path(__file__).resolve().parents[1])
    gh = MagicMock(spec=GitHubClient)
    gh.search_issues.return_value = [
        {
            "number": 4814,
            "title": "[wildcard] Parallelize cumulative cent rounding",
            "body": "Idea",
            "repository_url": "https://api.github.com/repos/limitlessprojects/Go-Hybrid",
            "html_url": "https://github.com/limitlessprojects/Go-Hybrid/issues/4814",
            "labels": [],
            "assignees": [],
            "comments": 0,
            "user": {"login": "author"},
        },
        {
            "number": 4803,
            "title": "Pin LF checkout",
            "body": "Fix",
            "repository_url": "https://api.github.com/repos/limitlessprojects/Go-Hybrid",
            "html_url": "https://github.com/limitlessprojects/Go-Hybrid/issues/4803",
            "labels": [],
            "assignees": [],
            "comments": 0,
            "user": {"login": "author"},
        },
    ]
    cands = scout_github_search(gh, settings, per_query=5)
    assert [c.id for c in cands] == ["limitlessprojects/Go-Hybrid#4803"]


def test_run_scout_upgrades_unpriced_candidate_from_direct_feed(tmp_path: Path) -> None:
    from unittest.mock import patch

    from bounty_hunter.ledger import Ledger
    from bounty_hunter.models import BountyCandidate
    from bounty_hunter.scouts.orchestrator import run_scout

    settings = load_settings(Path(__file__).resolve().parents[1])
    ledger = Ledger(tmp_path / "ledger.db")
    gh = MagicMock(spec=GitHubClient)
    gh.warnings = []

    unpriced = BountyCandidate(
        id="acme/widget#42",
        platform="bountyhub",
        repo="acme/widget",
        issue_number=42,
        title="Fix widget",
        url="https://github.com/acme/widget/issues/42",
        body="Existing body",
        labels=["bug"],
        assignees=["alice"],
        comments_count=3,
        author="bob",
        payout_usd=None,
        payout_verified=False,
    )
    priced = BountyCandidate(
        id="acme/widget#42",
        platform="bountyhub",
        repo="acme/widget",
        issue_number=42,
        title="Fix widget",
        url="https://github.com/acme/widget/issues/42",
        body="",
        payout_usd=75.0,
        payout_currency="USD",
        payout_raw="$75.00",
        payout_verified=True,
    )

    with (
        patch("bounty_hunter.scouts.orchestrator.scout_github_search", return_value=[unpriced]),
        patch("bounty_hunter.scouts.orchestrator.scout_algora_feed", return_value=([], [])),
        patch("bounty_hunter.scouts.orchestrator.scout_opire_feed", return_value=([], [])),
        patch("bounty_hunter.scouts.orchestrator.scout_bountyhub_feed", return_value=([priced], [])) as mock_bh,
        patch("bounty_hunter.scouts.orchestrator.scout_devpool_feed", return_value=([], [])),
    ):
        result = run_scout(ledger, gh, settings)

    assert result["verified_priced"] == 1
    assert mock_bh.call_args.kwargs["existing_ids"] == set()
    stored = ledger.get_bounty("acme/widget", 42)
    assert stored is not None
    assert stored.payout_usd == 75.0
    assert stored.payout_verified is True
    assert stored.labels == ["bug"]
    assert stored.assignees == ["alice"]
    assert stored.comments_count == 3
    assert stored.author == "bob"
    assert stored.body == "Existing body"
