"""The five evidence states stay distinct; provider free text never reaches the persisted summary."""
import pytest

from app.etf_full_universe import classify_etf_evidence


def attempt(metric, outcome, reason=None):
    return {"metric": metric, "outcome": outcome, "reason": reason}


def readiness(requirement, status, role="MANDATORY"):
    return {"requirement": requirement, "role": role, "applicability": "APPLICABLE", "status": status}


def test_valid_evidence():
    assert classify_etf_evidence({"status": "READY", "attempts": []}, "VERIFIED") == ("VALID", [])


def test_no_acquisition_result_is_not_acquired_never_success():
    assert classify_etf_evidence(None, "FAILED") == ("NOT_ACQUIRED", ["NO_ACQUISITION_RESULT"])


def test_attempted_and_failed_reports_metric_and_fixed_code_only():
    acquisition = {"attempts": [
        attempt("NAV", "TECHNICAL_FAILURE", "NSE_ACQUISITION_FAILED:NSE_NAV_PARSE_REJECTED"),
        attempt("MARKET_PRICE", "TECHNICAL_FAILURE", "secret token=abc leaked in text"),
        attempt("IDENTITY", "SUCCESS_WITH_DATA")]}
    klass, reasons = classify_etf_evidence(acquisition, "FAILED")
    assert klass == "ACQUISITION_FAILED"
    assert reasons == ["MARKET_PRICE:UNSPECIFIED", "NAV:NSE_ACQUISITION_FAILED:NSE_NAV_PARSE_REJECTED"]
    assert "token" not in " ".join(reasons).lower()


@pytest.mark.parametrize("status", ["MISSING", "NOT_IMPLEMENTED", "GENUINELY_UNAVAILABLE", "UNKNOWN_AS_OF"])
def test_clean_acquisition_with_missing_mandatory_evidence_is_incomplete_not_failed(status):
    acquisition = {"attempts": [attempt("NAV", "SUCCESS_WITH_DATA")],
                   "readiness": [readiness("EXPENSE_RATIO", status), readiness("MARKET_PRICE", "READY_FRESH"),
                                 readiness("TRACKING_ERROR", "MISSING", role="SUPPORTING")]}
    klass, reasons = classify_etf_evidence(acquisition, "INCOMPLETE")
    assert (klass, reasons) == ("EVIDENCE_INCOMPLETE", [f"EXPENSE_RATIO:{status}"])


def test_incomplete_without_readiness_detail_is_still_not_success():
    assert classify_etf_evidence({"attempts": []}, "INCOMPLETE") == (
        "EVIDENCE_INCOMPLETE", ["MANDATORY_EVIDENCE_NOT_READY"])
