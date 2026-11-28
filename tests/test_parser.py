"""Unit tests for payout parsing, platform detection, and competition signals."""

from bounty_hunter.scouts.parser import (
    count_attempt_signals,
    detect_platform,
    extract_bot_escrow_payout,
    extract_payout,
)


def test_extract_payout_usd_and_commas() -> None:
    usd, cur, raw, verified = extract_payout(
        title="[$1,250] Fix distributed lock starvation",
        body="See details below.",
        labels=["💎 Bounty"],
    )
    assert usd == 1250.0
    assert cur == "USD"
    assert raw == "$1,250"
    assert verified is True


def test_extract_payout_crypto_conversion() -> None:
    usd, cur, _, verified = extract_payout(
        title="Implement verifier module",
        body="Reward: 500 USDC upon merge. Also works with 0.2 ETH bonus.",
        labels=["onlydust"],
        crypto_rates={"USDC": 1.0, "ETH": 2500.0},
    )
    assert usd == 500.0
    assert cur in ("USDC", "ETH")
    assert verified is True


def test_extract_payout_ignores_shell_vars_and_code_blocks() -> None:
    body = (
        "Run this command:\n"
        "```bash\n"
        "echo $HOME $0 $1\n"
        "export PRICE=$9999\n"
        "```\n"
        "Error happens when `$0` is empty and cost is $2."
    )
    usd, _, _, verified = extract_payout(
        title="Fix startup crash",
        body=body,
        labels=["bug"],
    )
    assert usd is None
    assert verified is False


def test_extract_payout_ignores_uncorroborated_huge_number() -> None:
    usd, _, _, _ = extract_payout(
        title="Memory allocation report",
        body="Total market cap in simulation was $500,000 before overflow.",
        labels=[],
    )
    assert usd is None


def test_extract_payout_badges_for_algora_opire_polar() -> None:
    algora = extract_payout("Fix bug", "💎 **$250** bounty via Algora", [])
    opire = extract_payout("Fix bug", "Opire reward of **$75** created by @alice", [])
    polar = extract_payout("Fix bug", "Funding goal $300 on polar.sh", ["fund"])
    assert algora[0] == 250.0 and algora[3] is True
    assert opire[0] == 75.0 and opire[3] is True
    assert polar[0] == 300.0 and polar[3] is True


def test_detect_platform_and_claim_model() -> None:
    assert detect_platform("Fix", "algora.io/challenges", ["💎 Bounty"]) == ("algora", "solve_first")
    assert detect_platform("Fix", "Comment /try on opire.dev", []) == ("opire", "solve_first")
    assert detect_platform("Fix", "Fund via polar.sh", []) == ("polar", "solve_first")
    assert detect_platform("Fix", "Apply on app.onlydust.com", []) == ("onlydust", "apply_first")
    assert detect_platform("Fix", "Generic issue", ["bounty"]) == ("github_bounty", "solve_first")


def test_count_attempt_signals_ignores_bots() -> None:
    comments = [
        {"user": {"login": "algora-pbc[bot]", "type": "Bot"}, "body": "Use /attempt #1 to claim"},
        {"user": {"login": "dev1", "type": "User"}, "body": "/attempt #1"},
        {"user": {"login": "dev2", "type": "User"}, "body": "I'd like to work on this issue"},
        {"user": {"login": "dev3", "type": "User"}, "body": "Any update on reproduction steps?"},
    ]
    assert count_attempt_signals(comments) == 2


def test_extract_payout_k_and_m_multipliers() -> None:
    usd_10k, cur, raw, verified = extract_payout(
        title="Bounty task",
        body="Reward pool",
        labels=["💎 Bounty", "$10K"],
    )
    assert usd_10k == 10000.0
    assert cur == "USD"
    assert raw == "$10K"
    assert verified is True

    usd_1500, _, _, _ = extract_payout("Reward: $1.5k bounty", "", [])
    assert usd_1500 == 1500.0


def test_extract_bot_escrow_payout() -> None:
    comments_90 = [
        {"user": {"login": "human", "type": "User"}, "body": "I want $999"},
        {"user": {"login": "algora-pbc[bot]", "type": "Bot"}, "body": "## 💎 $90 bounty\nComment `/attempt #859`"},
    ]
    assert extract_bot_escrow_payout(comments_90) == (90.0, "USD", "$90", True)

    comments_100 = [
        {"user": {"login": "algora-pbc[bot]", "type": "Bot"}, "body": "💎 **$100.00** bounty created"},
    ]
    assert extract_bot_escrow_payout(comments_100) == (100.0, "USD", "$100.00", True)

    comments_micro = [
        {"user": {"login": "algora-pbc[bot]", "type": "Bot"}, "body": "## 💎 $1 bounty"},
    ]
    assert extract_bot_escrow_payout(comments_micro) == (1.0, "USD", "$1", True)

    comments_none = [
        {"user": {"login": "human", "type": "User"}, "body": "$500 bounty"},
    ]
    assert extract_bot_escrow_payout(comments_none) == (None, "USD", "", False)
