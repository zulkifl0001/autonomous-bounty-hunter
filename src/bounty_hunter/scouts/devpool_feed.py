"""Direct feed scraper for Ubiquity DevPool directory bounties."""

from __future__ import annotations

import re
from typing import Any

from bounty_hunter.config import Settings, is_repo_excluded
from bounty_hunter.models import BountyCandidate
from bounty_hunter.scouts.github_client import GitHubClient

DEVPOOL_REPO = "ubiquity/devpool-directory"
GITHUB_ISSUE_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/(\d+)"
)
PRICE_LABEL_RE = re.compile(
    r"price:\s*\$?(\d+(?:\.\d+)?)\s*(usd|usdc|dai|wxdai)?\b",
    re.IGNORECASE,
)
LOCKED_COMMENT_PHRASES: tuple[str, ...] = (
    "external contributors are not eligible",
    "core team member",
    "administrator to start this task",
)
TIME_LABEL_RANK: tuple[tuple[str, int], ...] = (
    ("<15 minutes", 1),
    ("<30 minutes", 2),
    ("<1 hour", 3),
    ("<2 hours", 4),
    ("<4 hours", 5),
    ("<1 day", 6),
    ("<1 week", 7),
)


def _parse_devpool_price(labels: list[str]) -> tuple[float | None, str, str]:
    """Extract USD payout from DevPool `Price: X USD` labels."""
    for lbl in labels:
        match = PRICE_LABEL_RE.search(lbl)
        if not match:
            continue
        try:
            amount = float(match.group(1))
        except (TypeError, ValueError):
            continue
        if amount <= 0:
            continue
        currency = (match.group(2) or "USD").upper()
        return round(amount, 2), currency, lbl
    return None, "USD", ""


def _devpool_sort_key(cand: BountyCandidate) -> tuple[int, float]:
    """Prioritize quick, high-payout DevPool tasks for upstream hydration."""
    labels_lower = " ".join(cand.labels).lower()
    time_rank = 99
    for token, rank in TIME_LABEL_RANK:
        if token in labels_lower:
            time_rank = rank
            break
    return (time_rank, -float(cand.payout_usd or 0.0))


def _parse_devpool_item(item: dict[str, Any], settings: Settings) -> BountyCandidate | None:
    """Normalize a single ubiquity/devpool-directory issue into a BountyCandidate."""
    if not isinstance(item, dict) or "pull_request" in item:
        return None
    if str(item.get("state") or "open").strip().lower() != "open":
        return None

    labels = [
        str(lbl.get("name") or "").strip()
        for lbl in (item.get("labels") or [])
        if isinstance(lbl, dict) and lbl.get("name")
    ]
    amount, currency, raw_label = _parse_devpool_price(labels)
    if amount is None or amount <= 0:
        return None

    body = str(item.get("body") or "")
    match = GITHUB_ISSUE_URL_RE.search(body)
    if not match:
        return None
    repo = match.group(1)
    try:
        issue_num = int(match.group(2))
    except (TypeError, ValueError):
        return None
    if not repo or issue_num <= 0 or is_repo_excluded(repo, settings.filtering.excluded_repos):
        return None

    return BountyCandidate(
        id=f"{repo}#{issue_num}",
        platform="devpool",
        repo=repo,
        issue_number=issue_num,
        title=str(item.get("title") or f"DevPool bounty {repo}#{issue_num}"),
        url=f"https://github.com/{repo}/issues/{issue_num}",
        labels=labels,
        created_at=str(item.get("created_at") or ""),
        updated_at=str(item.get("updated_at") or ""),
        payout_usd=amount,
        payout_currency=currency,
        payout_raw=raw_label,
        payout_verified=True,
        claim_model="solve_first",
        status="scouted",
    )


def scout_devpool_feed(
    github_client: GitHubClient,
    settings: Settings,
    existing_ids: set[str] | None = None,
    pages: int = 2,
    max_hydrate: int = 25,
) -> tuple[list[BountyCandidate], list[str]]:
    """Fetch priced open tasks from ubiquity/devpool-directory and hydrate upstream issues."""
    warnings: list[str] = []
    known = set(existing_ids or set())
    parsed_by_id: dict[str, BountyCandidate] = {}

    for page in range(1, max(1, pages) + 1):
        data = github_client._api_get(
            f"/repos/{DEVPOOL_REPO}/issues",
            params={"state": "open", "per_page": 100, "page": page},
        )
        if not isinstance(data, list):
            if page == 1:
                warnings.append("DevPool directory fetch returned non-list or failed")
            break
        if not data:
            break

        for item in data:
            cand = _parse_devpool_item(item, settings)
            if cand is None or cand.id in known or cand.id in parsed_by_id:
                continue
            parsed_by_id[cand.id] = cand

        if len(data) < 100:
            break

    ordered = sorted(parsed_by_id.values(), key=_devpool_sort_key)
    candidates: list[BountyCandidate] = []
    hydrated = 0

    for cand in ordered:
        if hydrated < max_hydrate and (
            github_client.rest_remaining is None or github_client.rest_remaining > 20
        ):
            issue_data = github_client.get_issue(cand.repo, cand.issue_number)
            hydrated += 1
            if issue_data is not None:
                if "pull_request" in issue_data:
                    continue
                if str(issue_data.get("state") or "").strip().lower() != "open":
                    continue
                if issue_data.get("assignees"):
                    continue
                if int(issue_data.get("comments") or 0) > 0 and (
                    github_client.rest_remaining is None or github_client.rest_remaining > 20
                ):
                    comments = github_client.get_issue_comments(cand.repo, cand.issue_number, per_page=10)
                    comment_blob = "\n".join(str(c.get("body") or "") for c in comments).lower()
                    if any(phrase in comment_blob for phrase in LOCKED_COMMENT_PHRASES):
                        continue

                upstream_labels = [
                    str(lbl.get("name") or "").strip()
                    for lbl in (issue_data.get("labels") or [])
                    if isinstance(lbl, dict) and lbl.get("name")
                ]
                dir_meta_labels = [
                    lbl
                    for lbl in cand.labels
                    if lbl.lower().startswith(("price:", "time:", "priority:"))
                ]
                merged_labels = list(dict.fromkeys([*upstream_labels, *dir_meta_labels]))

                cand.title = str(issue_data.get("title") or cand.title)
                cand.body = str(issue_data.get("body") or cand.body)
                cand.created_at = str(issue_data.get("created_at") or cand.created_at)
                cand.updated_at = str(issue_data.get("updated_at") or cand.updated_at)
                cand.comments_count = int(issue_data.get("comments") or 0)
                cand.author = str((issue_data.get("user") or {}).get("login") or "")
                cand.labels = merged_labels

        candidates.append(cand)

    return candidates, warnings
