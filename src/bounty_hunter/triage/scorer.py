"""Expected-value scoring engine and triage enrichment pipeline."""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any

from bounty_hunter.config import Settings, is_repo_excluded
from bounty_hunter.ledger import Ledger
from bounty_hunter.models import BountyCandidate
from bounty_hunter.scouts.github_client import GitHubClient
from bounty_hunter.scouts.parser import count_attempt_signals, extract_bot_escrow_payout
from bounty_hunter.triage.policy import classify_policy_texts, inspect_repo_policy
from bounty_hunter.triage.stack import inspect_repo_stack

SIMPLE_CUE_WORDS = ("fix", "bug", "typo", "test", "lint", "error", "crash", "cli", "docs")
HEAVY_CUE_WORDS = (
    "refactor",
    "architecture",
    "protocol",
    "consensus",
    "rewrite",
    "migration",
    "compiler",
    "engine",
    "distributed",
)
PROTECTED_STATUSES = {"active", "submitted", "merged", "closed", "disqualified"}
TIME_LABEL_RE = re.compile(
    r"time:\s*<?\s*(\d+)\s*(minute|min|hour|hr|day|week)s?\b",
    re.IGNORECASE,
)


def _extract_label_effort_hours(labels: list[str]) -> float | None:
    """Parse DevPool-style `Time: <X Hours` labels into estimated effort hours."""
    for lbl in labels:
        match = TIME_LABEL_RE.search(lbl)
        if not match:
            continue
        val = int(match.group(1))
        unit = match.group(2).lower()
        if unit in ("minute", "min"):
            hours = val / 60.0
        elif unit in ("hour", "hr"):
            hours = float(val)
        elif unit == "day":
            hours = float(val) * 8.0
        else:
            hours = float(val) * 16.0
        return round(max(1.0, min(24.0, hours)), 1)
    return None


