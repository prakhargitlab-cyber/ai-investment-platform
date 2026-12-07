"""Acquisition outcome vs coverage: what each stored-history situation must read as, end to end.

Drives the real `_ensure_etf_history` through `run_full_etf_cycle` and checks the persisted ETF_ONBOARD row, the
published candidate status, and the HISTORY_ONBOARDING phase counters the API/frontend render.
"""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest

from app.etf_full_universe import _ensure_etf_history, _history_certified, run_full_etf_cycle
from app.etf_history import ETF_HISTORY_TARGET_DAYS
from app.etf_phase_progress import etf_phase_progress
from test_etf_full_universe import universe
from test_etf_historical_acquisition_attribution import _full_coverage_handler
from test_etf_history_request_bound import sessions
from test_radar_history_remediation import META, NOW, checkpoint, etf_bar, etf_repo, compatible_etf_dispatch  # noqa: F401


async def run_scenario(repo, seed, *, canonical=True):
    rows, csv = universe(1)
    days = sessions(repo, (NOW - timedelta(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    key = UUID(rows[0]["globalInstrumentId"])
    repo.persistence.upsert_daily_market_bars([
        etf_bar(d, NOW).model_copy(update={"global_instrument_id": key, "provider_symbol": "FIXTURE1.NS"})
        for d in seed(days)])
    if not canonical:  # the official list names a different ISIN for the symbol: identity cannot be verified
        csv = csv.replace(rows[0]["isin"], "IN9999999999")

    async def acquirer(repository, row, *, now, checkpoint):
        return await _ensure_etf_history(repository, row, now=now, checkpoint=checkpoint,
                                         provider=SimpleNamespace(closes=AsyncMock(return_value=[])))
    cp = await checkpoint(repo)
    source = SimpleNamespace(active_global_etfs=AsyncMock(return_value=rows))
    async with httpx.AsyncClient(transport=httpx.MockTransport(_full_coverage_handler(rows, csv))) as client:
        await run_full_etf_cycle(repo, source, checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client,
                                 clock=lambda: NOW, sleep=AsyncMock(), history_acquirer=acquirer)
    progress = etf_phase_progress(repo.persistence.cycle_run(cp.cycle_id))
    phase = next(p for p in progress["phases"] if p["phase"] == "HISTORY_ONBOARDING")
    counts = {k: phase[k] for k in ("succeeded", "partial", "skipped", "reused", "failed")}
    row = cp.row("ETF_ONBOARD", rows[0]["isin"])
    saved = repo.persistence.etf_radar_cycle(cp.cycle_id)
    candidate = saved["candidates"][0] if saved["candidates"] else None
    return counts, row, candidate


def _hole(days):
    return days[:500] + days[503:]


@pytest.mark.asyncio
async def test_stored_bars_with_missing_interior_sessions(etf_repo, verified_calendar):
    counts, row, candidate = await run_scenario(etf_repo, _hole)
    payload = row["payload"]
    assert row["disposition"] == "SUCCESS_WITH_DATA"  # acquisition outcome only
    assert payload["coverage"] == "PARTIAL_SESSION_GAPS" and payload["missing_sessions"]["interior"] == 3
    assert not _history_certified(payload)
    assert candidate["historical_acquisition"]["status"] == "PARTIAL_HISTORY"
    assert counts == {"succeeded": 0, "partial": 1, "skipped": 0, "reused": 0, "failed": 0}


@pytest.mark.asyncio
async def test_stored_bars_below_253_sessions(etf_repo, verified_calendar):
    counts, row, candidate = await run_scenario(etf_repo, lambda days: days[-100:])
    payload = row["payload"]
    assert row["disposition"] == "SUCCESS_WITH_DATA" and payload["coverage"] == "INSUFFICIENT_HISTORY"
    assert payload["analytical_sufficiency"] == "INSUFFICIENT" and not _history_certified(payload)
    assert candidate["historical_acquisition"]["status"] == "INSUFFICIENT_TRADING_HISTORY"
    assert counts["partial"] == 1 and counts["succeeded"] == counts["reused"] == 0


@pytest.mark.asyncio
async def test_every_session_stored_but_calendar_years_unverified(etf_repo):
    counts, row, candidate = await run_scenario(etf_repo, lambda days: days)
    payload = row["payload"]
    assert row["disposition"] == "SUCCESS_WITH_DATA" and payload["coverage"] == "PARTIAL_CALENDAR_UNVERIFIED"
    assert payload["calendar_verified"] is False and payload["missing_sessions"]["total"] == 0
    assert candidate["historical_acquisition"]["status"] == "PARTIAL_HISTORY"
    assert counts == {"succeeded": 0, "partial": 1, "skipped": 0, "reused": 0, "failed": 0}


@pytest.mark.asyncio
async def test_complete_requires_everything_and_is_the_only_succeeded_or_reused(etf_repo, verified_calendar):
    counts, row, candidate = await run_scenario(etf_repo, lambda days: days)
    assert row["disposition"] == "SUFFICIENT_EXISTING_HISTORY" and row["payload"]["coverage"] == "COMPLETE"
    assert _history_certified(row["payload"]) and candidate["historical_acquisition"]["status"] == "ACQUIRED"
    assert counts["partial"] == 0 and counts["reused"] == 1


@pytest.mark.asyncio
async def test_zero_stored_bars(etf_repo, verified_calendar):
    counts, row, candidate = await run_scenario(etf_repo, lambda days: [])
    assert row["disposition"] == "SUCCESS_EMPTY" and "coverage" not in row["payload"]
    assert candidate["historical_acquisition"]["status"] == "INSUFFICIENT_TRADING_HISTORY"
    assert counts == {"succeeded": 0, "partial": 0, "skipped": 1, "reused": 0, "failed": 0}


@pytest.mark.asyncio
async def test_no_verified_canonical_identity_is_skipped_and_never_attempted(etf_repo):
    from app.etf_full_universe import _classify_historical_acquisition
    rows, csv = universe(2)
    csv = csv.replace(rows[1]["isin"], "IN9999999999")  # official list disagrees with the canonical ISIN for FIXTURE2
    attempted = []

    async def acquirer(repository, row, *, now, checkpoint):
        attempted.append(row["primarySymbol"])
        return {"status": "SUCCESS_EMPTY", "provider": None, "observations": 0}
    cp = await checkpoint(etf_repo)
    source = SimpleNamespace(active_global_etfs=AsyncMock(return_value=rows))
    async with httpx.AsyncClient(transport=httpx.MockTransport(_full_coverage_handler(rows, csv))) as client:
        await run_full_etf_cycle(etf_repo, source, checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client,
                                 clock=lambda: NOW, sleep=AsyncMock(), history_acquirer=acquirer)
    assert attempted == ["FIXTURE1"]  # no history request for the unverified identity
    assert cp.row("ETF_ONBOARD", rows[1]["isin"]) is None
    assert _classify_historical_acquisition(None)["status"] == "NOT_ATTEMPTED"
    phase = next(p for p in etf_phase_progress(etf_repo.persistence.cycle_run(cp.cycle_id))["phases"]
                 if p["phase"] == "HISTORY_ONBOARDING")
    assert (phase["succeeded"], phase["partial"], phase["reused"], phase["skipped"]) == (0, 0, 0, 2)
