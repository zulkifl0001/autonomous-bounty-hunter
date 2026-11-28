"""Parsers for payout extraction, bounty platform detection, and competition signals."""

from __future__ import annotations

import re
from typing import Any

FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
USD_DOLLAR_RE = re.compile(
    r"(?<![A-Za-z0-9_\\])\$(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?([KkMm])?(?![A-Za-z0-9_])"
)
CURRENCY_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(USD|USDC|USDT|DAI|ETH|SOL|STRK)\b",
    re.IGNORECASE,
)
BOUNTY_CONTEXT_RE = re.compile(
    r"\b(?:bounty|reward|prize|grant|payout|earn|algora|opire|polar|onlydust|funded|funding)\b|[💎💵💰🏆]",
    re.IGNORECASE,
)
ATTEMPT_SIGNAL_RE = re.compile(
    r"(?:^|\s)(?:/attempt|/try|/claim)\b|"
    r"\b(?:i(?:'|’)d like to work on|working on this|can i take this|assign(?:ed)?(?: this)? to me|taking this issue)\b",
    re.IGNORECASE,
)

DEFAULT_CRYPTO_RATES: dict[str, float] = {
    "USDC": 1.0,
    "USDT": 1.0,
    "DAI": 1.0,
    "USD": 1.0,
    "ETH": 2500.0,
    "SOL": 150.0,
    "STRK": 0.5,
}
VERIFIED_ESCROW_BOTS: frozenset[str] = frozenset(
    {"algora-pbc[bot]", "algora-io[bot]", "opire-bot[bot]", "polar-sh[bot]"}
)


def strip_fenced_code_blocks(text: str) -> str:
    """Remove fenced markdown code blocks so shell snippets or JSON logs don't fake payouts."""
    return FENCED_CODE_RE.sub(" ", text or "")


def _is_plausible_amount(usd_value: float, context_snippet: str) -> bool:
    if usd_value < 5.0:
        return False
    if usd_value > 50_000.0 and not BOUNTY_CONTEXT_RE.search(context_snippet):
        return False
    return True


def _scan_text_candidates(
    text: str,
    rates: dict[str, float],
    source_weight: int,
) -> list[tuple[int, bool, float, str, str]]:
    """Return candidate tuples: (priority, has_bounty_context, usd_value, currency, raw)."""
    results: list[tuple[int, bool, float, str, str]] = []
    if not text:
        return results

    for match in USD_DOLLAR_RE.finditer(text):
        whole = match.group(1).replace(",", "")
        frac = match.group(2)
        suffix = match.group(3)
        num = float(f"{whole}.{frac}" if frac else whole)
        if suffix:
            num *= 1000.0 if suffix.lower() == "k" else 1_000_000.0
        start = max(0, match.start() - 50)
        end = min(len(text), match.end() + 50)
        window = text[start:end]
        if not _is_plausible_amount(num, window):
            continue
        has_ctx = bool(BOUNTY_CONTEXT_RE.search(window))
        results.append((source_weight + (2 if has_ctx else 0), has_ctx, num, "USD", match.group(0)))

    for match in CURRENCY_CODE_RE.finditer(text):
        num = float(match.group(1).replace(",", ""))
        currency = match.group(2).upper()
        rate = rates.get(currency, 1.0)
        usd_val = round(num * rate, 2)
        start = max(0, match.start() - 50)
        end = min(len(text), match.end() + 50)
        window = text[start:end]
        if not _is_plausible_amount(usd_val, window):
            continue
        has_ctx = bool(BOUNTY_CONTEXT_RE.search(window))
        results.append(
            (source_weight + (2 if has_ctx else 0), has_ctx, usd_val, currency, match.group(0))
        )

    return results


