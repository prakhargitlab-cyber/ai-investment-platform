"""Evidence-backed corrections from cycle 288f182e: coverage clock and provider no-data before the first stored bar.

Same fixtures run with the previous behaviour (clock = call start) and the corrected one, with request counts.
"""
from datetime import datetime, time as day_time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

import app.etf_full_universe as universe
from app.etf_full_universe import ETF_MAX_HISTORY_WINDOWS, ETF_PROVIDER_NO_DATA_REASON, _ensure_etf_history
from app.historical_market_data import HistoricalPriceProviderError
from app.models import MarketPriceObservation
from test_radar_history_remediation import META, NOW, checkpoint, etf_bar, etf_repo, compatible_etf_dispatch  # noqa: F401
from test_etf_history_request_bound import sessions

FETCHED_AT = NOW + timedelta(hours=1)  # bars are stamped when fetched, after the call-start clock


def stamped(day):
    return MarketPriceObservation(instrument_id=UUID(META["globalInstrumentId"]),
        observed_at=datetime.combine(day, day_time.min, timezone.utc), price=Decimal("100"), currency="INR",
        provider="YAHOO_FINANCE", source_url="https://finance.yahoo.com/quote/TESTETF.NS/history?auto_adjust=false",
        retrieved_at=FETCHED_AT)


def serving(repo):
    async def closes(instrument, *, start, end, **kwargs):
        return [stamped(d) for d in sessions(repo, start.date(), end.date())]
    return SimpleNamespace(closes=AsyncMock(side_effect=closes))


def no_data_provider():
    return SimpleNamespace(closes=AsyncMock(side_effect=HistoricalPriceProviderError(ETF_PROVIDER_NO_DATA_REASON)))


@pytest.mark.asyncio
async def test_bars_fetched_during_the_call_count_toward_coverage_after_fix(etf_repo, monkeypatch, verified_calendar):
    monkeypatch.setattr(universe, "_history_recount_clock", lambda call_start: FETCHED_AT + timedelta(hours=1))
    provider = serving(etf_repo)
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    stored = etf_repo.persistence.load_daily_market_bars({UUID(META["globalInstrumentId"])})
    assert result["coverage"] == "COMPLETE" and result["persisted_sessions"] == len(stored) > 1000
    assert provider.closes.await_count <= ETF_MAX_HISTORY_WINDOWS


@pytest.mark.asyncio
async def test_previous_call_start_clock_discards_every_freshly_fetched_bar(etf_repo, monkeypatch):
    """Before: identical fixture, identical requests; coverage reads 0 although the bars are stored and valid."""
    monkeypatch.setattr(universe, "_history_recount_clock", lambda call_start: call_start)
    provider = serving(etf_repo)
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    stored = etf_repo.persistence.load_daily_market_bars({UUID(META["globalInstrumentId"])})
    assert len(stored) > 1000 and result["persisted_sessions"] == 0 and result["coverage"] == "INSUFFICIENT_HISTORY"
    assert provider.closes.await_count <= ETF_MAX_HISTORY_WINDOWS  # request count unchanged by the correction


def test_recount_clock_is_never_earlier_than_call_start():
    far = datetime(2099, 1, 1, tzinfo=timezone.utc)
    assert universe._history_recount_clock(far) == far
    assert universe._history_recount_clock(NOW) > NOW


async def seed_recent(repo, days_back):
    recent = sessions(repo, NOW.date() - timedelta(days=days_back), NOW.date())
    repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in recent])
    return recent


@pytest.mark.asyncio
async def test_no_data_before_first_verified_stored_bar_is_partial_and_keeps_bars(etf_repo):
    recent = await seed_recent(etf_repo, 90)
    before = etf_repo.persistence.load_daily_market_bars({UUID(META["globalInstrumentId"])})
    provider = no_data_provider()
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    after = etf_repo.persistence.load_daily_market_bars({UUID(META["globalInstrumentId"])})
    # fewer than 253 verified sessions: INSUFFICIENT_HISTORY, with the unavailable leading sessions still visible
    assert result["status"] == "SUCCESS_WITH_DATA" and result["coverage"] == "INSUFFICIENT_HISTORY"
    assert result["reason"] == "PROVIDER_RETURNED_NO_DATA_FOR_OLDER_WINDOW" and result["missing_sessions"]["leading"] > 0
    assert result["persisted_sessions"] == len(recent) < 253  # analytical readiness is reported, not implied
    assert result["observations"] == 0 and result["windows_requested"] == provider.closes.await_count == 1
    assert len(after) == len(before)  # nothing invented, nothing removed


@pytest.mark.asyncio
async def test_same_fixture_without_stored_bars_stays_a_failure(etf_repo):
    provider = no_data_provider()
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    assert result["status"] == "TECHNICAL_FAILURE" and result["reason"] == ETF_PROVIDER_NO_DATA_REASON
    assert provider.closes.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["DOWNSTREAM_TIMEOUT", "EXTERNAL_PROVIDER_RATE_LIMITED",
                                    "HISTORICAL_PRICE_PROVIDER_UNAVAILABLE:ConnectionError"])
async def test_transient_failure_with_stored_bars_stays_a_failure(etf_repo, reason):
    await seed_recent(etf_repo, 90)
    provider = SimpleNamespace(closes=AsyncMock(side_effect=HistoricalPriceProviderError(reason)))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    assert result["status"] == "TECHNICAL_FAILURE" and result["reason"] == reason


@pytest.mark.asyncio
async def test_no_data_for_a_window_newer_than_the_first_stored_bar_stays_a_failure(etf_repo):
    # Stored bars end 60 days ago; the missing recent range is newer than the first stored bar, so it is a real gap.
    old = sessions(etf_repo, NOW.date() - timedelta(days=400), NOW.date() - timedelta(days=60))
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in old])
    provider = no_data_provider()
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    assert result["status"] == "TECHNICAL_FAILURE" and provider.closes.await_count == 1
