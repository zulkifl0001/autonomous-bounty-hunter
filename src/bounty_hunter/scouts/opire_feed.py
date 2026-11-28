"""Direct feed scraper for Opire public reward listings."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import re
from typing import Any

import httpx

from bounty_hunter.config import Settings, is_repo_excluded
from bounty_hunter.models import BountyCandidate
from bounty_hunter.scouts.github_client import GitHubClient
from bounty_hunter.scouts.github_search import issue_dict_to_candidate

OPIRE_REWARDS_API_URL = "https://api.opire.dev/rewards"
OPIRE_HOME_URL = "https://app.opire.dev/home"
GITHUB_ISSUE_URL_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/(\d+)"
)


def _extract_rsc_json_array(html: str, marker: str) -> list[dict[str, Any]]:
    """Extract and parse a Next.js RSC escaped JSON array following `marker`."""
    idx = html.find(marker)
    if idx == -1:
        return []
    start = html.find("[", idx + len(marker))
    if start == -1:
        return []
    tail = html[start : start + 250000].replace('\\"', '"').replace("\\\\", "\\")
    try:
        parsed, _ = json.JSONDecoder().raw_decode(tail)
    except ValueError:
        return []
    return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []


def _parse_opire_reward_items(
    items: list[dict[str, Any]],
    settings: Settings,
) -> list[BountyCandidate]:
    """Normalize a list of Opire reward JSON objects into BountyCandidate models."""
    candidates: list[BountyCandidate] = []
    for item in items:
        if str(item.get("platform") or "GitHub").lower() != "github":
            continue
        project = item.get("project") if isinstance(item.get("project"), dict) else {}
        if project.get("isPublic") is False:
            continue

        url = str(item.get("url") or "")
        match = GITHUB_ISSUE_URL_RE.search(url)
        if not match:
            continue
        repo, num_str = match.group(1), match.group(2)
        issue_num = int(num_str)
        if issue_num <= 0 or is_repo_excluded(repo, settings.filtering.excluded_repos):
            continue

        pending = item.get("pendingPrice") if isinstance(item.get("pendingPrice"), dict) else {}
        raw_val = pending.get("value")
        unit = str(pending.get("unit") or "").upper()
        payout_usd: float | None = None
        if raw_val is not None:
            try:
                num_val = float(raw_val)
                if unit == "USD_CENT":
                    payout_usd = round(num_val / 100.0, 2)
                elif unit == "USD":
                    payout_usd = round(num_val, 2)
            except (TypeError, ValueError):
                payout_usd = None

        payout_verified = bool(payout_usd and payout_usd > 0)
        payout_raw = f"${payout_usd:.2f}" if payout_verified else ""
        claimers = item.get("claimerUsers") if isinstance(item.get("claimerUsers"), list) else []
        trying = item.get("tryingUsers") if isinstance(item.get("tryingUsers"), list) else []
        langs = item.get("programmingLanguages") if isinstance(item.get("programmingLanguages"), list) else []

        created_at = ""
        raw_ts = item.get("createdAt")
        if isinstance(raw_ts, (int, float)) and raw_ts > 0:
            created_at = datetime.fromtimestamp(raw_ts / 1000.0, tz=timezone.utc).isoformat()

        candidates.append(
            BountyCandidate(
                id=f"{repo}#{issue_num}",
                platform="opire",
                repo=repo,
                issue_number=issue_num,
                title=str(item.get("title") or f"Opire reward issue {repo}#{issue_num}"),
                url=f"https://github.com/{repo}/issues/{issue_num}",
                created_at=created_at,
                updated_at=created_at,
                payout_usd=payout_usd,
                payout_currency="USD" if payout_verified else "",
                payout_raw=payout_raw,
                payout_verified=payout_verified,
                claim_model="solve_first",
                attempt_comments=len(claimers) + len(trying),
                repo_language=str(langs[0]) if langs else "",
                status="scouted",
            )
        )
    return candidates


def _parse_opire_initial_rewards(html: str, settings: Settings) -> list[BountyCandidate]:
    """Parse structured reward items embedded in https://app.opire.dev/home."""
    items = _extract_rsc_json_array(html, 'initialRewards\\":')
    if not items:
        items = _extract_rsc_json_array(html, '"initialRewards":')
    return _parse_opire_reward_items(items, settings)


