"""Offline approved-document trust, durability and cycle ownership regressions.

Every document and market response is synthetic; sockets cannot reach providers.
"""
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import socket
from threading import RLock
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest

import app.etf_full_universe as full
import app.etf_official_document_pipeline as document_pipeline
import app.etf_official_document_sources as sources
from app.cycle_checkpoint import CycleOwnershipLost
from app.etf_evidence import EtfMetric as M
from app.etf_official_document_fetch import BoundedFetchOutcome, BoundedFetchResult, BoundedOfficialDocumentFetcher
from app.etf_official_document_sources import (
    AccessTier, ApprovedDocumentSource, ApprovedDocumentType, ApprovedSourceRegistry,
)
from test_etf_full_universe import checkpoint, universe
from test_etf_ingestion import NOW, repo
from test_etf_document_trust import ID, ISIN, URL, profile, registry_for, seed_listing
from test_etf_official_document_fetch import _pdf_bytes
from test_etf_pre_deployment_correctness import seed_market_evidence
from test_etf_preflight import compatible_dispatch  # noqa: F401; fixture dispatcher accepts fenced calls
from app.etf_document_discovery import ingest_etf_facts_from_document
from app.etf_opportunity_cycle import run_etf_radar_cycle, run_etf_radar_cycle_async
from app.persistence import SqliteResearchPersistence
from app.settings import Settings


FUND_METRICS = (M.AUM, M.EXPENSE_RATIO, M.TRACKING_ERROR, M.TRACKING_DIFFERENCE)
DOCUMENT_URL = "https://fund.example.com/reviewed.pdf"


@pytest.fixture(autouse=True)
def no_provider_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Offline document tests must not contact a provider")
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def approved_document(row):
    return ApprovedSourceRegistry([ApprovedDocumentSource(
        instrument_id=UUID(int=999), isin=row['isin'], ticker=row['primarySymbol'],
        issuer_name="Fixture AMC", document_url=DOCUMENT_URL, document_host="fund.example.com",
        document_type=ApprovedDocumentType.FACTSHEET, approval_reference="offline-reviewed-document",
        access_tier=AccessTier.PUBLIC_UNAUTHENTICATED,
    )])


def document_text(row, *, day=None):
    day = day or NOW.date()
    return (f"Scheme: {row['canonicalName']}\nISIN: {row['isin']}\n"
            f"AUM: INR 5 crore (as of {day})\n"
            f"TER: 0.35% (as of {day})\n"
            f"Tracking Error: 0.12% (as of {day})\n"
            f"Tracking Difference: -0.06% (as of {day})\n")


def fetched_text(text):
    return BoundedFetchResult(
        BoundedFetchOutcome.FETCHED, "synthetic offline fetch", final_url=DOCUMENT_URL,
        normalized_text=text, normalized_text_sha256=sha256(text.encode()).hexdigest(), retrieved_at=NOW,
    )


async def run_offline_cycle(repo, monkeypatch, fetch):
    rows, csv = universe(1)
    row = rows[0]
    monkeypatch.setattr(sources, 'default_bounded_registry', lambda: approved_document(row))
    monkeypatch.setattr(document_pipeline, 'BoundedOfficialDocumentFetcher',
                        lambda *args, **kwargs: SimpleNamespace(fetch=fetch))
    repo.settings = SimpleNamespace(research_etf_official_document_fetch_enabled=True)
    cp = await checkpoint(repo)

    def handler(request):
        if request.url.path.endswith('.csv'):
            return httpx.Response(200, text=csv)
        if 'marketWatchApi' in request.url.path:
            return httpx.Response(200, json={'data': {
                'timestamp': NOW.strftime('%d-%b-%Y %H:%M:%S'), 'navDate': NOW.strftime('%d-%b-%Y'),
                'data': [{'symbol': row['primarySymbol'], 'series': 'EQ',
                          'identifier': row['primarySymbol']+'EQN', 'lastPrice': 100,
                          'totalTradedVolume': 500000, 'nav': 100}]}})
        return httpx.Response(200, json={
            'symbol': row['primarySymbol'], 'isin': row['isin'], 'isETFSec': 'true',
            'isDelisted': 'false', 'isSuspended': 'false', 'activeSeries': ['EQ'], 'marketType': 'N'})

    async def history(*args, **kwargs):
        return {'status': 'SUCCESS_EMPTY', 'reason': 'OFFLINE_HISTORY_ABSENT', 'observations': 0}

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await full.run_full_etf_cycle(repo, SimpleNamespace(active_global_etfs=AsyncMock(return_value=rows)),
            checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client,
            clock=lambda: NOW, sleep=AsyncMock(), history_acquirer=history)
    return row, cp


