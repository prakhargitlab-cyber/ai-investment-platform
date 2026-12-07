"""DateofListing from the official NSE list -> canonical listingDate -> history window clamp (same fixtures, before/after)."""
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from app.etf_acquisition import parse_nse_etf_list, parse_official_listing_date
from app.etf_evidence import EtfAuthority, EtfProvenance
from app.etf_full_universe import LISTING_DATE_SOURCE, ETF_MAX_HISTORY_WINDOWS, _ensure_etf_history, reconcile
from app.market_sessions import completed_sessions
from test_etf_full_universe import universe
from test_radar_history_remediation import META, NOW, checkpoint, etf_bar, etf_repo, compatible_etf_dispatch  # noqa: F401
from test_etf_history_request_bound import calls, sessions

PROVENANCE = EtfProvenance(provider="NSE", source_type="NSE_OFFICIAL_ETF_SECURITY_LIST", source_identity="fixture",
    source_url="https://nsearchives.nseindia.com/fixture", retrieved_at=NOW,
    authority=EtfAuthority.OFFICIAL_EXCHANGE, reliability_level="LEVEL_A")


@pytest.mark.parametrize("text,expected", [("08-Jan-02", date(2002, 1, 8)), ("28-May-25", date(2025, 5, 28)),
    ("05-Mar-2025", date(2025, 3, 5)), ("", None), (None, None), ("not a date", None), ("31-Feb-25", None)])
def test_official_listing_date_parsing(text, expected):
    assert parse_official_listing_date(text) == expected


def test_parser_keeps_listing_date_and_tolerates_a_missing_column():
    rows, _ = universe(2)
    with_dates = "Symbol,SecurityName,ISINNumber,DateofListing\nFIXTURE1,Fixture ETF,IN0000000001,10-Sep-25\nFIXTURE2,Fixture ETF,IN0000000002,bad\n"
    first, second = parse_nse_etf_list(with_dates, PROVENANCE)
    assert first.official_listing_date == date(2025, 9, 10) and second.official_listing_date is None
    plain = parse_nse_etf_list("Symbol,SecurityName,ISINNumber\nFIXTURE1,Fixture ETF,IN0000000001\n", PROVENANCE)
    assert plain[0].official_listing_date is None


def reconciled(canonical_listing=None, csv_date="10-Sep-25"):
    rows, _ = universe(1)
    if canonical_listing:
        rows[0]["listingDate"] = canonical_listing
    csv = f"Symbol,SecurityName,ISINNumber,DateofListing\nFIXTURE1,Fixture ETF,IN0000000001,{csv_date}\n"
    return reconcile(parse_nse_etf_list(csv, PROVENANCE), rows)[0], rows


def test_official_date_propagates_to_canonical_listing_date_with_provenance():
    result, rows = reconciled()
    assert result["identity_status"] == "VERIFIED"
    assert result["canonical"]["listingDate"] == "2025-09-10"
    assert result["canonical"]["listingDateSource"] == LISTING_DATE_SOURCE
    assert "listingDate" not in rows[0]  # caller-owned canonical rows are not mutated


def test_canonical_master_listing_date_is_never_overwritten():
    result, _ = reconciled(canonical_listing="2024-01-02")
    assert result["canonical"]["listingDate"] == "2024-01-02" and result["canonical"]["listingDateSource"] == "CANONICAL_MASTER"


def test_unparseable_official_date_leaves_canonical_row_without_listing_date():
    result, _ = reconciled(csv_date="garbage")
    assert not result["canonical"].get("listingDate") and "listingDateSource" not in result["canonical"]


@pytest.mark.asyncio
async def test_listing_clamp_removes_pre_listing_requests_same_fixture(etf_repo):
    listed = NOW.date() - timedelta(days=500)
    empty = lambda: SimpleNamespace(closes=AsyncMock(return_value=[]))
    before, after = empty(), empty()
    await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=before)
    await _ensure_etf_history(etf_repo, META | {"listingDate": listed.isoformat(), "listingDateSource": LISTING_DATE_SOURCE},
        now=NOW, checkpoint=await checkpoint(etf_repo), provider=after)
    assert before.closes.await_count == ETF_MAX_HISTORY_WINDOWS  # 5-year span, three windows, no listing evidence
    assert after.closes.await_count == 1 and calls(after)[0][0] >= listed


