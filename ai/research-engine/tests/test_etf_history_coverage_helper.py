"""Pure coverage helper: completeness needs verified leading, interior and trailing sessions AND a verified calendar."""
from datetime import date, timedelta

import pytest

import app.etf_history_coverage as hc
from app.etf_history_coverage import assess_history_coverage

START, END = date(2021, 12, 6), date(2026, 12, 4)
YEARS = frozenset(range(2021, 2027))


def weekdays(a, b):
    return [a + timedelta(n) for n in range((b - a).days + 1) if (a + timedelta(n)).weekday() < 5]


def run(expected, present, *, listing=None, verified=YEARS, window_start=START, min_sessions=253):
    return assess_history_coverage(expected=expected, present=present, window_start=window_start, as_of=END,
        target_start=START, listing_date=listing, min_sessions=min_sessions, verified_years=verified)


def test_module_default_verifies_no_calendar_so_complete_is_unreachable():
    assert hc.VERIFIED_CALENDAR_YEARS == frozenset()
    days = weekdays(START, END)
    result = assess_history_coverage(expected=days, present=days, window_start=START, as_of=END, target_start=START,
                                     listing_date=None, min_sessions=253)
    assert result.coverage == 'PARTIAL_CALENDAR_UNVERIFIED' and not result.certified and result.missing_total == 0


def test_every_session_present_with_verified_calendar_is_complete():
    days = weekdays(START, END)
    result = run(days, days)
    assert result.coverage == 'COMPLETE' and result.certified and result.analytical_sufficiency == 'SUFFICIENT'


def test_253_sessions_and_an_early_first_bar_never_certify_completeness():
    days = weekdays(START, END)
    result = run(days, days[:5] + days[400:])  # first bar on the first day, a long interior hole
    assert result.coverage == 'PARTIAL_SESSION_GAPS' and result.interior_missing == 395 and result.leading_missing == 0
    assert result.analytical_sufficiency == 'SUFFICIENT'  # sufficiency is independent of coverage


def test_first_bar_within_a_two_week_tolerance_is_still_a_leading_gap():
    days = weekdays(START, END)
    result = run(days, days[8:])  # first bar eight sessions late (inside any 14-day tolerance)
    assert result.coverage == 'PARTIAL_OLDER_HISTORY_UNAVAILABLE' and result.leading_missing == 8 and not result.certified


def test_trailing_gap_and_single_missing_session_are_visible():
    days = weekdays(START, END)
    trailing = run(days, days[:-1])
    assert trailing.coverage == 'PARTIAL_SESSION_GAPS' and trailing.trailing_missing == 1
    assert trailing.missing_sample == (days[-1].isoformat(),)
    interior = run(days, days[:100] + days[101:])
    assert interior.interior_missing == 1 and interior.missing_sample == (days[100].isoformat(),)


def test_missing_calendar_year_blocks_certification_even_with_no_missing_sessions():
    days = weekdays(START, END)
    result = run(days, days, verified=frozenset({2025, 2026}))
    assert result.coverage == 'PARTIAL_CALENDAR_UNVERIFIED' and not result.calendar_verified


def test_young_etf_with_verified_listing_is_complete_since_listing():
    listed = date(2025, 9, 10)
    days = weekdays(listed, END)
    result = run(days, days, listing=listed, window_start=listed)
    assert result.coverage == 'COMPLETE_SINCE_VERIFIED_LISTING' and result.analytical_sufficiency == 'SUFFICIENT'


def test_young_etf_below_one_year_is_complete_since_listing_but_analytically_insufficient():
    listed = date(2026, 6, 1)
    days = weekdays(listed, END)
    result = run(days, days, listing=listed, window_start=listed)
    assert result.coverage == 'COMPLETE_SINCE_VERIFIED_LISTING' and result.analytical_sufficiency == 'INSUFFICIENT'


def test_shallow_uncertified_history_is_insufficient_and_nothing_is_fabricated():
    days = weekdays(START, END)
    result = run(days, days[-100:])
    assert result.coverage == 'INSUFFICIENT_HISTORY' and result.stored_sessions == 100 and result.leading_missing > 1000
    empty = run(days, [])
    assert empty.coverage == 'INSUFFICIENT_HISTORY' and empty.stored_sessions == 0


def test_present_sessions_outside_the_expected_window_do_not_count():
    days = weekdays(START, END)
    result = run(days, days + [START - timedelta(days=9)])  # a bar before listing/window start is ignored, not deleted
    assert result.stored_sessions == len(days) and result.coverage == 'COMPLETE'


def test_payload_is_bounded_and_json_safe():
    days = weekdays(START, END)
    payload = run(days, days[:10]).to_payload()
    assert len(payload['missing_sessions']['sample']) == 10 and payload['missing_sessions']['total'] == len(days) - 10
    import json
    json.dumps(payload)


# --- integration through _ensure_etf_history (false COMPLETE / false SKIPPED / reuse revalidation) ----------------
from datetime import timedelta as _td
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

