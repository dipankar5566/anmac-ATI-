"""Shared connector infrastructure: the SearchConnector interface every data source
implements, a token-bucket rate limiter with a persisted daily call cap, a tenacity-based
retry decorator, and a shared BudgetGuard so connector + AI spend draw from one daily cap.
"""

from __future__ import annotations

import asyncio
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING

from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

if TYPE_CHECKING:
    from ati.core.models import RawSearchResult
    from ati.core.repository import ApiUsageRepository


class RateLimitExceeded(Exception):
    """Raised when a connector's daily call cap has been reached."""


class RetryableError(Exception):
    """Wrap transient failures (5xx, timeouts) in this to make them eligible for retry,
    while letting 4xx/auth errors propagate immediately without wasting retry attempts."""


def default_retry_decorator():
    """Exponential backoff with jitter, 3 attempts, retried only for transient network errors."""
    return retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential_jitter(initial=1, max=10),
        retry=retry_if_exception_type((ConnectionError, TimeoutError, RetryableError)),
        reraise=True,
    )


class RateLimiter:
    """Token-bucket-style limiter: a minimum interval between calls plus an optional daily
    cap. The daily counter resets on UTC date rollover, not on process restart, since it's
    checked against wall-clock date each call rather than persisted - a full day's worth of
    calls is a low enough ceiling that an app restart mid-day under-counting slightly is an
    acceptable tradeoff for not needing a DB round-trip per rate-limit check."""

    def __init__(self, calls_per_second: float = 2.0, calls_per_day: int | None = None) -> None:
        self.calls_per_second = calls_per_second
        self.calls_per_day = calls_per_day
        self._lock = threading.Lock()
        self._last_call_monotonic = 0.0
        self._day: date = datetime.now(timezone.utc).date()
        self._count_today = 0

    def _reset_if_new_day(self) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self._day:
            self._day = today
            self._count_today = 0

    async def acquire(self) -> None:
        """Wait as needed to respect calls_per_second, then reserve a slot.
        Raises RateLimitExceeded if the daily cap has already been reached."""
        with self._lock:
            self._reset_if_new_day()
            if self.calls_per_day is not None and self._count_today >= self.calls_per_day:
                raise RateLimitExceeded(f"Daily call cap of {self.calls_per_day} reached")
            min_interval = 1.0 / self.calls_per_second if self.calls_per_second > 0 else 0.0
            wait_seconds = self._last_call_monotonic + min_interval - time.monotonic()

        if wait_seconds > 0:
            await asyncio.sleep(wait_seconds)

        with self._lock:
            self._last_call_monotonic = time.monotonic()
            self._count_today += 1

    def calls_remaining_today(self) -> int | None:
        with self._lock:
            self._reset_if_new_day()
            if self.calls_per_day is None:
                return None
            return max(0, self.calls_per_day - self._count_today)