@pytest.mark.asyncio
async def test_stored_sessions_since_verified_listing_are_not_reported_as_empty_or_five_year_complete(etf_repo, verified_calendar):
    """The nine SUCCESS_EMPTY ETFs: verified bars stored since listing, nothing older exists."""
    listed = NOW.date() - timedelta(days=420)
    stored = sessions(etf_repo, listed, NOW.date())
    assert len(stored) >= 253
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in stored])
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    row = META | {"listingDate": listed.isoformat(), "listingDateSource": LISTING_DATE_SOURCE}
    result = await _ensure_etf_history(etf_repo, row, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    assert provider.closes.await_count == 0  # revised request count for this fixture: 0
    assert result["status"] == "SUCCESS_WITH_DATA" and result["coverage"] == "COMPLETE_SINCE_VERIFIED_LISTING"
    assert result["coverage"] != "COMPLETE" and result["persisted_sessions"] == len(stored)


@pytest.mark.asyncio
async def test_older_listing_with_empty_leading_windows_is_partial_not_complete_or_empty(etf_repo):
    """HDFCSILVER/SILVERIETF pattern: listed years ago, provider holds only recent sessions."""
    listed = NOW.date() - timedelta(days=1500)
    recent = sessions(etf_repo, NOW.date() - timedelta(days=420), NOW.date())
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in recent])
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    row = META | {"listingDate": listed.isoformat(), "listingDateSource": LISTING_DATE_SOURCE}
    result = await _ensure_etf_history(etf_repo, row, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    assert result["status"] == "SUCCESS_WITH_DATA" and result["coverage"] == "PARTIAL_OLDER_HISTORY_UNAVAILABLE"
    assert result["persisted_sessions"] == len(recent) and provider.closes.await_count <= ETF_MAX_HISTORY_WINDOWS


@pytest.mark.asyncio
async def test_shallow_stored_history_with_empty_windows_stays_success_empty(etf_repo):
    recent = sessions(etf_repo, NOW.date() - timedelta(days=60), NOW.date())
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in recent])
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    # verified bars exist: acquisition is not "empty"; coverage is INSUFFICIENT_HISTORY and the missing sessions stay visible
    assert result["status"] == "SUCCESS_WITH_DATA" and result["coverage"] == "INSUFFICIENT_HISTORY" and len(recent) < 253
    assert result["analytical_sufficiency"] == "INSUFFICIENT" and result["missing_sessions"]["leading"] > 0


@pytest.mark.asyncio
async def test_no_stored_sessions_and_empty_windows_stays_success_empty(etf_repo):
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    assert result["status"] == "SUCCESS_EMPTY"


@pytest.mark.asyncio
async def test_corrupt_future_listing_date_is_ignored_not_blocking(etf_repo):
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    row = META | {"listingDate": (NOW.date() + timedelta(days=30)).isoformat()}
    await _ensure_etf_history(etf_repo, row, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    assert provider.closes.await_count == ETF_MAX_HISTORY_WINDOWS


@pytest.mark.asyncio
async def test_missing_recent_tail_with_empty_provider_is_not_reclassified(etf_repo):
    days = sessions(etf_repo, NOW.date() - timedelta(days=420), NOW.date())
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in days[:-1]])  # newest session absent
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    # false-SKIPPED fix: the provider has nothing for the missing session, but 400+ verified sessions are stored.
    assert result["status"] == "SUCCESS_WITH_DATA" and result["coverage"] == "PARTIAL_SESSION_GAPS"
    assert result["missing_sessions"]["trailing"] == 1 and days[-1].isoformat() in result["missing_sessions"]["sample"]
    assert result["analytical_sufficiency"] == "SUFFICIENT" and result["reason"] == "NO_NEW_SESSIONS_RETURNED_STORED_SESSIONS_RETAINED"
