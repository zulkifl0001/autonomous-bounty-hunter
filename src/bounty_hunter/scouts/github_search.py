"""GitHub Search API scout for Phase 1 bounty platforms."""

from __future__ import annotations

from typing import Any

from bounty_hunter.config import Settings, is_repo_excluded
from bounty_hunter.models import BountyCandidate
from bounty_hunter.scouts.github_client import GitHubClient
from bounty_hunter.scouts.parser import detect_platform, extract_payout

PHASE1_QUERIES: list[tuple[str, str, str, str]] = [
    (
        "bountyhub_bot_fresh",
        'is:issue is:open commenter:bountyhub-bot comments:<15',
        "bountyhub",
        "created",
    ),
    (
        "opire_bot_fresh",
        'is:issue is:open commenter:opirebot[bot] -repo:Ikalus1988/MisakaNet comments:<15',
        "opire",
        "created",
    ),
    (
        "algora_newest_created",
        'is:issue is:open commenter:algora-pbc[bot] -label:"💰 Rewarded" -label:"on-hold" -org:UnsafeLabs -org:ClankerNation -org:SecureBananaLabs -org:coollabsio comments:<50',
        "algora",
        "created",
    ),
    (
        "algora_verified_bugs",
        'is:issue is:open commenter:algora-pbc[bot] -label:"💰 Rewarded" -label:"on-hold" -org:UnsafeLabs -org:ClankerNation -org:SecureBananaLabs -org:coollabsio comments:<50 (label:bug OR fix OR bug in:title)',
        "algora",
        "updated",
    ),
    (
        "algora_verified_all",
        'is:issue is:open commenter:algora-pbc[bot] -label:"💰 Rewarded" -label:"on-hold" -org:UnsafeLabs -org:ClankerNation -org:SecureBananaLabs -org:coollabsio comments:<35',
        "algora",
        "updated",
    ),
    (
        "go_hybrid_ladder",
        "repo:limitlessprojects/Go-Hybrid is:issue is:open -label:wildcard comments:<5",
        "github_bounty",
        "updated",
    ),
    (
        "opire",
        'is:issue is:open ("opire.dev" OR "app.opire.dev") -label:"💰 Rewarded"',
        "opire",
        "updated",
    ),
    (
        "onlydust",
        'is:issue is:open ("app.onlydust.com" OR "onlydust") (label:bug OR label:testing OR fix in:title) no:assignee comments:<25',
        "onlydust",
        "updated",
    ),
    (
        "polar_and_general",
        'is:issue is:open ("polar.sh" OR label:bounty) -label:"💰 Rewarded" -org:IES-BoilerRoom -org:UnsafeLabs -org:ClankerNation -org:SecureBananaLabs -org:incidere -org:bad-antics -org:auscaster -org:Scottcjn -org:PhanKhoa95 -org:Ikalus1988 -org:SPLURT-Station -org:coollabsio no:assignee comments:<30',
        "github_bounty",
        "updated",
    ),
    (
        "expensify_help_wanted",
        'repo:Expensify/App is:issue is:open label:"Help Wanted" label:"External" -label:"Reviewing" -label:"Overdue"',
        "expensify",
        "created",
    ),
    (
        "issuehunt_funded",
        'is:issue is:open label:"Funded on IssueHunt" comments:<15',
        "issuehunt",
        "updated",
    ),
    (
        "tenstorrent_bounties",
        'org:tenstorrent is:issue is:open label:bounty comments:<15',
        "github_bounty",
        "updated",
    ),
    (
        "paraspell_confirmed_bugs",
        'repo:paraspell/xcm-tools is:issue is:open label:"Confirmed bug 🪲" no:assignee',
        "paraspell",
        "updated",
    ),
    (
        "direct_priced_bounties_low",
        'is:issue is:open label:bounty ("$50" OR "$100" OR "$150" OR "$200" OR "$250") -label:"💰 Rewarded" -org:IES-BoilerRoom -org:UnsafeLabs -org:ClankerNation -org:SecureBananaLabs -org:incidere -org:auscaster -org:Ikalus1988 -org:SPLURT-Station -org:coollabsio no:assignee comments:<10',
        "github_bounty",
        "updated",
    ),
    (
        "direct_priced_bounties_high",
        'is:issue is:open "bounty" in:title ("$100" OR "$200" OR "$300" OR "$400" OR "$500") -label:"💰 Rewarded" -org:IES-BoilerRoom -org:UnsafeLabs -org:ClankerNation -org:SecureBananaLabs -org:incidere -org:auscaster -org:Ikalus1988 -org:SPLURT-Station -org:coollabsio -repo:Aur-Dev-re/veille-jeux-retro no:assignee comments:<10',
        "github_bounty",
        "updated",
    ),
]
SKIP_LABELS: frozenset[str] = frozenset({"💰 rewarded", "rewarded", "on-hold"})