def _parse_iso_datetime(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        normalized = ts.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def score_bounty(
    candidate: BountyCandidate,
    settings: Settings,
    now: datetime | None = None,
) -> BountyCandidate:
    """Score a bounty by Expected Value: (payout_usd * win_probability) / effort_hours."""
    ref_now = now or datetime.now(timezone.utc)
    updated = candidate.model_copy(deep=True)

    if is_repo_excluded(updated.repo, settings.filtering.excluded_repos):
        updated.policy_status = "banned"
        updated.policy_notes = f"Excluded repository in settings: {updated.repo}"
    elif updated.policy_status != "banned":
        local_policy = classify_policy_texts(
            {},
            issue_title=updated.title,
            issue_body=updated.body,
            issue_labels=updated.labels,
        )
        if local_policy.status == "banned":
            updated.policy_status = "banned"
            updated.policy_notes = local_policy.notes

    if updated.policy_status == "banned":
        updated.win_probability = 0.0
        updated.effort_hours = 0.0
        updated.ev_score = 0.0
        updated.status = "disqualified"
        updated.ev_breakdown = {
            "disqualified": True,
            "reason": updated.policy_notes or "repo_ai_policy_banned",
        }
        return updated

    if updated.competing_prs > settings.filtering.max_competing_prs:
        updated.win_probability = 0.0
        updated.effort_hours = 0.0
        updated.ev_score = 0.0
        if updated.status not in ("active", "submitted", "merged", "closed"):
            updated.status = "disqualified"
        updated.ev_breakdown = {
            "disqualified": True,
            "reason": (
                f"crowded_competing_prs ({updated.competing_prs} > "
                f"{settings.filtering.max_competing_prs})"
            ),
            "competing_prs": updated.competing_prs,
        }
        return updated

    prob = 0.50
    comp_penalty = 0.25 * updated.competing_prs
    attempt_penalty = 0.10 * min(updated.attempt_comments, 3)
    assignee_penalty = 0.0 if updated.platform == "expensify" else (0.35 if updated.assignees else 0.0)
    swarm_magnet_penalty = (
        0.30 if updated.comments_count >= settings.filtering.max_comments_swarm_magnet else 0.0
    )
    prob -= comp_penalty + attempt_penalty + assignee_penalty + swarm_magnet_penalty

    testability_bonus = (
        0.15 if updated.stack_profile != "unknown" and len(updated.test_commands) > 0 else 0.0
    )
    prob += testability_bonus

    body_text = updated.body.strip()
    body_len = len(body_text)
    has_structure = (
        "```" in body_text
        or "- [" in body_text
        or "steps" in body_text.lower()
        or "expected" in body_text.lower()
    )
    clarity_adj = 0.0
    if body_len >= 300 and has_structure:
        clarity_adj = 0.10
    elif body_len < 100:
        clarity_adj = -0.15
    prob += clarity_adj

    freshness_adj = 0.0
    updated_dt = _parse_iso_datetime(updated.updated_at)
    if updated_dt is not None:
        age_days = (ref_now - updated_dt).total_seconds() / 86400.0
        if age_days <= 14:
            freshness_adj = 0.05
        elif age_days > 90:
            freshness_adj = -0.20
    prob += freshness_adj

    claim_adj = -0.05 if updated.claim_model == "apply_first" else 0.0
    prob += claim_adj

    win_probability = round(max(0.05, min(0.85, prob)), 3)

    # Effort estimation (clamped 1.0 - 24.0 hours)
    label_effort = _extract_label_effort_hours(updated.labels)
    if label_effort is not None:
        effort_hours = label_effort
    else:
        effort = 4.0
        text_lower = f"{updated.title} {body_text[:1500]}".lower()
        has_simple = any(word in text_lower for word in SIMPLE_CUE_WORDS)
        has_heavy = any(word in text_lower for word in HEAVY_CUE_WORDS)
        if has_heavy:
            effort += 4.0
        elif has_simple:
            effort -= 1.0

        if updated.payout_usd is not None:
            if updated.payout_usd >= 1000:
                effort += 4.0
            elif updated.payout_usd >= 400:
                effort += 2.0
            elif updated.payout_usd <= 100:
                effort -= 1.0

        if body_len > 2500:
            effort += 1.5

        effort_hours = round(max(1.0, min(24.0, effort)), 1)

    below_min_payout = False
    is_fixed_payout = updated.platform in settings.filtering.fixed_payout_platforms
    payout_model_multiplier = (
        settings.filtering.fixed_payout_priority_boost if is_fixed_payout else 1.0
    )
    if updated.payout_usd is None or updated.payout_usd <= 0:
        ev_score = 0.0
        confidence = 0.0
    elif updated.payout_usd < settings.filtering.min_payout_usd:
        ev_score = 0.0
        confidence = 1.0 if updated.payout_verified else 0.7
        below_min_payout = True
    else:
        confidence = 1.0 if updated.payout_verified else 0.7
        ev_score = round(
            (updated.payout_usd * confidence * payout_model_multiplier * win_probability)
            / effort_hours,
            2,
        )

    updated.win_probability = win_probability
    updated.effort_hours = effort_hours
    updated.ev_score = ev_score
    if updated.status not in PROTECTED_STATUSES:
        updated.status = "triaged"

    updated.ev_breakdown = {
        "payout_usd": float(updated.payout_usd or 0.0),
        "payout_verified": bool(updated.payout_verified),
        "fixed_payout": is_fixed_payout,
        "payout_model_multiplier": payout_model_multiplier,
        "below_min_payout": below_min_payout,
        "confidence_multiplier": confidence,
        "win_probability": win_probability,
        "effort_hours": effort_hours,
        "testability_bonus": testability_bonus,
        "clarity_adj": clarity_adj,
        "freshness_adj": freshness_adj,
        "competition_penalty": round(comp_penalty + attempt_penalty + assignee_penalty, 3),
        "swarm_magnet_penalty": swarm_magnet_penalty,
        "claim_adj": claim_adj,
    }
    return updated


def _priority_sort_key(cand: BountyCandidate, settings: Settings) -> tuple[int, int, float, float]:
    is_fixed = 1 if cand.platform in settings.filtering.fixed_payout_platforms else 0
    is_verified = 1 if (cand.payout_verified and cand.payout_usd) else 0
    return (is_fixed, is_verified, cand.ev_score, float(cand.payout_usd or 0.0))


def triage_candidates(
    ledger: Ledger,
    github_client: GitHubClient,
    settings: Settings,
    enrich_top: int = 12,
    verify_limit: int = 50,
) -> dict[str, Any]:
    """Verify live GitHub existence/PR competition, enrich top candidates, and rank by EV."""
    candidates = ledger.list_bounties(statuses=["scouted", "triaged", "active"], order_by_ev=False)
    pre_scored = [score_bounty(c, settings) for c in candidates]
    pre_scored.sort(key=lambda c: _priority_sort_key(c, settings), reverse=True)

    verified_checked = 0
    closed_or_missing = 0
    crowded_disqualified = 0
    banned_count = 0
    enriched_count = 0
    surviving: list[BountyCandidate] = []

    # Pass 1: verify issue existence + real open linked-PR count for priced candidates
    for cand in pre_scored:
        if cand.policy_status == "banned":
            banned_count += 1
            ledger.update_triage(cand)
            continue
        if cand.status in ("disqualified", "closed", "merged"):
            if cand.status == "disqualified":
                crowded_disqualified += 1
            ledger.update_triage(cand)
            continue

        should_verify = (
            verified_checked < verify_limit
            and cand.payout_usd is not None
            and cand.payout_usd >= settings.filtering.min_payout_usd
        )
        if should_verify:
            verified_checked += 1
            gh_state = github_client.verify_issue_status(cand.repo, cand.issue_number)
            if gh_state in ("not_found", "closed"):
                cand.status = "closed"
                cand.ev_score = 0.0
                cand.win_probability = 0.0
                cand.effort_hours = 0.0
                cand.ev_breakdown = {
                    "disqualified": True,
                    "reason": f"github_issue_{gh_state}",
                }
                closed_or_missing += 1
                ledger.update_triage(cand)
                continue

            cand.competing_prs = github_client.count_competing_prs(
                cand.repo,
                cand.issue_number,
                prefer_web=(github_client.token is None),
            )
            cand = score_bounty(cand, settings)
            if cand.status == "disqualified":
                crowded_disqualified += 1
                ledger.update_triage(cand)
                continue

        surviving.append(cand)

    # Pass 2: deep repo policy, stack & comment enrichment on top surviving candidates
    # Use a soft per-repo cap (max 3 in Round 1) so one prolific repo doesn't starve others.
    surviving.sort(key=lambda c: _priority_sort_key(c, settings), reverse=True)
    eligible = [c for c in surviving if c.status not in ("disqualified", "closed", "merged")]
    enrich_ids: set[str] = set()
    repo_counts: dict[str, int] = {}
    deferred: list[BountyCandidate] = []
    for cand in eligible:
        if len(enrich_ids) >= enrich_top:
            break
        key = cand.repo.lower()
        if repo_counts.get(key, 0) < 3:
            enrich_ids.add(cand.id)
            repo_counts[key] = repo_counts.get(key, 0) + 1
        else:
            deferred.append(cand)
    for cand in deferred:
        if len(enrich_ids) >= enrich_top:
            break
        enrich_ids.add(cand.id)

    for cand in surviving:
        if cand.id in enrich_ids:
            meta = github_client.get_repo_meta(cand.repo)
            branch_verified = False
            if meta:
                cand.repo_stars = int(meta.get("stargazers_count") or cand.repo_stars)
                cand.repo_language = str(meta.get("language") or cand.repo_language)
                if meta.get("default_branch"):
                    cand.default_branch = str(meta["default_branch"])
                    branch_verified = True

            if cand.competing_prs == 0 and cand.payout_usd:
                cand.competing_prs = github_client.count_competing_prs(
                    cand.repo,
                    cand.issue_number,
                    prefer_web=(github_client.token is None),
                )

            if cand.comments_count > 0:
                comments = github_client.get_issue_comments(cand.repo, cand.issue_number)
                cand.attempt_comments = count_attempt_signals(comments)
                bot_usd, bot_cur, bot_raw, bot_verified = extract_bot_escrow_payout(
                    comments, crypto_rates=settings.crypto_usd_estimates
                )
                if bot_verified and bot_usd is not None:
                    cand.payout_usd = bot_usd
                    cand.payout_currency = bot_cur
                    cand.payout_raw = bot_raw
                    cand.payout_verified = True

            policy = inspect_repo_policy(
                github_client,
                cand.repo,
                branch=cand.default_branch,
                branch_verified=branch_verified,
                issue_title=cand.title,
                issue_body=cand.body,
                issue_labels=cand.labels,
            )
            cand.policy_status = policy.status
            cand.policy_notes = policy.notes
            cand.pr_template_has_ai_question = policy.pr_template_has_ai_question

            stack = inspect_repo_stack(
                github_client,
                cand.repo,
                branch=cand.default_branch,
                repo_language=cand.repo_language,
                branch_verified=branch_verified,
            )
            cand.stack_profile = stack.stack_profile
            cand.test_commands = stack.test_commands
            enriched_count += 1

        scored = score_bounty(cand, settings)
        if scored.policy_status == "banned":
            banned_count += 1
        elif scored.status == "disqualified":
            crowded_disqualified += 1
        ledger.update_triage(scored)

    ledger.generate_dashboard()
    top = ledger.list_bounties(statuses=["triaged", "active"], order_by_ev=True, limit=10)
    return {
        "total_processed": len(pre_scored),
        "verified_checked": verified_checked,
        "closed_or_missing": closed_or_missing,
        "crowded_disqualified": crowded_disqualified,
        "enriched": enriched_count,
        "banned_disqualified": banned_count,
        "top_ev": [
            {
                "id": item.id,
                "platform": item.platform,
                "payout_usd": item.payout_usd,
                "competing_prs": item.competing_prs,
                "ev_score": item.ev_score,
                "policy_status": item.policy_status,
                "stack_profile": item.stack_profile,
            }
            for item in top[:10]
        ],
        "warnings": list(github_client.warnings),
    }
