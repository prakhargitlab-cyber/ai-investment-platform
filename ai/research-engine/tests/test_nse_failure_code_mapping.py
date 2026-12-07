import re

import httpx
import pytest

from app.etf_full_universe import _safe_reason
from app.nse_etf_market import NseContractError, failure_code

REQUEST = httpx.Request("GET", "https://www.nseindia.in/x")


@pytest.mark.parametrize("exc,expected", [
    (httpx.ConnectError("boom", request=REQUEST), "NSE_CONNECT_ERROR"),
    (httpx.ReadTimeout("slow", request=REQUEST), "NSE_READ_TIMEOUT"),
    (httpx.ConnectTimeout("slow", request=REQUEST), "NSE_CONNECT_TIMEOUT"),
    (httpx.RemoteProtocolError("bad", request=REQUEST), "NSE_REMOTE_PROTOCOL_ERROR"),
    (httpx.HTTPStatusError("x", request=REQUEST, response=httpx.Response(503, request=REQUEST)), "NSE_HTTP_503"),
    (NseContractError("NSE_METADATA_IDENTITY_CONFLICT"), "NSE_METADATA_IDENTITY_CONFLICT"),
    (ValueError("anything with /secret/path"), "NSE_UNCLASSIFIED_EXCEPTION"),
    (KeyError("k"), "NSE_UNCLASSIFIED_EXCEPTION"),
])
def test_exception_maps_to_a_bounded_uppercase_code(exc, expected):
    code = failure_code(exc)
    assert code == expected and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code)


@pytest.mark.parametrize("exc", [httpx.ConnectError("x", request=REQUEST), httpx.ReadTimeout("x", request=REQUEST)])
def test_durable_reason_filter_no_longer_truncates_the_cause(exc):
    reason = f"NSE_ACQUISITION_FAILED:{failure_code(exc)}"
    assert _safe_reason(reason) == reason  # previously 'NSE_ACQUISITION_FAILED:C' / ':R'
