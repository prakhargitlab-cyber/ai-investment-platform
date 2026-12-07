"""Shared fixtures for the P2 intraday-liquidity policy tests (pure, offline)."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from app.etf_evidence import EtfFact, EtfMetric
from app.market_sessions import MarketCalendarException, MarketTradingSchedule
from test_etf_rule_engine import ID, _base_input, _bar, provenance

FRIDAY = date(2026, 9, 25)
# Friday 16:30 IST: after the regular 15:30 close.
NOW_AFTER_CLOSE = datetime(2026, 9, 25, 11, 0, tzinfo=timezone.utc)
SCHEDULES = [MarketTradingSchedule("NSE", "XNSE", "IN", "Asia/Kolkata", d, time(9, 15), time(15, 30)) for d in range(5)]
CALENDAR = (SCHEDULES, [])


def calendar_with(*exceptions):
    return (SCHEDULES, list(exceptions))


def session_volume(value, *, stamp="25-Sep-2026 16:00:00", status="Closed", as_of=FRIDAY,
                   retrieved=datetime(2026, 9, 25, 10, 40, tzinfo=timezone.utc), basis="NSE_MARKET_SESSION_IST",
                   metadata="default"):
    """An NSE market-watch TRADING_VOLUME fact exactly as ``nse_etf_market.evidence`` shapes it."""
    if metadata == "default":
        metadata = {"session": {"timestamp": stamp, "marketStatus": {"market": "CM", "marketStatus": status}},
                    "timestamp_basis": basis}
    return EtfFact(instrument_id=ID, metric=EtfMetric.TRADING_VOLUME, value=Decimal(str(value)), unit="shares",
        as_of_date=as_of, provenance=provenance(provider="NSE", source_type="NSE_ETF_MARKET_WATCH",
            retrieved_at=retrieved, source_metadata=metadata))


def provisional_volume(value):
    return session_volume(value, stamp="25-Sep-2026 11:00:00", status="Open",
                          retrieved=datetime(2026, 9, 25, 5, 40, tzinfo=timezone.utc))


def trending_bars(growth=1.0, n=260, end=FRIDAY):
    price, out = 100.0, []
    for i in range(n):
        out.append(_bar(end - timedelta(days=n - 1 - i), round(price, 4)))
        price *= growth
    return out


def engine_input(volume=None, *, growth=1.0, calendar=CALENDAR, **kw):
    return _base_input(bars=trending_bars(growth), trading_volume_fact=volume, trading_calendar=calendar,
                       now=NOW_AFTER_CLOSE, **kw)
