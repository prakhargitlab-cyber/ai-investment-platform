"""Deterministic fixtures: bounded Yahoo requests per ETF, partial history, and honest failure classes."""
from datetime import datetime, time as day_time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.etf_full_universe import (
    ETF_MAX_HISTORY_WINDOWS, ETF_PROVIDER_NO_DATA_REASON, _ensure_etf_history,
)
from app.etf_history import ETF_HISTORY_TARGET_DAYS, ETF_HISTORY_WINDOW_DAYS
from app.market_sessions import completed_sessions
from app.models import MarketPriceObservation
from test_radar_history_remediation import META, NOW, checkpoint, etf_bar, etf_repo, compatible_etf_dispatch  # noqa: F401


def sessions(repo, start, end):
    schedules = repo.persistence.load_market_schedules({"NSE"})
    return [d for d, _ in completed_sessions("NSE", schedules, [], start, end, NOW)]


def observation(day):
    return MarketPriceObservation(instrument_id=UUID(META["globalInstrumentId"]),
        observed_at=datetime.combine(day, day_time.min, timezone.utc), price=Decimal("100"), currency="INR",
        provider="YAHOO_FINANCE", source_url="https://finance.yahoo.com/quote/TESTETF.NS/history",
        retrieved_at=NOW)


def provider_serving(repo, available_from=None):
    """Fixture provider: returns one close per real NSE session in the range, never before available_from."""
    async def closes(instrument, *, start, end, **kwargs):
        days = sessions(repo, start.date(), end.date())
        return [observation(d) for d in days if available_from is None or d >= available_from]
    return SimpleNamespace(closes=AsyncMock(side_effect=closes))


def calls(provider):
    return [(c.kwargs["start"].date(), c.kwargs["end"].date()) for c in provider.closes.await_args_list]


@pytest.mark.asyncio
async def test_five_year_history_onboards_from_valid_fixture_within_window_bound(etf_repo):
    cp = await checkpoint(etf_repo)
    provider = provider_serving(etf_repo)
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=provider)
    expected = sessions(etf_repo, (NOW - timedelta(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    stored = etf_repo.persistence.load_daily_market_bars({UUID(META["globalInstrumentId"])})
    assert result["status"] == "SUCCESS_WITH_DATA"
    assert result["observations"] == len(stored) == len(expected) > 1000
    assert result["windows_requested"] == provider.closes.await_count <= ETF_MAX_HISTORY_WINDOWS
    assert "coverage" not in result  # complete: nothing is flagged partial
    assert all((end - start).days <= ETF_HISTORY_WINDOW_DAYS for start, end in calls(provider))


@pytest.mark.asyncio
async def test_isolated_gaps_cost_at_most_the_window_bound_not_one_request_per_gap(etf_repo):
    cp = await checkpoint(etf_repo)
    days = sessions(etf_repo, (NOW - timedelta(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    present = [d for i, d in enumerate(days) if i % 10 != 0]  # ~180 isolated one-session gaps
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in present])
    provider = provider_serving(etf_repo)
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=provider)
    assert 0 < provider.closes.await_count <= ETF_MAX_HISTORY_WINDOWS
    assert result["windows_requested"] == provider.closes.await_count
    windows = calls(provider)
    assert windows == sorted(windows, reverse=True)  # still recent-first
    assert all((end - start).days <= ETF_HISTORY_WINDOW_DAYS for start, end in windows)


@pytest.mark.asyncio
async def test_older_window_with_no_provider_data_yields_partial_coverage_not_failure(etf_repo):
    cp = await checkpoint(etf_repo)
    listed_like = NOW.date() - timedelta(days=500)  # fixture: provider only has the last ~500 days
    base = provider_serving(etf_repo, available_from=listed_like)

    async def closes(instrument, *, start, end, **kwargs):
        if end.date() <= listed_like:
            from app.historical_market_data import HistoricalPriceProviderError
            raise HistoricalPriceProviderError(ETF_PROVIDER_NO_DATA_REASON)
        return await base.closes.side_effect(instrument, start=start, end=end)
    provider = SimpleNamespace(closes=AsyncMock(side_effect=closes))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=provider)
    assert result["status"] == "SUCCESS_WITH_DATA"
    assert result["coverage"] == "PARTIAL_OLDER_HISTORY_UNAVAILABLE"
    assert result["reason"] == "PROVIDER_RETURNED_NO_DATA_FOR_OLDER_WINDOW"
    assert result["observations"] > 300
    assert provider.closes.await_count == result["windows_requested"] <= ETF_MAX_HISTORY_WINDOWS
    stored = etf_repo.persistence.load_daily_market_bars({UUID(META["globalInstrumentId"])})
    assert min(b.trading_date for b in stored) >= listed_like - timedelta(days=ETF_HISTORY_WINDOW_DAYS)
    assert all(b.source_mode == "REAL" for b in stored)  # nothing invented to fill the gap


@pytest.mark.asyncio
async def test_no_data_for_the_newest_window_without_any_base_stays_a_failure(etf_repo):
    from app.historical_market_data import HistoricalPriceProviderError
    cp = await checkpoint(etf_repo)
    provider = SimpleNamespace(closes=AsyncMock(side_effect=HistoricalPriceProviderError(ETF_PROVIDER_NO_DATA_REASON)))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=provider)
    assert result["status"] == "TECHNICAL_FAILURE" and result["observations"] == 0
    assert provider.closes.await_count == 1  # stops at the first failure, never loops through every window


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["DOWNSTREAM_TIMEOUT", "EXTERNAL_PROVIDER_RATE_LIMITED",
                                    "HISTORICAL_PRICE_PROVIDER_UNAVAILABLE:ConnectionError"])
async def test_transient_older_window_failure_after_recent_success_is_still_a_failure(etf_repo, reason):
    from app.historical_market_data import HistoricalPriceProviderError
    cp = await checkpoint(etf_repo)
    base = provider_serving(etf_repo)
    calls_seen = []

    async def closes(instrument, *, start, end, **kwargs):
        calls_seen.append(1)
        if len(calls_seen) > 1:
            raise HistoricalPriceProviderError(reason)
        return await base.closes.side_effect(instrument, start=start, end=end)
    provider = SimpleNamespace(closes=AsyncMock(side_effect=closes))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=provider)
    assert result["status"] == "TECHNICAL_FAILURE" and result["reason"] == reason
    assert result["observations"] > 0 and provider.closes.await_count == 2  # recent bars kept, retry deferred


@pytest.mark.asyncio
async def test_repeat_run_after_complete_history_makes_no_requests(etf_repo):
    cp = await checkpoint(etf_repo)
    first = provider_serving(etf_repo)
    await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=first)
    second = provider_serving(etf_repo)
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=second)
    assert result["status"] == "SUFFICIENT_EXISTING_HISTORY" and second.closes.await_count == 0
