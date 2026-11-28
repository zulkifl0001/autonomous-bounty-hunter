"""Scout orchestrator merging all Phase 1 bounty feeds into the ledger."""

from __future__ import annotations

from typing import Any

from bounty_hunter.config import Settings
from bounty_hunter.ledger import Ledger
from bounty_hunter.models import BountyCandidate
from bounty_hunter.scouts.algora_feed import scout_algora_feed
from bounty_hunter.scouts.bountyhub_feed import scout_bountyhub_feed
from bounty_hunter.scouts.devpool_feed import scout_devpool_feed
from bounty_hunter.scouts.github_client import GitHubClient
from bounty_hunter.scouts.github_search import scout_github_search
from bounty_hunter.scouts.opire_feed import scout_opire_feed


def _merge_feed_candidate(
    by_id: dict[str, BountyCandidate],
    cand: BountyCandidate,
) -> None:
    """Insert or upgrade a candidate when a direct feed adds a missing or verified payout."""
    existing = by_id.get(cand.id)
    if existing is None:
        by_id[cand.id] = cand
        return

    should_upgrade = (cand.payout_verified and not existing.payout_verified) or (
        existing.payout_usd is None and cand.payout_usd is not None
    )
    if not should_upgrade:
        return

    if not cand.labels and existing.labels:
        cand.labels = list(existing.labels)
    if not cand.assignees and existing.assignees:
        cand.assignees = list(existing.assignees)
    if cand.comments_count == 0 and existing.comments_count > 0:
        cand.comments_count = existing.comments_count
    if not cand.author and existing.author:
        cand.author = existing.author
    if not cand.body and existing.body:
        cand.body = existing.body
    by_id[cand.id] = cand


def run_scout(
    ledger: Ledger,
    github_client: GitHubClient,
    settings: Settings,
    per_query: int = 12,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run all Phase 1 scouts, deduplicate, and persist to the local SQLite ledger."""
    by_id: dict[str, BountyCandidate] = {}

    gh_candidates = scout_github_search(github_client, settings, per_query=per_query)
    for cand in gh_candidates:
        by_id[cand.id] = cand

    verified_ids = {cid for cid, c in by_id.items() if c.payout_verified}
    algora_candidates, algora_warnings = scout_algora_feed(
        settings=settings,
        existing_ids=verified_ids,
    )
    for cand in algora_candidates:
        _merge_feed_candidate(by_id, cand)

    verified_ids = {cid for cid, c in by_id.items() if c.payout_verified}
    opire_candidates, opire_warnings = scout_opire_feed(
        github_client=github_client,
        settings=settings,
        existing_ids=verified_ids,
    )
    for cand in opire_candidates:
        _merge_feed_candidate(by_id, cand)

    verified_ids = {cid for cid, c in by_id.items() if c.payout_verified}
    bountyhub_candidates, bountyhub_warnings = scout_bountyhub_feed(
        settings=settings,
        existing_ids=verified_ids,
    )
    for cand in bountyhub_candidates:
        _merge_feed_candidate(by_id, cand)

    devpool_candidates, devpool_warnings = scout_devpool_feed(
        github_client=github_client,
        settings=settings,
    )
    for cand in devpool_candidates:
        existing = by_id.get(cand.id)
        if existing is None or (existing.platform == "github_bounty" and not existing.payout_verified):
            by_id[cand.id] = cand

    merged = list(by_id.values())
    counts = ledger.upsert_bounties(merged)
    ledger.generate_dashboard()

    by_platform: dict[str, int] = {}
    verified_priced = 0
    for cand in merged:
        by_platform[cand.platform] = by_platform.get(cand.platform, 0) + 1
        if cand.payout_verified and cand.payout_usd:
            verified_priced += 1

    return {
        "dry_run": dry_run,
        "fetched_total": len(merged),
        "verified_priced": verified_priced,
        "inserted": counts["inserted"],
        "updated": counts["updated"],
        "by_platform": by_platform,
        "warnings": [
            *github_client.warnings,
            *algora_warnings,
            *opire_warnings,
            *bountyhub_warnings,
            *devpool_warnings,
        ],
    }