def _hydrate_opire_candidate(
    cand: BountyCandidate,
    issue_data: dict[str, Any] | None,
    settings: Settings,
) -> tuple[BountyCandidate | None, bool]:
    """Validate and enrich an Opire candidate against GitHub issue metadata.

    Returns `(candidate_or_none, should_keep)`: `should_keep` is False when the
    GitHub issue is closed or actually a Pull Request.
    """
    if issue_data is None:
        return cand, True
    if "pull_request" in issue_data:
        return None, False
    if str(issue_data.get("state") or "").strip().lower() != "open":
        return None, False

    hydrated = issue_dict_to_candidate(issue_data, settings, source_hint="opire")
    if hydrated is None:
        return cand, True

    hydrated.platform = "opire"
    if cand.payout_verified and cand.payout_usd:
        hydrated.payout_usd = cand.payout_usd
        hydrated.payout_currency = cand.payout_currency
        hydrated.payout_raw = cand.payout_raw
        hydrated.payout_verified = True
    hydrated.attempt_comments = max(cand.attempt_comments, hydrated.attempt_comments)
    if cand.repo_language and not hydrated.repo_language:
        hydrated.repo_language = cand.repo_language
    return hydrated, True


def scout_opire_feed(
    github_client: GitHubClient,
    settings: Settings,
    existing_ids: set[str] | None = None,
    http_client: httpx.Client | None = None,
    max_hydrate: int = 5,
) -> tuple[list[BountyCandidate], list[str]]:
    """Fetch public Opire bounties from the rewards JSON API, falling back to HTML."""
    warnings: list[str] = []
    known = set(existing_ids or set())
    owns_client = http_client is None
    client = http_client or httpx.Client(
        timeout=12.0,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
    )
    candidates: list[BountyCandidate] = []
    html = ""
    api_items: list[dict[str, Any]] | None = None

    try:
        try:
            api_resp = client.get(OPIRE_REWARDS_API_URL)
            if api_resp.status_code < 400:
                payload = api_resp.json()
                if isinstance(payload, list):
                    api_items = [item for item in payload if isinstance(item, dict)]
                else:
                    warnings.append("Opire rewards API returned non-list payload; falling back to HTML")
            else:
                warnings.append(f"Opire rewards API returned HTTP {api_resp.status_code}; falling back to HTML")
        except (httpx.HTTPError, ValueError) as exc:
            warnings.append(f"Opire rewards API error ({exc}); falling back to HTML")

        if api_items is None:
            resp = client.get(OPIRE_HOME_URL)
            if resp.status_code >= 400:
                warnings.append(f"Opire feed returned HTTP {resp.status_code}")
                return candidates, warnings
            html = resp.text
    except httpx.HTTPError as exc:
        warnings.append(f"Opire feed network error: {exc}")
        return candidates, warnings
    finally:
        if owns_client:
            client.close()

    hydrated = 0
    if api_items is not None:
        for cand in _parse_opire_reward_items(api_items, settings):
            if cand.id in known:
                continue
            known.add(cand.id)
            if hydrated < max_hydrate and (
                github_client.rest_remaining is None or github_client.rest_remaining > 10
            ):
                issue_data = github_client.get_issue(cand.repo, cand.issue_number)
                hydrated += 1
                hydrated_cand, should_keep = _hydrate_opire_candidate(cand, issue_data, settings)
                if not should_keep or hydrated_cand is None:
                    continue
                candidates.append(hydrated_cand)
            else:
                candidates.append(cand)
        return candidates, warnings

    for cand in _parse_opire_initial_rewards(html, settings):
        if cand.id in known:
            continue
        known.add(cand.id)
        candidates.append(cand)

    matches = list(dict.fromkeys(GITHUB_ISSUE_URL_RE.findall(html)))
    for repo, num_str in matches:
        issue_num = int(num_str)
        bounty_id = f"{repo}#{issue_num}"
        if bounty_id in known or is_repo_excluded(repo, settings.filtering.excluded_repos):
            continue
        known.add(bounty_id)

        issue_data = None
        if hydrated < max_hydrate and (
            github_client.rest_remaining is None or github_client.rest_remaining > 10
        ):
            issue_data = github_client.get_issue(repo, issue_num)
            hydrated += 1

        if issue_data is not None:
            if "pull_request" in issue_data or str(issue_data.get("state") or "").strip().lower() != "open":
                continue
            cand = issue_dict_to_candidate(issue_data, settings, source_hint="opire")
            if cand is not None:
                cand.platform = "opire"
                candidates.append(cand)
        else:
            candidates.append(
                BountyCandidate(
                    id=bounty_id,
                    platform="opire",
                    repo=repo,
                    issue_number=issue_num,
                    title=f"Opire reward issue {bounty_id}",
                    url=f"https://github.com/{repo}/issues/{issue_num}",
                    claim_model="solve_first",
                    status="scouted",
                )
            )

    return candidates, warnings
