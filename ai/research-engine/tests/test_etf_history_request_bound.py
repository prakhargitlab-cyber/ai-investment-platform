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
async def test_five_year_history_onboards_from_valid_fixture_within_window_bound(etf_repo, verified_calendar):
    cp = await checkpoint(etf_repo)
    provider = provider_serving(etf_repo)
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=provider)
    expected = sessions(etf_repo, (NOW - timedelta(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    stored = etf_repo.persistence.load_daily_market_bars({UUID(META["globalInstrumentId"])})
    assert result["status"] == "SUCCESS_WITH_DATA"
    assert result["observations"] == len(stored) == len(expected) > 1000
    assert result["windows_requested"] == provider.closes.await_count <= ETF_MAX_HISTORY_WINDOWS
    assert result["coverage"] == "COMPLETE" and result["persisted_sessions"] == len(stored)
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
async def test_repeat_run_after_complete_history_makes_no_requests(etf_repo, verified_calendar):
    cp = await checkpoint(etf_repo)
    first = provider_serving(etf_repo)
    await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=first)
    second = provider_serving(etf_repo)
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=second)
    assert result["status"] == "SUFFICIENT_EXISTING_HISTORY" and second.closes.await_count == 0


# --- partial / insufficient coverage must never be counted as complete onboarding -------------------------------

@pytest.mark.asyncio
async def test_shallow_history_is_stored_but_reported_insufficient_not_complete(etf_repo):
    cp = await checkpoint(etf_repo)
    recent = sessions(etf_repo, NOW.date() - timedelta(days=80), NOW.date())
    assert 30 < len(recent) < 252
    provider = SimpleNamespace(closes=AsyncMock(return_value=[observation(d) for d in recent]))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, provider=provider)
    assert result["status"] == "SUCCESS_WITH_DATA"  # public status unchanged: verified bars were stored
    assert result["coverage"] == "INSUFFICIENT_HISTORY" and result["persisted_sessions"] < 253
    assert result["observations"] > 0 and provider.closes.await_count <= ETF_MAX_HISTORY_WINDOWS


@pytest.mark.asyncio
async def test_partial_result_reports_persisted_sessions_and_keeps_bar_provenance(etf_repo):
    from app.historical_market_data import HistoricalPriceProviderError
    cp = await checkpoint(etf_repo)
    cutoff = NOW.date() - timedelta(days=500)
    base = provider_serving(etf_repo, available_from=cutoff)

    async def closes(instrument, *, start, end, **kwargs):
        if end.date() <= cutoff:
            raise HistoricalPriceProviderError(ETF_PROVIDER_NO_DATA_REASON)
        return await base.closes.side_effect(instrument, start=start, end=end)
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp,
                                       provider=SimpleNamespace(closes=AsyncMock(side_effect=closes)))
    stored = etf_repo.persistence.load_daily_market_bars({UUID(META["globalInstrumentId"])})
    assert result["coverage"] == "PARTIAL_OLDER_HISTORY_UNAVAILABLE"
    assert result["persisted_sessions"] == len(stored) > 0
    assert {b.provider for b in stored} == {"YAHOO_FINANCE"} and all(b.source_url for b in stored)


@pytest.mark.parametrize("payload,expected", [
    ({"status": "SUCCESS_WITH_DATA", "coverage": "COMPLETE", "observations": 1300, "persisted_sessions": 1300,
      "calendar_verified": True, "analytical_sufficiency": "SUFFICIENT"}, "ACQUIRED"),
    # a persisted COMPLETE from earlier code (no verified-calendar marker) is never authoritative
    ({"status": "SUCCESS_WITH_DATA", "coverage": "COMPLETE", "observations": 1300, "persisted_sessions": 1300}, "PARTIAL_HISTORY"),
    ({"status": "SUCCESS_WITH_DATA", "coverage": "PARTIAL_SESSION_GAPS", "observations": 0}, "PARTIAL_HISTORY"),
    ({"status": "SUCCESS_WITH_DATA", "coverage": "PARTIAL_CALENDAR_UNVERIFIED", "observations": 0}, "PARTIAL_HISTORY"),
    ({"status": "SUCCESS_WITH_DATA", "coverage": "PARTIAL_OLDER_HISTORY_UNAVAILABLE", "observations": 400}, "PARTIAL_HISTORY"),
    ({"status": "SUCCESS_WITH_DATA", "coverage": "INSUFFICIENT_HISTORY", "observations": 40}, "INSUFFICIENT_TRADING_HISTORY"),
    # legacy payloads without the verified coverage contract are never reinterpreted as certified
    ({"status": "SUCCESS_WITH_DATA", "observations": 254}, "PARTIAL_HISTORY"),
    ({"status": "SUFFICIENT_EXISTING_HISTORY", "observations": 0}, "PARTIAL_HISTORY"),
])
def test_published_candidate_status_distinguishes_partial_from_acquired(payload, expected):
    from app.etf_full_universe import _classify_historical_acquisition
    row = {"disposition": payload["status"], "payload": payload}
    assert _classify_historical_acquisition(row)["status"] == expected


