"""Unit tests for RateLimiter (token-bucket + daily cap), BudgetGuard, and the Google
Places connector's retry-on-5xx/fail-fast-on-4xx behavior (mocked HTTP via `responses`).
"""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock

import pytest
import responses

from ati.connectors.base import BudgetGuard, RateLimitExceeded, RateLimiter
from ati.connectors.google_places import GooglePlacesConnector, _PLACES_TEXT_SEARCH_URL
from ati.core.repository import ApiUsageRepository


async def test_rate_limiter_allows_calls_within_daily_cap():
    limiter = RateLimiter(calls_per_second=1000, calls_per_day=3)
    for _ in range(3):
        await limiter.acquire()
    assert limiter.calls_remaining_today() == 0


async def test_rate_limiter_raises_once_daily_cap_exceeded():
    limiter = RateLimiter(calls_per_second=1000, calls_per_day=1)
    await limiter.acquire()
    with pytest.raises(RateLimitExceeded):
        await limiter.acquire()


async def test_rate_limiter_enforces_minimum_interval_between_calls():
    limiter = RateLimiter(calls_per_second=20, calls_per_day=None)  # ~50ms min interval
    start = time.monotonic()
    await limiter.acquire()
    await limiter.acquire()
    elapsed = time.monotonic() - start
    assert elapsed >= 0.04  # allow a little scheduling slack under the nominal 50ms


def test_budget_guard_blocks_once_cap_would_be_exceeded():
    usage_repo = MagicMock()
    usage_repo.spend_today.return_value = 0.95
    guard = BudgetGuard(usage_repo, daily_budget_usd=1.0)
    assert guard.can_spend(0.04) is True
    assert guard.can_spend(0.10) is False


def test_budget_guard_remaining_today():
    usage_repo = MagicMock()
    usage_repo.spend_today.return_value = 0.3
    guard = BudgetGuard(usage_repo, daily_budget_usd=1.0)
    assert guard.remaining_today() == pytest.approx(0.7)


def test_budget_guard_reservation_prevents_double_spend_of_same_dollar():
    # The race the reservation fixes: with a bare spend_today() check, two calls could both
    # see room before either logged its cost. try_reserve() books against pending atomically,
    # so the second call correctly sees the first's in-flight reservation and is refused.
    usage_repo = MagicMock()
    usage_repo.spend_today.return_value = 0.0
    guard = BudgetGuard(usage_repo, daily_budget_usd=1.0)

    assert guard.try_reserve(0.6) is True   # books 0.6 of pending
    assert guard.try_reserve(0.6) is False  # 0.0 + 0.6 pending + 0.6 = 1.2 > 1.0
    guard.release(0.6)
    assert guard.try_reserve(0.6) is True    # room again once the first reservation clears


def test_budget_guard_reserve_context_manager_releases_on_exit():
    usage_repo = MagicMock()
    usage_repo.spend_today.return_value = 0.0
    guard = BudgetGuard(usage_repo, daily_budget_usd=1.0)

    with guard.reserve(0.9) as granted:
        assert granted is True
        assert guard.try_reserve(0.2) is False  # 0.9 reserved, only 0.1 left
    # Reservation released on exit, so the full budget is available again.
    assert guard.remaining_today() == pytest.approx(1.0)


def test_budget_guard_caches_spend_today_within_ttl():
    # Repeated checks in one burst should hit the DB SUM once, not once per check.
    usage_repo = MagicMock()
    usage_repo.spend_today.return_value = 0.2
    guard = BudgetGuard(usage_repo, daily_budget_usd=1.0)

    guard.can_spend(0.1)
    guard.can_spend(0.1)
    guard.try_reserve(0.1)
    assert usage_repo.spend_today.call_count == 1


def test_budget_guard_release_invalidates_spend_cache():
    # A completed call (release) changes spend_today(), so the next check must re-read it.
    usage_repo = MagicMock()
    usage_repo.spend_today.return_value = 0.2
    guard = BudgetGuard(usage_repo, daily_budget_usd=1.0)

    guard.try_reserve(0.1)  # DB read #1
    guard.release(0.1)      # invalidates the cache
    guard.can_spend(0.1)    # DB read #2
    assert usage_repo.spend_today.call_count == 2


def test_budget_guard_concurrent_reservations_respect_the_cap():
    # 10 threads each try to reserve $0.30 against a $1.00 cap. Exactly three fit
    # (0.90 <= 1.00 < 1.20), regardless of thread scheduling, because try_reserve is
    # lock-guarded - proving the cap can't be overshot under real concurrency.
    usage_repo = MagicMock()
    usage_repo.spend_today.return_value = 0.0
    guard = BudgetGuard(usage_repo, daily_budget_usd=1.0)

    granted: list[bool] = []
    lock = threading.Lock()

    def worker() -> None:
        ok = guard.try_reserve(0.30)
        with lock:
            granted.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(granted) == 3


def _make_places_connector(db) -> GooglePlacesConnector:
    usage_repo = ApiUsageRepository(db)
    budget_guard = BudgetGuard(usage_repo, daily_budget_usd=100.0)
    return GooglePlacesConnector(
        api_key="test-key", enabled=True,
        rate_limiter=RateLimiter(calls_per_second=1000, calls_per_day=None),
        budget_guard=budget_guard, usage_repo=usage_repo,
    )


@responses.activate
async def test_google_places_retries_on_500_then_succeeds(db):
    responses.add(responses.GET, _PLACES_TEXT_SEARCH_URL, status=500)
    responses.add(responses.GET, _PLACES_TEXT_SEARCH_URL, status=500)
    responses.add(
        responses.GET, _PLACES_TEXT_SEARCH_URL, status=200,
        json={"results": [{"name": "Test Co", "formatted_address": "123 Main St", "place_id": "abc"}]},
    )

    connector = _make_places_connector(db)
    results = await connector.search("organic importer sweden")

    assert len(results) == 1
    assert results[0].title == "Test Co"
    assert len(responses.calls) == 3  # two failed attempts, then a retry that succeeded


@responses.activate
async def test_google_places_fails_fast_on_403_without_retrying(db):
    responses.add(responses.GET, _PLACES_TEXT_SEARCH_URL, status=403, json={"error": "forbidden"})

    connector = _make_places_connector(db)
    results = await connector.search("organic importer sweden")

    assert results == []
    assert len(responses.calls) == 1  # no retry attempts wasted on a 4xx


@responses.activate
async def test_google_places_gives_up_after_exhausting_retries_on_persistent_500s(db):
    for _ in range(5):
        responses.add(responses.GET, _PLACES_TEXT_SEARCH_URL, status=500)

    connector = _make_places_connector(db)
    results = await connector.search("organic importer sweden")

    assert results == []
    assert len(responses.calls) == 3  # default_retry_decorator caps at 3 attempts
