"""NSE 3xx is never followed and is diagnosed without secrets; since-listing history is never shown as five-year/plain ACQUIRED."""
import logging

import httpx
import pytest

from app.etf_full_universe import _classify_historical_acquisition
from app.nse_etf_market import MARKET_URL, META_URL, failure_code, get_json, redirect_diagnostic


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [MARKET_URL, META_URL])
@pytest.mark.parametrize("status", [301, 302, 308])
async def test_redirect_is_not_followed_and_logs_only_host_and_path(url, status, caplog):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if "evil.example" in str(request.url):
            return httpx.Response(200, json={})
        return httpx.Response(status, headers={"location": "https://evil.example/moved/api?token=SECRET#frag",
                                               "set-cookie": "sid=SECRET"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING, logger="app.nse_etf_market"):
            with pytest.raises(httpx.HTTPStatusError) as raised:
                await get_json(client, url)
    assert len(seen) == 1 and "evil.example" not in seen[0]  # exactly one request, destination never contacted
    assert failure_code(raised.value) == f"NSE_HTTP_{status}"
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "evil.example" in logged and "/moved/api" in logged
    assert "SECRET" not in logged and "token" not in logged and "frag" not in logged


def test_redirect_diagnostic_handles_relative_missing_and_malformed_locations():
    make = lambda location: httpx.Response(301, headers={"location": location} if location is not None else {})
    assert redirect_diagnostic(make("/new/path?x=1")) == {"status": 301, "location_host": "RELATIVE", "location_path": "/new/path"}
    assert redirect_diagnostic(make(None))["location_host"] == "RELATIVE"
    assert redirect_diagnostic(make("https://[bad"))["location_host"] == "UNPARSEABLE"


@pytest.mark.parametrize("coverage,expected", [
    ("COMPLETE_SINCE_VERIFIED_LISTING", "COMPLETE_SINCE_LISTING"),
    ("PARTIAL_OLDER_HISTORY_UNAVAILABLE", "PARTIAL_HISTORY"),
    ("INSUFFICIENT_HISTORY", "INSUFFICIENT_TRADING_HISTORY"),
    ("COMPLETE", "ACQUIRED"),
])
def test_coverage_maps_to_distinct_candidate_status(coverage, expected):
    row = {"disposition": "SUCCESS_WITH_DATA", "payload": {"coverage": coverage, "persisted_sessions": 300,
           "calendar_verified": True, "analytical_sufficiency": "SUFFICIENT"}}
    result = _classify_historical_acquisition(row)
    assert result["status"] == expected and result["coverage"] == coverage and result["persisted_sessions"] == 300