@pytest.mark.asyncio
@pytest.mark.parametrize('content', ['valid', 'missing'])
async def test_ownership_lost_during_document_fetch_prevents_evidence_and_attempt_writes(repo, monkeypatch, content):
    before = {}

    async def fetch(instrument_id, url):
        before['facts'] = len(repo.persistence.etf_facts(instrument_id))
        before['attempts'] = len(repo.persistence.etf_attempts(instrument_id))
        active = repo.persistence.active_cycle_run('ETF')
        repo.persistence.release_cycle_run(active['cycle_id'], active['owner_id'])
        row = universe(1)[0][0]
        text = document_text(row) if content == 'valid' else (
            f"Scheme: {row['canonicalName']}\nISIN: {row['isin']}\nNo fund metrics disclosed.\n")
        return fetched_text(text)

    with pytest.raises(CycleOwnershipLost):
        await run_offline_cycle(repo, monkeypatch, fetch)
    instrument_id = UUID(universe(1)[0][0]['globalInstrumentId'])
    assert len(repo.persistence.etf_facts(instrument_id)) == before['facts']
    assert len(repo.persistence.etf_attempts(instrument_id)) == before['attempts']
    assert repo.persistence.latest_etf_radar_cycle() is None


@pytest.mark.asyncio
async def test_real_approved_pdf_pipeline_feeds_all_four_metrics_into_full_publication(repo, monkeypatch):
    row = universe(1)[0][0]
    approved = sources.bind_approved_sources_to_canonical_universe(approved_document(row), [row])
    body = _pdf_bytes(document_text(row).splitlines())
    dispatched = []
    original_dispatch = repo._run_blocking_persistence

    async def dispatch(operation, *args, **kwargs):
        dispatched.append(operation.__name__)
        return await original_dispatch(operation, *args, **kwargs)

    repo._run_blocking_persistence = dispatch
    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=body, headers={'content-type': 'application/pdf'}))) as client:
        fetcher = BoundedOfficialDocumentFetcher(approved, Settings(), client=client, clock=lambda: NOW)
        _, cp = await run_offline_cycle(repo, monkeypatch, fetcher.fetch)

    assert 'ingest' in dispatched  # validation reads and writes share the persistence dispatcher
    instrument_id = UUID(row['globalInstrumentId'])
    facts = {f.metric: f for f in repo.persistence.etf_facts(instrument_id)}
    expected = {M.AUM: '50000000', M.EXPENSE_RATIO: '0.35', M.TRACKING_ERROR: '0.12',
                M.TRACKING_DIFFERENCE: '-0.06'}
    for metric, value in expected.items():
        assert facts[metric].value == Decimal(value)
        assert facts[metric].as_of_date == NOW.date()
        assert facts[metric].provenance.source_metadata['scheme_isin'] == row['isin']
        assert facts[metric].provenance.source_metadata['approval_reference'] == 'offline-reviewed-document'
    candidate = repo.persistence.etf_radar_cycle(cp.cycle_id)['candidates'][0]
    for name in ('aum', 'expense_ratio', 'tracking_error', 'tracking_difference'):
        assert candidate['screening_metrics'][name]['quality'] == 'VALID'
        assert candidate['document_acquisition']['facts'][name]['outcome'] == 'SUCCESS_WITH_DATA'
    refs = {ref['metric']: ref for ref in candidate['source_references']}
    assert all(refs[metric]['url'] == DOCUMENT_URL for metric in FUND_METRICS)
    factors = {f['factor']: f for f in candidate['rule_engine_result']['factor_results']}
    assert factors['COST']['status'] == factors['TRACKING_QUALITY']['status'] == 'SCORED'
    low_aum = next(g for g in candidate['risk_gates'] if g['gate_id'] == 'VERY_LOW_AUM')
    assert low_aum['triggered'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize('content', ['valid', 'stale', 'missing', 'conflicting_identity'])
async def test_document_facts_survive_reopen_and_bounded_publication_preserves_gaps(tmp_path, monkeypatch, content):
    path = tmp_path / 'approved-document.sqlite'
    store = SqliteResearchPersistence(path)
    seed_market_evidence(store)
    row = {'globalInstrumentId': str(ID), 'isin': ISIN, 'primarySymbol': 'FIXTURE',
           'canonicalName': 'Fixture ETF', 'assetType': 'ETF', 'status': 'ACTIVE', 'exchange': 'NSE'}
    # The real fetch/parser receives an approved, parseable PDF; only content varies.
    day = NOW.date() - timedelta(days=91 if content == 'stale' else 0)
    text = document_text(row, day=day)
    if content == 'missing':
        text = f"Scheme: Fixture ETF\nISIN: {ISIN}\nNo fund metrics disclosed.\n"
    elif content == 'conflicting_identity':
        text = text.replace(ISIN, 'IN0000000099')
    approved = sources.bind_approved_sources_to_canonical_universe(approved_document(row), [row])
    pdf = _pdf_bytes(text.splitlines())
    pipeline_profile = profile().model_copy(update={'known_domains': ['fund.example.com']})
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request:
                httpx.Response(200, content=pdf, headers={'content-type': 'application/pdf'}))) as client:
            pipeline = document_pipeline.EtfOfficialDocumentAcquisitionPipeline(
                approved, Settings(research_etf_official_document_fetch_enabled=True),
                fetcher=BoundedOfficialDocumentFetcher(approved, Settings(), client=client, clock=lambda: NOW),
                clock=lambda: NOW)
            result = await pipeline.acquire(store, pipeline_profile, DOCUMENT_URL)
        expected_outcome = ('TECHNICAL_FAILURE' if content == 'conflicting_identity' else
                            'SUCCESS_EMPTY' if content == 'missing' else 'SUCCESS_WITH_DATA')
        assert all(row['outcome'] == expected_outcome for row in result.facts.values())
    finally:
        store._connection.close()

    reopened = SqliteResearchPersistence(path)
    try:
        for metric in FUND_METRICS:
            assert bool(reopened.etf_facts(ID, metric)) is (content in {'valid', 'stale'})
        monkeypatch.setattr('app.etf_opportunity_cycle.run_etf_radar_cycle',
            lambda *args, **kwargs: run_etf_radar_cycle(*args, **kwargs, now=NOW))
        repository = SimpleNamespace(persistence=reopened, _persistence_worker_lock=RLock())
        cycle_id = UUID(int=888)
        await run_etf_radar_cycle_async(repository, None, candidate_ids=[ID], cycle_id=cycle_id)
        candidate = reopened.etf_radar_cycle(cycle_id)['candidates'][0]
        for name in ('aum', 'expense_ratio', 'tracking_error', 'tracking_difference'):
            observation = candidate['screening_metrics'][name]
            assert observation['quality'] == ('VALID' if content == 'valid' else 'UNAVAILABLE')
            if content != 'valid':
                assert observation['value'] is None
                assert observation['reason'] == ('STALE' if content == 'stale' else 'NO_PERSISTED_METRIC_EVIDENCE')
        factors = {f['factor']: f for f in candidate['rule_engine_result']['factor_results']}
        expected_status = 'SCORED' if content == 'valid' else 'UNAVAILABLE'
        assert factors['COST']['status'] == factors['TRACKING_QUALITY']['status'] == expected_status
        assert candidate['actionable_recommendation']['is_actionable'] is False
    finally:
        reopened._connection.close()


