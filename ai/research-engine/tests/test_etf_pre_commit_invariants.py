"""Final pre-commit invariants for the historical-coverage change (purity, reuse revalidation, consumers, NSE codes)."""
import ast
import inspect
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest

import app.etf_full_universe as universe_module
import app.etf_history_coverage as hc
from app.cycle_checkpoint import CandidateState
from app.etf_full_universe import (
    _classify_historical_acquisition, _ensure_etf_history, _history_certified, _safe_reason, classify_etf_evidence,
    run_full_etf_cycle,
)
from app.etf_history import ETF_HISTORY_TARGET_DAYS
from app.etf_phase_progress import etf_phase_progress
from app.nse_etf_market import failure_code
from test_etf_full_universe import universe
from test_etf_historical_acquisition_attribution import _full_coverage_handler
from test_etf_history_request_bound import sessions
from test_radar_history_remediation import META, NOW, checkpoint, etf_bar, etf_repo, compatible_etf_dispatch  # noqa: F401


def test_helper_module_is_pure_no_provider_database_or_clock_imports():
    tree = ast.parse(inspect.getsource(hc))
    imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | \
               {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert imported <= {"__future__", "dataclasses", "datetime", "typing"}
    source = inspect.getsource(hc)
    assert "datetime.now" not in source and "utcnow" not in source and "await" not in source


@pytest.mark.asyncio
async def test_assess_only_makes_no_provider_request_and_mutates_nothing(etf_repo, verified_calendar, monkeypatch):
    days = sessions(etf_repo, (NOW - timedelta(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in days[:-3]])  # gaps present
    key = UUID(META["globalInstrumentId"])
    before = sorted(b.trading_date for b in etf_repo.persistence.load_daily_market_bars({key}))
    boom = AsyncMock(side_effect=AssertionError("provider or acquisition must not be reached"))
    monkeypatch.setattr(universe_module, "acquire_etf_history", boom)
    monkeypatch.setattr("app.etf_history.build_default_etf_history_provider", boom)
    cp = await checkpoint(etf_repo)
    progress_before = dict(cp._progress)
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=cp, assess_only=True)
    after = sorted(b.trading_date for b in etf_repo.persistence.load_daily_market_bars({key}))
    assert before == after and cp._progress == progress_before and boom.await_count == 0
    assert result["status"] == "SUCCESS_WITH_DATA" and result["windows_requested"] == 0 and result["observations"] == 0


async def _resume_with_claim(repo, seed, claim):
    rows, csv = universe(1)
    days = sessions(repo, (NOW - timedelta(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    key = UUID(rows[0]["globalInstrumentId"])
    repo.persistence.upsert_daily_market_bars([
        etf_bar(d, NOW).model_copy(update={"global_instrument_id": key, "provider_symbol": "FIXTURE1.NS"})
        for d in seed(days)])
    cp = await checkpoint(repo)
    isin = rows[0]["isin"]
    await cp.start("ETF_ONBOARD", isin)
    await cp.finish("ETF_ONBOARD", isin, CandidateState.COMPLETED, disposition=claim["status"], payload=claim)
    source = SimpleNamespace(active_global_etfs=AsyncMock(return_value=rows))
    async with httpx.AsyncClient(transport=httpx.MockTransport(_full_coverage_handler(rows, csv))) as client:
        await run_full_etf_cycle(repo, source, checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client,
                                 clock=lambda: NOW, sleep=AsyncMock())  # production path: no injected acquirer
    phase = next(p for p in etf_phase_progress(repo.persistence.cycle_run(cp.cycle_id))["phases"]
                 if p["phase"] == "HISTORY_ONBOARDING")
    return {k: phase[k] for k in ("succeeded", "partial", "skipped", "reused")}, cp.row("ETF_ONBOARD", isin)


CLAIM = {"status": "SUCCESS_WITH_DATA", "coverage": "COMPLETE", "observations": 0, "calendar_verified": True,
         "analytical_sufficiency": "SUFFICIENT", "persisted_sessions": 1300}


@pytest.mark.asyncio
async def test_persisted_complete_confirmed_by_stored_bars_stays_reused(etf_repo, verified_calendar):
    counts, row = await _resume_with_claim(etf_repo, lambda days: days, CLAIM)
    assert counts == {"succeeded": 0, "partial": 0, "skipped": 0, "reused": 1}
    assert row["payload"].get("revalidated") is None and _history_certified(row["payload"])


@pytest.mark.asyncio
async def test_persisted_complete_with_marker_is_demoted_when_stored_bars_have_gaps(etf_repo, verified_calendar):
    counts, row = await _resume_with_claim(etf_repo, lambda days: days[:700] + days[705:], CLAIM)
    assert counts == {"succeeded": 0, "partial": 1, "skipped": 0, "reused": 0}
    assert row["payload"]["revalidated"] is True and row["payload"]["coverage"] == "PARTIAL_SESSION_GAPS"
    assert _classify_historical_acquisition(row)["status"] == "PARTIAL_HISTORY"


@pytest.mark.asyncio
async def test_persisted_complete_is_demoted_when_the_calendar_is_no_longer_verified(etf_repo):
    counts, row = await _resume_with_claim(etf_repo, lambda days: days, CLAIM)  # default: nothing verified
    assert counts == {"succeeded": 0, "partial": 1, "skipped": 0, "reused": 0}
    assert row["payload"]["coverage"] == "PARTIAL_CALENDAR_UNVERIFIED"
    assert _classify_historical_acquisition(row)["status"] == "PARTIAL_HISTORY"


@pytest.mark.parametrize("coverage,sufficiency,expected", [
    ("COMPLETE", "SUFFICIENT", "ACQUIRED"),
    ("COMPLETE", "INSUFFICIENT", "PARTIAL_HISTORY"),
    ("COMPLETE_SINCE_VERIFIED_LISTING", "SUFFICIENT", "COMPLETE_SINCE_LISTING"),
    ("COMPLETE_SINCE_VERIFIED_LISTING", "INSUFFICIENT", "INSUFFICIENT_TRADING_HISTORY"),
    ("PARTIAL_OLDER_HISTORY_UNAVAILABLE", "SUFFICIENT", "PARTIAL_HISTORY"),
    ("PARTIAL_SESSION_GAPS", "SUFFICIENT", "PARTIAL_HISTORY"),
    ("PARTIAL_CALENDAR_UNVERIFIED", "SUFFICIENT", "PARTIAL_HISTORY"),
    ("INSUFFICIENT_HISTORY", "INSUFFICIENT", "INSUFFICIENT_TRADING_HISTORY"),
])
def test_every_coverage_value_maps_to_a_status_that_never_overstates(coverage, sufficiency, expected):
    disposition = "SUCCESS_WITH_DATA"
    payload = {"status": disposition, "coverage": coverage, "analytical_sufficiency": sufficiency, "calendar_verified": True}
    status = _classify_historical_acquisition({"disposition": disposition, "payload": payload})["status"]
    assert status == expected
    if status == "ACQUIRED":
        assert _history_certified(payload)  # ACQUIRED is reachable only through a certified COMPLETE payload


def test_sufficient_existing_history_is_acquired_only_when_certified():
    certified = {"status": "SUFFICIENT_EXISTING_HISTORY", "coverage": "COMPLETE", "calendar_verified": True,
                 "analytical_sufficiency": "SUFFICIENT"}
    row = {"disposition": "SUFFICIENT_EXISTING_HISTORY", "payload": certified}
    assert _classify_historical_acquisition(row)["status"] == "ACQUIRED"
    row["payload"] = {**certified, "coverage": "PARTIAL_SESSION_GAPS"}
    assert _classify_historical_acquisition(row)["status"] == "PARTIAL_HISTORY"


@pytest.mark.parametrize("coverage", ["COMPLETE", "COMPLETE_SINCE_VERIFIED_LISTING"])
def test_certified_coverage_without_the_verified_calendar_marker_is_never_acquired(coverage):
    payload = {"status": "SUCCESS_WITH_DATA", "coverage": coverage, "persisted_sessions": 1300}
    assert _classify_historical_acquisition({"disposition": "SUCCESS_WITH_DATA", "payload": payload})["status"] \
        not in ("ACQUIRED", "COMPLETE_SINCE_LISTING")


@pytest.mark.parametrize("exc,code", [
    (httpx.ConnectError("x"), "NSE_CONNECT_ERROR"), (httpx.ReadTimeout("x"), "NSE_READ_TIMEOUT"),
    (httpx.ConnectTimeout("x"), "NSE_CONNECT_TIMEOUT"), (httpx.RemoteProtocolError("x"), "NSE_REMOTE_PROTOCOL_ERROR"),
    (RuntimeError("secret detail"), "NSE_UNCLASSIFIED_EXCEPTION")])
def test_nse_reason_codes_survive_sanitization_and_work_plan_classification(exc, code):
    from app.etf_completion_work_plan import _source_issue
    reason = "NSE_ACQUISITION_FAILED:" + failure_code(exc)
    assert _safe_reason(reason) == reason and code in reason
    state, failed = classify_etf_evidence({"attempts": [{"metric": "MARKET_PRICE", "outcome": "TECHNICAL_FAILURE",
                                                          "reason": reason}]}, "FAILED")
    assert state == "ACQUISITION_FAILED" and failed == [f"MARKET_PRICE:{reason}"]
    assert "secret" not in "".join(failed)
    assert _source_issue({"reason": reason}) is False  # a transport error is retryable, not an identity-review issue


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["gaps", "short", "unverified", "complete"])
async def test_every_real_success_payload_carries_the_coverage_contract(etf_repo, monkeypatch, scenario):
    import app.etf_history_coverage as policy
    if scenario in ("gaps", "short", "complete"):
        monkeypatch.setattr(policy, "VERIFIED_CALENDAR_YEARS", frozenset(range(2000, 2100)))
    days = sessions(etf_repo, (NOW - timedelta(days=ETF_HISTORY_TARGET_DAYS)).date(), NOW.date())
    seed = {"gaps": days[:300] + days[303:], "short": days[-100:], "unverified": days, "complete": days}[scenario]
    etf_repo.persistence.upsert_daily_market_bars([etf_bar(d, NOW) for d in seed])
    result = await _ensure_etf_history(etf_repo, META, now=NOW, checkpoint=await checkpoint(etf_repo),
                                       provider=SimpleNamespace(closes=AsyncMock(return_value=[])))
    assert result["status"] in ("SUCCESS_WITH_DATA", "SUFFICIENT_EXISTING_HISTORY")
    for key in ("coverage", "analytical_sufficiency", "calendar_verified", "missing_sessions", "persisted_sessions"):
        assert key in result
    assert (result["status"] == "SUFFICIENT_EXISTING_HISTORY") == (scenario == "complete")
    assert _history_certified(result) == (scenario == "complete")


# --- legacy / injected / malformed payloads can never reach ACQUIRED -----------------------------------------------
_VALID = {"coverage": "COMPLETE", "calendar_verified": True, "analytical_sufficiency": "SUFFICIENT"}


@pytest.mark.parametrize("disposition", ["SUCCESS_WITH_DATA", "SUFFICIENT_EXISTING_HISTORY"])
@pytest.mark.parametrize("payload", [
    {},                                                                    # legacy: no coverage contract at all
    {"observations": 254},                                                 # legacy injected success dict
    {"coverage": None, "calendar_verified": True, "analytical_sufficiency": "SUFFICIENT"},
    {"coverage": ["COMPLETE"], "calendar_verified": True, "analytical_sufficiency": "SUFFICIENT"},   # malformed type
    {"coverage": {"v": "COMPLETE"}, "calendar_verified": True, "analytical_sufficiency": "SUFFICIENT"},
    {"coverage": "complete", "calendar_verified": True, "analytical_sufficiency": "SUFFICIENT"},      # wrong case
    {"coverage": "SOMETHING_NEW", "calendar_verified": True, "analytical_sufficiency": "SUFFICIENT"},
    {**_VALID, "calendar_verified": False},
    {**_VALID, "calendar_verified": "true"},                               # truthy but not the boolean marker
    {**_VALID, "calendar_verified": 1},
    {**_VALID, "calendar_verified": None},
    {k: v for k, v in _VALID.items() if k != "calendar_verified"},
    {**_VALID, "analytical_sufficiency": "INSUFFICIENT"},
    {**_VALID, "analytical_sufficiency": "sufficient"},
    {k: v for k, v in _VALID.items() if k != "analytical_sufficiency"},
])
def test_missing_malformed_or_legacy_success_payload_is_never_acquired(disposition, payload):
    result = _classify_historical_acquisition({"disposition": disposition, "payload": {"status": disposition, **payload}})
    assert result["status"] not in ("ACQUIRED", "COMPLETE_SINCE_LISTING")
    assert result["status"] in ("PARTIAL_HISTORY", "INSUFFICIENT_TRADING_HISTORY")
    assert _history_certified({"status": disposition, **payload}) is False


@pytest.mark.parametrize("payload", [None, [], "SUCCESS_WITH_DATA", 7])
def test_non_dict_payload_on_a_success_row_is_partial_not_a_crash(payload):
    result = _classify_historical_acquisition({"disposition": "SUCCESS_WITH_DATA", "payload": payload})
    assert result["status"] == "PARTIAL_HISTORY" and result["reason"] == "HISTORICAL_COVERAGE_NOT_VERIFIED"
    assert _history_certified(payload) is False


@pytest.mark.parametrize("coverage,expected", [("COMPLETE", "ACQUIRED"),
                                               ("COMPLETE_SINCE_VERIFIED_LISTING", "COMPLETE_SINCE_LISTING")])
def test_only_a_fully_verified_payload_qualifies(coverage, expected):
    payload = {**_VALID, "coverage": coverage}
    assert _history_certified(payload) is True
    assert _classify_historical_acquisition({"disposition": "SUCCESS_WITH_DATA", "payload": payload})["status"] == expected


@pytest.mark.parametrize("disposition,reason,expected", [
    ("TECHNICAL_FAILURE", "HISTORICAL_PRICE_PROVIDER_UNAVAILABLE:YFTzMissingError", "PROVIDER_UNAVAILABLE"),
    ("TECHNICAL_FAILURE", "VERIFIED_HISTORICAL_IDENTITY_MISMATCH:ISIN", "IDENTITY_MISMATCH"),
    ("TECHNICAL_FAILURE", "VERIFIED_HISTORICAL_IDENTITY_MISMATCH:PROVIDER_IDENTITY_UNAVAILABLE", "PROVIDER_UNAVAILABLE"),
    ("SUCCESS_EMPTY", None, "INSUFFICIENT_TRADING_HISTORY"),
    (None, None, "NOT_ATTEMPTED"),
])
def test_failure_and_identity_outcomes_are_preserved(disposition, reason, expected):
    row = {"disposition": disposition, "payload": {"reason": reason, "status": disposition}}
    assert _classify_historical_acquisition(row)["status"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", [
    {"status": "SUCCESS_WITH_DATA", "observations": 5},                       # legacy success dict
    {"status": "SUFFICIENT_EXISTING_HISTORY", "observations": 0},             # legacy reuse dict
    {"status": "SUCCESS_WITH_DATA", "coverage": ["COMPLETE"], "observations": 5},
])
async def test_legacy_or_malformed_persisted_success_is_partial_in_the_resume_path_not_reused(etf_repo, verified_calendar, claim):
    counts, row = await _resume_with_claim(etf_repo, lambda days: days, claim)
    assert counts == {"succeeded": 0, "partial": 1, "skipped": 0, "reused": 0}
    assert _classify_historical_acquisition(row)["status"] == "PARTIAL_HISTORY"


@pytest.mark.asyncio
async def test_injected_acquirer_returning_a_bare_success_dict_is_partial_not_succeeded(etf_repo):
    rows, csv = universe(1)
    cp = await checkpoint(etf_repo)

    async def acquirer(repository, row, *, now, checkpoint):
        return {"status": "SUCCESS_WITH_DATA", "provider": "YAHOO_FINANCE", "observations": 1300}  # no coverage contract
    source = SimpleNamespace(active_global_etfs=AsyncMock(return_value=rows))
    async with httpx.AsyncClient(transport=httpx.MockTransport(_full_coverage_handler(rows, csv))) as client:
        await run_full_etf_cycle(etf_repo, source, checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client,
                                 clock=lambda: NOW, sleep=AsyncMock(), history_acquirer=acquirer)
    phase = next(p for p in etf_phase_progress(etf_repo.persistence.cycle_run(cp.cycle_id))["phases"]
                 if p["phase"] == "HISTORY_ONBOARDING")
    assert (phase["succeeded"], phase["partial"]) == (0, 1)
    assert etf_repo.persistence.etf_radar_cycle(cp.cycle_id)["candidates"][0]["historical_acquisition"]["status"] == "PARTIAL_HISTORY"
