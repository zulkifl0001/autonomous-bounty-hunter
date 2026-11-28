"""Unit tests for GitHubClient search pacing and secondary rate-limit retry."""

from __future__ import annotations

from unittest.mock import patch

import httpx

from bounty_hunter.scouts.github_client import GitHubClient


def test_pace_search_uses_token_and_unauthenticated_intervals() -> None:
    """_pace_search sleeps for 5.0s with token and 6.5s without token."""
    sleep_calls: list[float] = []
    times = iter([100.0, 100.0, 101.0, 106.0, 200.0, 200.0, 202.0, 208.5])

    with (
        patch("bounty_hunter.scouts.github_client.time.monotonic", side_effect=lambda: next(times)),
        patch("bounty_hunter.scouts.github_client.time.sleep", side_effect=sleep_calls.append),
    ):
        with GitHubClient(token="ghp_test") as gh_auth:
            gh_auth._pace_search()
            gh_auth._pace_search()

        with GitHubClient(token=None) as gh_anon:
            gh_anon._pace_search()
            gh_anon._pace_search()

    assert sleep_calls == [4.0, 4.5]


def test_api_get_search_retries_on_retry_after_header() -> None:
    """403 with Retry-After sleeps for that duration and succeeds on retry."""
    calls = 0
    sleep_calls: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(403, headers={"Retry-After": "30"}, json={"message": "rate limit"})
        return httpx.Response(200, headers={"X-RateLimit-Remaining": "29"}, json={"items": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with patch("bounty_hunter.scouts.github_client.time.sleep", side_effect=sleep_calls.append):
        with GitHubClient(token="ghp_test", client=client, search_interval=0.0) as gh:
            data = gh._api_get("/search/issues", params={"q": "test"}, is_search=True)

    assert data == {"items": []}
    assert calls == 2
    assert sleep_calls == [30.0]
    assert gh.warnings == []


def test_api_get_search_retries_on_x_ratelimit_reset() -> None:
    """403 with X-RateLimit-Remaining=0 sleeps until X-RateLimit-Reset + 1s (capped at 65s)."""
    calls = 0
    sleep_calls: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                403,
                headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1020"},
                json={"message": "API rate limit exceeded"},
            )
        return httpx.Response(200, headers={"X-RateLimit-Remaining": "30"}, json={"items": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with (
        patch("bounty_hunter.scouts.github_client.time.time", return_value=1000.0),
        patch("bounty_hunter.scouts.github_client.time.sleep", side_effect=sleep_calls.append),
    ):
        with GitHubClient(token="ghp_test", client=client, search_interval=0.0) as gh:
            data = gh._api_get("/search/issues", params={"q": "test"}, is_search=True)

    assert data == {"items": []}
    assert calls == 2
    assert sleep_calls == [21.0]
    assert gh.warnings == []


def test_api_get_search_retries_on_secondary_limit_without_retry_after() -> None:
    """403 secondary rate limit without Retry-After sleeps secondary_retry_seconds (60s default)."""
    calls = 0
    sleep_calls: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                403,
                headers={"X-RateLimit-Remaining": "16"},
                json={"message": "You have exceeded a secondary rate limit."},
            )
        return httpx.Response(200, headers={"X-RateLimit-Remaining": "15"}, json={"items": []})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with patch("bounty_hunter.scouts.github_client.time.sleep", side_effect=sleep_calls.append):
        with GitHubClient(token="ghp_test", client=client, search_interval=0.0) as gh:
            data = gh._api_get("/search/issues", params={"q": "test"}, is_search=True)

    assert data == {"items": []}
    assert calls == 2
    assert sleep_calls == [60.0]
    assert gh.warnings == []