def extract_payout(
    title: str,
    body: str,
    labels: list[str] | None = None,
    crypto_rates: dict[str, float] | None = None,
) -> tuple[float | None, str, str, bool]:
    """Extract payout USD estimate, currency, raw string, and verification flag."""
    rates = {**DEFAULT_CRYPTO_RATES, **(crypto_rates or {})}
    label_text = " | ".join(labels or [])
    clean_body = strip_fenced_code_blocks(body)

    candidates: list[tuple[int, bool, float, str, str]] = []
    # Title and labels carry high intrinsic confidence
    for prio, has_ctx, usd, cur, raw in _scan_text_candidates(title or "", rates, source_weight=10):
        candidates.append((prio, True, usd, cur, raw))
    for prio, has_ctx, usd, cur, raw in _scan_text_candidates(label_text, rates, source_weight=9):
        candidates.append((prio, True, usd, cur, raw))
    candidates.extend(_scan_text_candidates(clean_body, rates, source_weight=5))

    if not candidates:
        return None, "USD", "", False

    # Prefer highest priority (title/labels/bounty-context body), then higher credible payout
    candidates.sort(key=lambda item: (item[0], item[2]), reverse=True)
    _, verified, usd_value, currency, raw_match = candidates[0]
    return round(usd_value, 2), currency, raw_match, verified


def detect_platform(
    title: str,
    body: str,
    labels: list[str] | None = None,
    source_hint: str = "",
) -> tuple[str, str]:
    """Infer bounty platform and claim model ('solve_first' or 'apply_first')."""
    joined = " ".join([title or "", body or "", " ".join(labels or []), source_hint]).lower()
    label_lower = [lbl.lower() for lbl in (labels or [])]

    if source_hint == "paraspell" or "paraspell/xcm-tools" in joined:
        return "paraspell", "apply_first"
    if source_hint == "devpool" or "devpool-directory" in joined or any(lbl.startswith("price:") for lbl in label_lower):
        return "devpool", "solve_first"
    if source_hint == "expensify" or "expensify/app" in joined:
        return "expensify", "apply_first"
    if source_hint == "issuehunt" or "issuehunt" in joined:
        return "issuehunt", "solve_first"
    if "algora.io" in joined or "algora" in joined or any("💎 bounty" in lbl for lbl in label_lower):
        return "algora", "solve_first"
    if "opire.dev" in joined or "opire" in joined or "/try" in (body or "").lower():
        return "opire", "solve_first"
    if "polar.sh" in joined or any("polar" in lbl or "fund" == lbl for lbl in label_lower):
        return "polar", "solve_first"
    if "onlydust.com" in joined or "onlydust" in joined or source_hint == "onlydust":
        return "onlydust", "apply_first"
    if "bountyhub" in joined or source_hint == "bountyhub":
        return "bountyhub", "solve_first"
    return "github_bounty", "solve_first"


def extract_bot_escrow_payout(
    comments: list[dict[str, Any]],
    crypto_rates: dict[str, float] | None = None,
) -> tuple[float | None, str, str, bool]:
    """Extract authoritative escrowed payout from verified bounty bot comments."""
    rates = {**DEFAULT_CRYPTO_RATES, **(crypto_rates or {})}
    for comment in comments:
        user = comment.get("user") or {}
        login = str(user.get("login", "")).strip().lower()
        if login not in VERIFIED_ESCROW_BOTS and "algora" not in login:
            continue
        clean_body = strip_fenced_code_blocks(comment.get("body") or "")
        matches: list[tuple[float, str, str]] = []
        for match in USD_DOLLAR_RE.finditer(clean_body):
            whole = match.group(1).replace(",", "")
            frac = match.group(2)
            suffix = match.group(3)
            num = float(f"{whole}.{frac}" if frac else whole)
            if suffix:
                num *= 1000.0 if suffix.lower() == "k" else 1_000_000.0
            if num > 0.0:
                matches.append((round(num, 2), "USD", match.group(0)))

        for match in CURRENCY_CODE_RE.finditer(clean_body):
            num = float(match.group(1).replace(",", ""))
            currency = match.group(2).upper()
            usd_val = round(num * rates.get(currency, 1.0), 2)
            if usd_val > 0.0:
                matches.append((usd_val, currency, match.group(0)))

        if matches:
            usd_val, currency, raw_match = matches[0]
            return usd_val, currency, raw_match, True

    return None, "USD", "", False


def count_attempt_signals(comments: list[dict[str, Any]]) -> int:
    """Count non-bot comments claiming or requesting assignment on an issue."""
    count = 0
    for comment in comments:
        user = comment.get("user") or {}
        user_type = str(user.get("type", "")).lower()
        login = str(user.get("login", "")).lower()
        if user_type == "bot" or login.endswith("[bot]"):
            continue
        body = comment.get("body") or ""
        if ATTEMPT_SIGNAL_RE.search(body):
            count += 1
    return count
