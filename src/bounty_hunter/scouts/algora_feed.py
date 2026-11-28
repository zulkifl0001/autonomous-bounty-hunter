"""Direct feed scraper for public Algora bounties."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from bounty_hunter.config import Settings, is_repo_excluded
from bounty_hunter.models import BountyCandidate

ALGORA_TRPC_URL = "https://console.algora.io/api/trpc/bounty.list"
ISSUE_URL_RE = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/(\d+)")


def _parse_algora_item(item: dict[str, Any], settings: Settings) -> BountyCandidate | None:
    """Normalize a single Algora tRPC bounty item, or return None if unactionable/excluded."""
    if not isinstance(item, dict):
        return None
    status = str(item.get("status") or "open").strip().lower()
    if status not in ("open", "active"):
        return None

    task = item.get("task") if isinstance(item.get("task"), dict) else {}
    url = str(task.get("url") or item.get("url") or "")
    repo = ""
    issue_num = 0
    match = ISSUE_URL_RE.search(url)
    if match:
        repo, issue_num = match.group(1), int(match.group(2))
    else:
        owner = str(task.get("repo_owner") or "").strip()
        name = str(task.get("repo_name") or "").strip()
        repo = f"{owner}/{name}" if owner and name else str(task.get("repo") or "").strip()
        try:
            issue_num = int(task.get("number") or item.get("issue_number") or 0)
        except (TypeError, ValueError):
            issue_num = 0

    if not repo or issue_num <= 0 or is_repo_excluded(repo, settings.filtering.excluded_repos):
        return None

    reward = item.get("reward") if isinstance(item.get("reward"), dict) else {}
    raw_amount = reward.get("amount") if reward.get("amount") is not None else item.get("amount")
    try:
        cents = float(raw_amount)
    except (TypeError, ValueError):
        return None
    if cents <= 0:
        return None
    payout_usd = round(cents / 100.0, 2)

    return BountyCandidate(
        id=f"{repo}#{issue_num}",
        platform="algora",
        repo=repo,
        issue_number=issue_num,
        title=str(task.get("title") or item.get("title") or f"Algora bounty {repo}#{issue_num}"),
        url=url or f"https://github.com/{repo}/issues/{issue_num}",
        body=str(task.get("body") or ""),
        created_at=str(item.get("created_at") or ""),
        updated_at=str(item.get("updated_at") or ""),
        payout_usd=payout_usd,
        payout_currency=str(reward.get("currency") or "USD").upper(),
        payout_raw=f"${payout_usd:.2f}",
        payout_verified=True,
        claim_model="solve_first",
        status="scouted",
    )


def scout_algora_feed(
    settings: Settings,
    existing_ids: set[str] | None = None,
    http_client: httpx.Client | None = None,
    limit: int = 50,
) -> tuple[list[BountyCandidate], list[str]]:
    """Fetch open public bounties from Algora's tRPC endpoint."""
    warnings: list[str] = []
    known = set(existing_ids or set())
    owns_client = http_client is None
    client = http_client or httpx.Client(
        timeout=12.0,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0"},
    )
    candidates: list[BountyCandidate] = []
    params = {
        "batch": "1",
        "input": json.dumps({"0": {"json": {"limit": limit, "status": "open"}}}),
    }

    try:
        resp = client.get(ALGORA_TRPC_URL, params=params)
        if resp.status_code >= 400:
            warnings.append(f"Algora feed returned HTTP {resp.status_code}")
            return candidates, warnings
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        warnings.append(f"Algora feed error: {exc}")
        return candidates, warnings
    finally:
        if owns_client:
            client.close()

    items: list[dict[str, Any]] = []
    if isinstance(payload, list) and payload:
        first = payload[0]
        if isinstance(first, dict):
            data_json = ((first.get("result") or {}).get("data") or {}).get("json") or {}
            raw_items = data_json.get("items")
            if isinstance(raw_items, list):
                items = raw_items

    for raw in items:
        cand = _parse_algora_item(raw, settings)
        if cand is None or cand.id in known:
            continue
        known.add(cand.id)
        candidates.append(cand)

    return candidates, warnings