class BudgetGuard:
    """Shared, thread-safe daily USD spend cap across every connector and AI call.

    ApiUsageRepository.spend_today() is the single source of truth for spend that has
    already completed and been logged. On top of that, a `_pending` counter tracks spend
    that has been approved but whose call hasn't finished/logged yet - without it, several
    concurrent calls (the pipeline dispatches connectors via asyncio.gather) could each pass
    a bare `spend_today()` check before any of them recorded its cost, overshooting the cap
    by the number of calls in flight. `reserve()` checks and books against spend + pending
    atomically; the reservation is released once the real cost lands in spend_today().
    """

    # Repeated budget checks in the same burst (the pipeline dispatches many calls back to
    # back) would each run a SQL SUM otherwise. spend_today() only changes when a call logs
    # its cost - which always immediately precedes a release() - so caching it and dropping
    # the cache on release() is exact for this instance; a short TTL bounds staleness from
    # any spend logged by a *different* BudgetGuard sharing the same DB (GUI + Telegram runs).
    _SPEND_CACHE_TTL_S = 1.0

    def __init__(self, usage_repo: "ApiUsageRepository", daily_budget_usd: float) -> None:
        self._repo = usage_repo
        self.daily_budget_usd = daily_budget_usd
        self._pending = 0.0
        self._lock = threading.Lock()
        self._spend_cache: float | None = None
        self._spend_cache_at = 0.0

    def _spend_today_locked(self) -> float:
        """spend_today() with a short-TTL cache. Caller must hold self._lock."""
        now = time.monotonic()
        if self._spend_cache is not None and (now - self._spend_cache_at) < self._SPEND_CACHE_TTL_S:
            return self._spend_cache
        value = self._repo.spend_today()
        self._spend_cache = value
        self._spend_cache_at = now
        return value

    def try_reserve(self, estimated_cost: float) -> bool:
        """Atomically check the budget and, if the cost fits, book it against `_pending`.
        Returns False (reserving nothing) if it wouldn't fit. Every True MUST be paired with
        a release() once the call completes - use the `reserve()` context manager to get
        that pairing automatically."""
        with self._lock:
            if (self._spend_today_locked() + self._pending + estimated_cost) <= self.daily_budget_usd:
                self._pending += estimated_cost
                return True
            return False

    def release(self, estimated_cost: float) -> None:
        """Release a prior reservation - the call has finished and its real cost is now in
        spend_today(), so the pending placeholder is no longer needed. Clamped at zero so a
        stray double-release can't drive pending negative and inflate the effective budget.
        Also invalidates the spend cache, since a completed call just changed spend_today()."""
        with self._lock:
            self._pending = max(0.0, self._pending - estimated_cost)
            self._spend_cache = None

    @contextmanager
    def reserve(self, estimated_cost: float) -> Iterator[bool]:
        """Context manager wrapping try_reserve/release: `with guard.reserve(cost) as ok:`
        yields whether the reservation was granted, and always releases it on exit (whether
        the call succeeded, failed, or returned early). The lock is only held during the
        reserve and release, never across the yielded call, so this never serializes I/O."""
        granted = self.try_reserve(estimated_cost)
        try:
            yield granted
        finally:
            if granted:
                self.release(estimated_cost)

    def can_spend(self, estimated_cost: float) -> bool:
        """Non-reserving check (pre-run estimates, warnings). Accounts for pending so it
        reflects in-flight spend too, but books nothing - use reserve() to actually gate a
        call, or two concurrent can_spend() callers can still both see room for the same
        dollar."""
        with self._lock:
            return (self._spend_today_locked() + self._pending + estimated_cost) <= self.daily_budget_usd

    def spent_today(self) -> float:
        with self._lock:
            return self._spend_today_locked()

    def remaining_today(self) -> float:
        with self._lock:
            return max(0.0, self.daily_budget_usd - self._spend_today_locked() - self._pending)


class SearchConnector(ABC):
    """Common interface every lead-discovery data source implements. Registered connectors
    (see ati.connectors.registry) are resolved by name from AppSettings.enabled_connectors
    at pipeline run time, so adding a new source never requires touching the pipeline."""

    name: str = "base"

    def __init__(self, rate_limiter: RateLimiter, budget_guard: BudgetGuard) -> None:
        self.rate_limiter = rate_limiter
        self.budget_guard = budget_guard

    @abstractmethod
    def is_configured(self) -> bool:
        """Whether this connector has everything it needs (API key, and for optional
        connectors like Google Places, an explicit enable flag) to be used."""

    @property
    @abstractmethod
    def estimated_cost_per_call(self) -> float:
        """Approximate USD cost of one call, used for both the BudgetGuard check and the
        Search page's pre-run cost estimate."""

    @abstractmethod
    async def search(self, query: str, max_results: int = 10) -> list["RawSearchResult"]:
        """Run one search query and return raw hits. Must never raise for expected failure
        modes (missing config, exhausted budget, network errors) - return an empty list and
        log instead, so one connector's failure doesn't abort the whole pipeline run."""