from app.etf_full_universe import _ensure_etf_history, _history_certified
from app.etf_history import ETF_HISTORY_TARGET_DAYS
from test_etf_history_request_bound import sessions as _sessions
from test_radar_history_remediation import META, NOW, checkpoint, etf_bar, etf_repo, compatible_etf_dispatch  # noqa: F401


@pytest.mark.asyncio
async def test_over_253_sessions_with_late_first_bar_is_not_complete_even_with_a_verified_calendar(etf_repo, verified_calendar):
    """The 31 false-COMPLETE pattern: >=253 stored sessions, first bar months after the window start."""
    days = _sessions(etf_repo, (NOW - _td(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in days[-600:]])
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    assert result["status"] == "SUCCESS_WITH_DATA" and result["coverage"] == "PARTIAL_OLDER_HISTORY_UNAVAILABLE"
    assert result["analytical_sufficiency"] == "SUFFICIENT" and not _history_certified(result)


@pytest.mark.asyncio
async def test_provider_missing_interior_sessions_are_partial_with_visible_gaps_not_skipped(etf_repo, verified_calendar):
    """The 30 false-SKIPPED pattern: every window returns nothing for sessions the provider does not carry."""
    days = _sessions(etf_repo, (NOW - _td(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    hole = days[500:503]
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in days if d not in hole])
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    assert result["status"] == "SUCCESS_WITH_DATA" and result["coverage"] == "PARTIAL_SESSION_GAPS"
    assert result["missing_sessions"]["interior"] == 3 and result["missing_sessions"]["sample"] == [d.isoformat() for d in hole]
    assert provider.closes.await_count <= 3  # request bound unchanged


@pytest.mark.asyncio
async def test_complete_history_without_a_verified_calendar_is_never_certified(etf_repo):
    days = _sessions(etf_repo, (NOW - _td(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in days])
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), provider=provider)
    assert provider.closes.await_count == 0
    assert result["status"] == "SUCCESS_WITH_DATA" and result["coverage"] == "PARTIAL_CALENDAR_UNVERIFIED"
    assert result["calendar_verified"] is False and result["missing_sessions"]["total"] == 0


@pytest.mark.asyncio
async def test_assess_only_revalidates_stored_bars_without_any_provider_request(etf_repo, verified_calendar):
    days = _sessions(etf_repo, (NOW - _td(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in days])
    reserve = AsyncMock()
    full = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo), assess_only=True,
                                     before_request=reserve)
    assert full["status"] == "SUFFICIENT_EXISTING_HISTORY" and _history_certified(full)
    reserve.assert_not_awaited()


@pytest.mark.asyncio
async def test_persisted_complete_is_revalidated_in_the_resume_path(etf_repo, verified_calendar):
    """A restored ETF_ONBOARD payload claiming COMPLETE is recomputed from stored bars; no bars means no COMPLETE."""
    import httpx
    from app.cycle_checkpoint import CandidateState
    from app.etf_full_universe import run_full_etf_cycle, _classify_historical_acquisition
    from app.etf_phase_progress import etf_phase_progress
    from test_etf_full_universe import universe
    from test_etf_history_request_bound import _handler
    rows, csv = universe(1)
    cp = await checkpoint(etf_repo)
    isin = rows[0]["isin"]
    await cp.start("ETF_ONBOARD", isin)
    claim = {"status": "SUCCESS_WITH_DATA", "coverage": "COMPLETE", "observations": 1300, "calendar_verified": True,
             "analytical_sufficiency": "SUFFICIENT", "persisted_sessions": 1300}
    await cp.finish("ETF_ONBOARD", isin, CandidateState.COMPLETED, disposition="SUCCESS_WITH_DATA", payload=claim)
    source = SimpleNamespace(active_global_etfs=AsyncMock(return_value=rows))
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler(rows, csv))) as client:
        await run_full_etf_cycle(etf_repo, source, checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client,
                                 clock=lambda: NOW, sleep=AsyncMock())
    history = next(p for p in etf_phase_progress(etf_repo.persistence.cycle_run(cp.cycle_id))["phases"]
                   if p["phase"] == "HISTORY_ONBOARDING")
    # no stored bars back the claim: it is neither succeeded nor reused (recomputed as empty -> skipped)
    assert (history["succeeded"], history["reused"], history["partial"], history["skipped"]) == (0, 0, 0, 1)
    assert _classify_historical_acquisition(cp.row("ETF_ONBOARD", isin))["status"] != "ACQUIRED"


def test_calendar_verification_cannot_come_from_configuration_or_loose_values():
    import inspect
    source = inspect.getsource(hc)
    assert "os.environ" not in source and "getenv" not in source and "import settings" not in source
    assert hc.calendar_verified_for({2025}) is False  # shipped default verifies nothing
    # strings, bools and other non-int values never verify a year, even if they reach the set
    assert hc.calendar_verified_for({2025}, frozenset({"2025"})) is False
    assert hc.calendar_verified_for({1}, frozenset({True})) is False
    # a window spanning several years needs every one of them
    assert hc.calendar_verified_for({2025, 2026}, frozenset({2026})) is False
    assert hc.calendar_verified_for({2025, 2026}, frozenset({2025, 2026})) is True
    assert hc.calendar_verified_for(set(), frozenset({2025})) is False
