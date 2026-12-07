"""Verified NSE endpoint correction: www.nseindia.com answers the two ETF APIs with 301 -> www.nseindia.in (200 JSON,
full contract, certificate issued to National Stock Exchange of India Ltd). Hosts are pinned; redirects never followed."""
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import httpx
import pytest

from app.etf_evidence import EtfMetric
from app.etf_full_universe import BudgetClient
from app.etf_screening import NSE_OFFICIAL_MARKET_HOSTS
from app.nse_etf_market import MARKET_URL, META_URL, failure_code, get_json, verify_metadata
from test_etf_ingestion import ID, META, NOW, repo, snapshot  # noqa: F401
from test_etf_ingestion import ingest_quotes
from test_etf_product_evidence_quality import ID as EVIDENCE_ID, evidence_fixture, present

OLD_MARKET = MARKET_URL.replace("nseindia.in", "nseindia.com")
OLD_META = META_URL.replace("nseindia.in", "nseindia.com")
META_PAYLOAD = {"symbol": "TESTETF", "isin": META["isin"], "isETFSec": "true", "isDelisted": "false",
                "isSuspended": "false", "activeSeries": ["EQ"], "tempSuspendedSeries": [], "marketType": "N"}


def test_endpoints_are_pinned_to_the_verified_host_with_unchanged_paths_and_query():
    assert MARKET_URL == "https://www.nseindia.in/api/NextApi/apiClient/marketWatchApi?functionName=getETFData&parent=all&child=all"
    assert META_URL == "https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi"
    assert urlsplit(MARKET_URL).scheme == urlsplit(META_URL).scheme == "https"


@pytest.mark.asyncio
async def test_valid_200_fixtures_produce_nav_price_and_volume_evidence_from_the_new_host(repo):
    requested = []

    def handler(request):
        requested.append((request.url.host, request.url.path))
        if request.url.path.endswith(".csv"):
            return httpx.Response(200, text="Symbol,SecurityName,ISINNumber\nTESTETF,Test ETF,IN0000000021\n")
        if "marketWatchApi" in request.url.path:
            return httpx.Response(200, json=snapshot())
        return httpx.Response(200, json=META_PAYLOAD)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await ingest_quotes(repo, SimpleNamespace(structured_provider=AsyncMock()), [META], client, clock=lambda: NOW)
    assert result["status"] == "COMPLETED"
    api_hosts = {host for host, path in requested if "NextApi" in path}
    assert api_hosts == {"www.nseindia.in"}
    price = repo.persistence.etf_facts(ID, EtfMetric.MARKET_PRICE)[0]
    volume = repo.persistence.etf_facts(ID, EtfMetric.TRADING_VOLUME)[0]
    nav = repo.persistence.etf_navs(ID)[0]
    assert (price.value, volume.value, nav.nav) == (100, 500000, 99.5)  # NAV is never substituted for the close
    assert urlsplit(price.provenance.source_url).hostname == "www.nseindia.in"
    assert price.provenance.provider == "NSE" and price.provenance.authority == "OFFICIAL_EXCHANGE"


