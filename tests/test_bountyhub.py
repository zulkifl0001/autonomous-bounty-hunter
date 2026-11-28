"""Unit tests for the BountyHub live JSON feed scout."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from bounty_hunter.config import load_settings
from bounty_hunter.scouts.bountyhub_feed import scout_bountyhub_feed


def test_bountyhub_feed_parses_open_and_filters_claimed_and_excluded() -> None:
    settings = load_settings(Path(__file__).resolve().parents[1])
    sample_payload = {
        "data": [
            {
                "id": "b1",
                "title": "Basic TX support",
                "htmlURL": "https://github.com/gqrx-sdr/gqrx/issues/1336",
                "body": "Implement TX",
                "language": "C++",
                "repositoryFullName": "gqrx-sdr/gqrx",
                "issueNumber": 1336,
                "issueState": "open",
                "claimed": False,
                "retracted": False,
                "solved": False,
                "isFrozen": False,
                "paymentStatus": "PAID",
                "totalAmount": 420.0,
                "githubCreatedAt": "2026-10-30T00:00:00Z",
                "updatedAt": "2026-10-30T00:00:00Z",
            },
            {
                "id": "b2",
                "title": "SoapyRemote crash",
                "htmlURL": "https://github.com/gqrx-sdr/gqrx/issues/1445",
                "body": "Fix crash",
                "language": "C++",
                "repositoryFullName": "gqrx-sdr/gqrx",
                "issueNumber": 1445,
                "issueState": "open",
                "claimed": False,
                "retracted": False,
                "solved": False,
                "isFrozen": False,
                "paymentStatus": "PROMISED",
                "totalAmount": 160.0,
                "githubCreatedAt": "2026-10-30T00:00:00Z",
                "updatedAt": "2026-10-30T00:00:00Z",
            },
            {
                "id": "b3",
                "title": "Already claimed bounty",
                "htmlURL": "https://github.com/org/claimed/issues/9",
                "body": "Claimed",
                "language": "TypeScript",
                "repositoryFullName": "org/claimed",
                "issueNumber": 9,
                "issueState": "open",
                "claimed": True,
                "retracted": False,
                "solved": False,
                "isFrozen": False,
                "paymentStatus": "PAID",
                "totalAmount": 200.0,
            },
            {
                "id": "b4",
                "title": "Excluded NSFW bounty",
                "htmlURL": "https://github.com/SPLURT-Station/S.P.L.U.R.T-tg/issues/31",
                "body": "Excluded",
                "language": "DM",
                "repositoryFullName": "SPLURT-Station/S.P.L.U.R.T-tg",
                "issueNumber": 31,
                "issueState": "open",
                "claimed": False,
                "retracted": False,
                "solved": False,
                "isFrozen": False,
                "paymentStatus": "PAID",
                "totalAmount": 175.0,
            },
        ],
        "hasNextPage": False,
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=sample_payload)

    with httpx.Client(transport=httpx.MockTransport(_handler)) as client:
        cands, warnings = scout_bountyhub_feed(settings, http_client=client)

    assert warnings == []
    assert [c.id for c in cands] == ["gqrx-sdr/gqrx#1336", "gqrx-sdr/gqrx#1445"]

    paid = cands[0]
    assert paid.platform == "bountyhub"
    assert paid.payout_usd == 420.0
    assert paid.payout_verified is True

    promised = cands[1]
    assert promised.platform == "bountyhub"
    assert promised.payout_usd == 160.0
    assert promised.payout_verified is False