@pytest.mark.asyncio
async def test_unapproved_document_creates_neither_facts_nor_attempts(repo):
    row = universe(1)[0][0]
    fetch = AsyncMock(side_effect=AssertionError('unapproved URL reached fetcher'))
    pipeline = document_pipeline.EtfOfficialDocumentAcquisitionPipeline(
        approved_document(row), Settings(research_etf_official_document_fetch_enabled=True),
        fetcher=SimpleNamespace(fetch=fetch), clock=lambda: NOW)
    result = await pipeline.acquire(repo.persistence, profile(), DOCUMENT_URL + '/unapproved')
    assert result.status == 'NOT_APPROVED'
    fetch.assert_not_awaited()
    assert repo.persistence.etf_facts(ID) == []
    assert repo.persistence.etf_attempts() == []


def test_same_period_conflicting_document_preserves_all_four_original_metrics(repo):
    seed_listing(repo.persistence)
    row = {'canonicalName': 'Fixture ETF', 'isin': ISIN}
    original = document_text(row)
    ingest_etf_facts_from_document(repo.persistence, profile(), original, document_url=URL,
        registry=registry_for(original), clock=lambda: NOW, include_tracking=True)
    expected = {f.metric: f.value for f in repo.persistence.etf_facts(ID)}
    conflict = (original.replace('5 crore', '6 crore').replace('0.35%', '0.45%')
                .replace('0.12%', '0.22%').replace('-0.06%', '-0.16%'))
    result = ingest_etf_facts_from_document(repo.persistence, profile(), conflict, document_url=URL,
        registry=registry_for(conflict), clock=lambda: NOW, include_tracking=True)
    assert all(item['outcome'] == 'TECHNICAL_FAILURE' and
               'CONFLICTING_OFFICIAL_METRIC_FOR_PERIOD' in item['reason'] for item in result.values())
    assert {f.metric: f.value for f in repo.persistence.etf_facts(ID)} == expected
    assert len(repo.persistence.etf_facts(ID)) == 4


def test_legacy_document_default_preserves_two_metric_contract(repo):
    seed_listing(repo.persistence)
    text = document_text({'canonicalName': 'Fixture ETF', 'isin': ISIN})
    result = ingest_etf_facts_from_document(repo.persistence, profile(), text, document_url=URL,
        registry=registry_for(text), clock=lambda: NOW)
    assert set(result) == {'aum', 'expense_ratio'}
    assert {f.metric for f in repo.persistence.etf_facts(ID)} == {M.AUM, M.EXPENSE_RATIO}
    assert {a.metric for a in repo.persistence.etf_attempts(ID)} == {M.AUM, M.EXPENSE_RATIO}