def test_valid_metadata_fixture_passes_identity_validation_and_conflicts_still_fail():
    verify_metadata(META_PAYLOAD, META)
    for field, value in (("isin", "IN9999999999"), ("isETFSec", "false"), ("isDelisted", "true")):
        with pytest.raises(ValueError, match="NSE_METADATA_IDENTITY_CONFLICT"):
            verify_metadata({**META_PAYLOAD, field: value}, META)


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [MARKET_URL, META_URL])
@pytest.mark.parametrize("status", [301, 302])
async def test_redirect_from_new_endpoints_is_rejected_without_following(url, status, caplog):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(status, headers={"location": "https://www.nseindia.com/elsewhere?token=SECRET"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with caplog.at_level(logging.WARNING, logger="app.nse_etf_market"):
            with pytest.raises(httpx.HTTPStatusError) as raised:
                await get_json(client, url)
    assert len(seen) == 1 and failure_code(raised.value) == f"NSE_HTTP_{status}"
    assert "SECRET" not in " ".join(r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_redirect_during_ingestion_is_a_source_failure_and_writes_no_evidence(repo):
    calls = []

    def handler(request):
        if request.url.path.endswith(".csv"):
            return httpx.Response(200, text="Symbol,SecurityName,ISINNumber\nTESTETF,Test ETF,IN0000000021\n")
        calls.append(request.url.host)
        return httpx.Response(301, headers={"location": "https://www.nseindia.in/x"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await ingest_quotes(repo, SimpleNamespace(structured_provider=AsyncMock()), [META], client, clock=lambda: NOW)
    assert result["status"] == "PARTIAL_FAILURE" and calls == ["www.nseindia.in"]  # one request, never followed
    assert all(a["outcome"] == "TECHNICAL_FAILURE" for a in result["instruments"][0]["attempts"])
    assert repo.persistence.etf_facts(ID, EtfMetric.MARKET_PRICE) == [] and repo.persistence.etf_navs(ID) == []


def budget_client(handler, *, limit=50, reserved=0):
    selection = {"request_reservations": reserved, "limits": {"max_requests": limit}}
    checkpoint = SimpleNamespace(save_selection=AsyncMock())
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return BudgetClient(client, checkpoint, selection, sleep=AsyncMock(), monotonic=lambda: 0.0), selection, checkpoint


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 429])
async def test_access_restrictions_still_abort_the_run(status):
    count = []
    transport, selection, _ = budget_client(lambda request: count.append(1) or httpx.Response(status))
    with pytest.raises(httpx.HTTPStatusError):
        await transport.get(MARKET_URL)
    assert selection["failure_reason"] == "NSE_ACCESS_RESTRICTED" and transport.abort == "NSE_ACCESS_RESTRICTED"
    with pytest.raises(RuntimeError, match="NSE_ACCESS_RESTRICTED"):
        await transport.get(META_URL)
    assert len(count) == 1 and selection["request_reservations"] == 1  # no further I/O or budget spent after the abort


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [OLD_MARKET, OLD_META, "https://www.nseindia.in/api/other",
    "https://www.nseindia.in.evil.example/api/NextApi/apiClient/GetQuoteApi", "http://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi",
    "https://example.com/api/NextApi/apiClient/GetQuoteApi"])
async def test_unapproved_and_unrelated_urls_are_rejected_before_any_request(url):
    count = []
    transport, selection, _ = budget_client(lambda request: count.append(1) or httpx.Response(200, json={}))
    with pytest.raises(ValueError, match="UNAPPROVED_ETF_PROVIDER_URL"):
        await transport.get(url)
    assert not count and selection["request_reservations"] == 0


@pytest.mark.asyncio
async def test_request_accounting_cache_retry_and_budget_are_unchanged():
    responses = iter([httpx.Response(503), httpx.Response(200, json={"ok": 1})])
    count = []
    transport, selection, checkpoint = budget_client(lambda request: count.append(1) or next(responses))
    first = await transport.get(META_URL, params={"symbol": "A"})
    again = await transport.get(META_URL, params={"symbol": "A"})  # cached: no request, no reservation
    assert first is again and len(count) == 2
    assert selection["request_reservations"] == 2 and selection["request_reservations_by_operation"] == {"NSE_HTTP": 2}
    assert checkpoint.save_selection.await_count == 2
    exhausted, _, _ = budget_client(lambda request: httpx.Response(200, json={}), limit=1, reserved=1)
    with pytest.raises(RuntimeError, match="ETF_REQUEST_BUDGET_EXHAUSTED"):
        await exhausted.get(MARKET_URL)


def test_official_market_host_set_is_exact():
    assert {"www.nseindia.in", "www.nseindia.com", "nseindia.com", "nsearchives.nseindia.com",
            "archives.nseindia.com"} == set(NSE_OFFICIAL_MARKET_HOSTS)
    for host in ("nseindia.in", "api.nseindia.in", "www.nseindia.in.evil.example", "nseindia.in.evil.example", "evil-nseindia.in"):
        assert host not in NSE_OFFICIAL_MARKET_HOSTS


@pytest.mark.parametrize("url,accepted", [
    ("https://www.nseindia.in/api/NextApi/apiClient/marketWatchApi", True),   # new verified host
    ("https://www.nseindia.com/api/NextApi/apiClient/marketWatchApi", True),  # previously persisted evidence stays valid
    ("https://nsearchives.nseindia.com/content/x", True),
    ("http://www.nseindia.in/api/x", False), ("https://nseindia.in/api/x", False), ("https://api.nseindia.in/x", False),
    ("https://www.nseindia.in.evil.example/x", False), ("https://www.nseindia.in:8443/x", False),
    ("https://user@www.nseindia.in/x", False), ("https://synthetic.invalid/quote", False),
])
def test_entry_session_evidence_host_gate(url, accepted):
    store, selected, full = evidence_fixture()
    for metric in ("MARKET_PRICE", "TRADING_VOLUME", "BID_ASK_SPREAD"):
        selected[metric].provenance.source_url = url
    candidate = present(store, selected, full)
    assert candidate["entry_inputs"]["verified"] is accepted
    if not accepted:
        assert candidate["actionable_recommendation"]["is_actionable"] is False
