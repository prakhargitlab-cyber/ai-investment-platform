"""Offline regressions: identity reuse across windows and per-operation request accounting."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.etf_full_universe import BudgetClient
from app.etf_history import EtfHistoryProvider, build_default_etf_history_provider
from app.historical_market_data import HistoricalPriceProviderError
from test_etf_ingestion import META

NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
ROW = META | {"structuredProviderTicker": "TESTETF.NS"}


class CountingTicker:
    """Fake yfinance ticker: counts identity (.info) fetches; each window returns one valid close."""
    def __init__(self):
        self.info_reads = 0
        self.history_calls = 0

    @property
    def info(self):
        self.info_reads += 1
        return {"symbol": "TESTETF.NS", "quoteType": "ETF", "exchange": "NSI", "currency": "INR",
                "longName": "Test ETF", "isin": "IN0000000021"}

    def history(self, **kwargs):
        self.history_calls += 1
        import pandas as pd
        return pd.DataFrame({"Close": [250.0]}, index=pd.DatetimeIndex([kwargs["start"]], tz="UTC"))


async def _windows(provider, context, n):
    for i in range(n):
        end = NOW - timedelta(days=731 * i)
        try:
            await provider.closes(dict(ROW), start=end - timedelta(days=731), end=end, acquisition_context=context)
        except HistoricalPriceProviderError:
            pass  # identity may fail closed; only the identity-fetch count matters here


@pytest.mark.asyncio
async def test_identity_is_fetched_once_per_instrument_context_across_windows():
    ticker = CountingTicker()
    provider = EtfHistoryProvider(lambda symbol: ticker)
    await _windows(provider, object(), 3)
    assert ticker.history_calls == 3
    assert ticker.info_reads == 1  # identity fetched once, not once per window


@pytest.mark.asyncio
async def test_without_context_identity_is_refetched_documenting_the_old_cost():
    ticker = CountingTicker()
    provider = EtfHistoryProvider(lambda symbol: ticker)
    await _windows(provider, None, 3)
    assert ticker.info_reads >= 3


@pytest.mark.asyncio
async def test_a_new_instrument_context_fetches_identity_again():
    ticker = CountingTicker()
    provider = EtfHistoryProvider(lambda symbol: ticker)
    await _windows(provider, object(), 1)
    await _windows(provider, object(), 1)
    assert ticker.info_reads == 2


def test_default_provider_factory_returns_etf_history_provider():
    assert isinstance(build_default_etf_history_provider(), EtfHistoryProvider)


@pytest.mark.asyncio
async def test_budget_records_reservations_by_operation_without_exceeding_limit():
    saved = []
    checkpoint = SimpleNamespace(save_selection=AsyncMock(side_effect=lambda s: saved.append(dict(s))))
    selection = {"limits": {"max_requests": 3}, "request_reservations": 0}
    budget = BudgetClient(None, checkpoint, selection, sleep=AsyncMock())
    await budget.reserve_request("NSE_HTTP")
    await budget.reserve_request("YAHOO_HISTORY_WINDOW")
    await budget.reserve_request("YAHOO_HISTORY_WINDOW")
    assert selection["request_reservations"] == 3
    assert selection["request_reservations_by_operation"] == {"NSE_HTTP": 1, "YAHOO_HISTORY_WINDOW": 2}
    assert sum(selection["request_reservations_by_operation"].values()) == selection["request_reservations"]
    with pytest.raises(RuntimeError, match="ETF_REQUEST_BUDGET_EXHAUSTED"):
        await budget.reserve_request("YAHOO_HISTORY_WINDOW")
    assert selection["request_reservations"] == 3
    assert selection["request_reservations_by_operation"]["YAHOO_HISTORY_WINDOW"] == 2
    assert "token" not in str(selection).lower()