async def run_cycle_with(repo, result_payload, *, seed=None):
    import httpx
    from test_etf_full_universe import universe
    from test_etf_historical_acquisition_attribution import _full_coverage_handler
    from app.etf_full_universe import run_full_etf_cycle
    rows, csv = universe(1)
    cp = await checkpoint(repo)
    source = SimpleNamespace(active_global_etfs=AsyncMock(return_value=rows))

    async def history_acquirer(repository, row, *, now, checkpoint):
        return result_payload
    async with httpx.AsyncClient(transport=httpx.MockTransport(_full_coverage_handler(rows, csv))) as client:
        await run_full_etf_cycle(repo, source, checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client,
                                 clock=lambda: NOW, sleep=AsyncMock(), history_acquirer=history_acquirer)
    from app.etf_phase_progress import etf_phase_progress
    run = repo.persistence.cycle_run(cp.cycle_id) if hasattr(repo.persistence, "cycle_run") else None
    return cp, rows, etf_phase_progress(run) if run else None


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,succeeded,partial", [
    ({"status": "SUCCESS_WITH_DATA", "coverage": "COMPLETE", "observations": 1300,
      "calendar_verified": True, "analytical_sufficiency": "SUFFICIENT"}, 1, 0),
    ({"status": "SUCCESS_WITH_DATA", "coverage": "COMPLETE", "observations": 1300}, 0, 1),  # uncertified COMPLETE
    ({"status": "SUCCESS_WITH_DATA", "coverage": "PARTIAL_SESSION_GAPS", "observations": 0}, 0, 1),
    ({"status": "SUCCESS_WITH_DATA", "coverage": "PARTIAL_OLDER_HISTORY_UNAVAILABLE", "observations": 400}, 0, 1),
    ({"status": "SUCCESS_WITH_DATA", "coverage": "INSUFFICIENT_HISTORY", "observations": 40}, 0, 1),
])
async def test_onboarding_counters_never_count_incomplete_coverage_as_succeeded(etf_repo, payload, succeeded, partial):
    cp, rows, progress = await run_cycle_with(etf_repo, {"provider": "YAHOO_FINANCE", **payload})
    history = next(p for p in progress["phases"] if p["phase"] == "HISTORY_ONBOARDING")
    assert (history["succeeded"], history["partial"], history["failed"]) == (succeeded, partial, 0)
    terminal = sum(history[k] for k in ("succeeded", "failed", "skipped", "reused", "partial"))
    assert terminal <= history["total"] and history["remaining"] == history["total"] - terminal
    assert progress["overall_percentage"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("coverage,expect_partial,expect_reused", [
    ("PARTIAL_OLDER_HISTORY_UNAVAILABLE", 1, 0), ("INSUFFICIENT_HISTORY", 1, 0), ("PARTIAL_SESSION_GAPS", 1, 0),
    ("COMPLETE", 1, 0)])  # a persisted COMPLETE without the verified-calendar marker is relabelled partial
async def test_resumed_checkpoint_keeps_partial_label_and_makes_no_new_request(etf_repo, coverage, expect_partial, expect_reused):
    """ETF_ONBOARD already finished before the restart: the resumed pass must not re-request and must not relabel it."""
    import httpx
    from app.cycle_checkpoint import CandidateState
    from app.etf_full_universe import run_full_etf_cycle
    from app.etf_phase_progress import etf_phase_progress
    from test_etf_full_universe import universe
    from test_etf_historical_acquisition_attribution import _full_coverage_handler
    rows, csv = universe(1)
    cp = await checkpoint(etf_repo)
    isin = rows[0]["isin"]
    await cp.start("ETF_ONBOARD", isin)
    await cp.finish("ETF_ONBOARD", isin, CandidateState.COMPLETED, disposition="SUCCESS_WITH_DATA",
                    payload={"status": "SUCCESS_WITH_DATA", "coverage": coverage, "observations": 400})
    acquirer = AsyncMock()
    source = SimpleNamespace(active_global_etfs=AsyncMock(return_value=rows))
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler(rows, csv))) as client:
        await run_full_etf_cycle(etf_repo, source, checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client,
                                 clock=lambda: NOW, sleep=AsyncMock(), history_acquirer=acquirer)
    acquirer.assert_not_awaited()
    history = next(p for p in etf_phase_progress(etf_repo.persistence.cycle_run(cp.cycle_id))["phases"]
                   if p["phase"] == "HISTORY_ONBOARDING")
    assert (history["partial"], history["reused"], history["succeeded"]) == (expect_partial, expect_reused, 0)


def _handler(rows, csv):
    from test_etf_historical_acquisition_attribution import _full_coverage_handler
    return _full_coverage_handler(rows, csv)