def issue_dict_to_candidate(
    item: dict[str, Any],
    settings: Settings,
    source_hint: str = "",
) -> BountyCandidate | None:
    """Convert a GitHub REST issue payload into a normalized BountyCandidate."""
    if "pull_request" in item:
        return None
    repo_url = item.get("repository_url") or ""
    if "/repos/" not in repo_url:
        return None
    repo = repo_url.split("/repos/")[-1].strip("/")
    issue_number = int(item.get("number", 0))
    if not repo or not issue_number:
        return None

    title = item.get("title") or ""
    body = item.get("body") or ""
    labels = [
        lbl.get("name", "")
        for lbl in (item.get("labels") or [])
        if isinstance(lbl, dict) and lbl.get("name")
    ]
    assignees = [
        usr.get("login", "")
        for usr in (item.get("assignees") or [])
        if isinstance(usr, dict) and usr.get("login")
    ]
    author = (item.get("user") or {}).get("login", "")
    url = item.get("html_url") or f"https://github.com/{repo}/issues/{issue_number}"

    platform, claim_model = detect_platform(title, body, labels, source_hint=source_hint)
    payout_usd, payout_currency, payout_raw, payout_verified = extract_payout(
        title, body, labels, crypto_rates=settings.crypto_usd_estimates
    )
    if platform == "expensify" and payout_usd is not None and payout_usd > 0:
        payout_verified = True
    elif platform == "paraspell" and payout_usd is None:
        payout_usd = 50.0
        payout_currency = "USDC"
        payout_raw = "$5-$250+ USDC (Confirmed bug)"
        payout_verified = True

    return BountyCandidate(
        id=f"{repo}#{issue_number}",
        platform=platform,
        repo=repo,
        issue_number=issue_number,
        title=title,
        url=url,
        body=body,
        labels=labels,
        created_at=item.get("created_at") or "",
        updated_at=item.get("updated_at") or "",
        author=author,
        assignees=assignees,
        comments_count=int(item.get("comments") or 0),
        payout_usd=payout_usd,
        payout_currency=payout_currency,
        payout_raw=payout_raw,
        payout_verified=payout_verified,
        claim_model=claim_model,
        status="scouted",
    )


def scout_github_search(
    client: GitHubClient,
    settings: Settings,
    per_query: int = 12,
) -> list[BountyCandidate]:
    """Run all Phase 1 GitHub Search queries and deduplicate results."""
    by_id: dict[str, BountyCandidate] = {}
    for _, query, source_hint, sort in PHASE1_QUERIES:
        items = client.search_issues(query=query, per_page=per_query, sort=sort)
        for raw_item in items:
            candidate = issue_dict_to_candidate(raw_item, settings, source_hint=source_hint)
            if candidate is None:
                continue
            if is_repo_excluded(candidate.repo, settings.filtering.excluded_repos):
                continue
            if any(lbl.lower() in SKIP_LABELS for lbl in candidate.labels):
                continue
            if (
                candidate.repo.lower() == "limitlessprojects/go-hybrid"
                and candidate.title.lstrip().lower().startswith("[wildcard]")
            ):
                continue
            if candidate.repo.lower() == "limitlessprojects/go-hybrid" and candidate.payout_usd is None:
                candidate.payout_usd = 45.0
                candidate.payout_currency = "USDC"
                candidate.payout_raw = "$45-$75 ladder (BOUNTY.md)"
                candidate.payout_verified = False
            existing = by_id.get(candidate.id)
            if existing is None or (candidate.payout_verified and not existing.payout_verified):
                by_id[candidate.id] = candidate
    return list(by_id.values())
