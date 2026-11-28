"""Direct feed scraper for public BountyHub bounties."""

from __future__ import annotations

import json
from typing import Any

import httpx

from bounty_hunter.config import Settings, is_repo_excluded
from bounty_hunter.models import BountyCandidate

BOUNTYHUB_API_URL = "https://api.bountyhub.dev/api/bounties"


def _parse_bountyhub_item(item: dict[str, Any], settings: Settings) -> BountyCandidate | None:
    """Normalize a single BountyHub API item, or return None if unactionable/excluded."""
    if not isinstance(item, dict):
        return None
    if item.get("solved") or item.get("claimed") or item.get("retracted") or item.get("isFrozen"):
        return None
    if str(item.get("issueState") or "").strip().lower() != "open":
        return None

    repo = str(item.get("repositoryFullName") or "").strip()
    raw_num = item.get("issueNumber")
    if not repo or raw_num is None:
        return None
    try:
        issue_num = int(raw_num)
    except (TypeError, ValueError):
        return None
    if issue_num <= 0:
        return None
    if is_repo_excluded(repo, settings.filtering.excluded_repos):
        return None

    try:
        payout_usd = float(item.get("totalAmount") or item.get("amount") or 0)
    except (TypeError, ValueError):
        return None
    if payout_usd <= 0:
        return None

    payout_verified = str(item.get("paymentStatus") or "").strip().upper() == "PAID"
    url = str(item.get("htmlURL") or f"https://github.com/{repo}/issues/{issue_num}")
    return BountyCandidate(
        id=f"{repo}#{issue_num}",
        platform="bountyhub",
        repo=repo,
        issue_number=issue_num,
        title=str(item.get("title") or ""),
        url=url,
        body=str(item.get("body") or ""),
        created_at=str(item.get("githubCreatedAt") or item.get("createdAt") or ""),
        updated_at=str(item.get("updatedAt") or ""),
        payout_usd=round(payout_usd, 2),
        payout_currency="USD",
        payout_raw=f"${payout_usd:.2f}",
        payout_verified=payout_verified,
        claim_model="solve_first",
        repo_language=str(item.get("language") or ""),
        status="scouted",
    )


def scout_bountyhub_feed(
    settings: Settings,
    existing_ids: set[str] | None = None,
    http_client: httpx.Client | None = None,
    limit: int = 50,
    pages: int = 2,
) -> tuple[list[BountyCandidate], list[str]]:
    """Fetch open public bounties from https://api.bountyhub.dev/api/bounties."""
    warnings: list[str] = []
    known = set(existing_ids or set())
    owns_client = http_client is None
    client = http_client or httpx.Client(
        timeout=15.0,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0", "Origin": "https://www.bountyhub.dev"},
    )
    candidates: list[BountyCandidate] = []
    raw_items: list[dict[str, Any]] = []

    try:
        for page in range(1, max(1, pages) + 1):
            params = {
                "page": page,
                "limit": limit,
                "filters": json.dumps({"language": "", "repositoryFullName": "", "solved": False}),
                "sort": json.dumps([{"orderBy": "createdAt", "order": "desc"}]),
            }
            resp = client.get(BOUNTYHUB_API_URL, params=params)
            if resp.status_code >= 400:
                warnings.append(f"BountyHub feed returned HTTP {resp.status_code}")
                break
            payload = resp.json()
            page_items = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(page_items, list):
                warnings.append("BountyHub feed returned unexpected payload format")
                break
            raw_items.extend(page_items)
            if not page_items or not bool(payload.get("hasNextPage")):
                break
    except (httpx.HTTPError, ValueError) as exc:
        warnings.append(f"BountyHub feed error: {exc}")
        if not raw_items:
            return candidates, warnings
    finally:
        if owns_client:
            client.close()

    by_id: dict[str, BountyCandidate] = {}
    for item in raw_items:
        cand = _parse_bountyhub_item(item, settings)
        if cand is None or cand.id in known:
            continue
        prev = by_id.get(cand.id)
        # BountyHub can list multiple pledges for the same GitHub issue; keep highest/verified entry
        if prev is None or (cand.payout_verified and not prev.payout_verified) or (
            cand.payout_verified == prev.payout_verified and (cand.payout_usd or 0.0) > (prev.payout_usd or 0.0)
        ):
            by_id[cand.id] = cand

    return list(by_id.values()), warnings
