"""HTTP-level regression for GET /api/v1/etf-radar/cycles/{id}/status evidence_outcome_summary.

Deterministic in-memory SQLite store and synthetic selections only: no real database, provider request or deploy.
"""
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.main import app as fastapi_app
from app.persistence import SqliteResearchPersistence
from app.repository import ResearchRepository
from app.etf_phase_progress import record_etf_phase

SUMMARY = {'NOT_ACQUIRED': {'-': 3}, 'ACQUISITION_FAILED': {'AUM:HTTP_FAILURE': 2},
           'EVIDENCE_INCOMPLETE': {'TER:MISSING_EVIDENCE': 4, 'AUM:MISSING_EVIDENCE': 4}, 'VALID': {'-': 1}}
UNIVERSE = [{'isin': 'IN0000000001'}, {'isin': 'IN0000000002'}]


def _store():
    import sqlite3
    store = SqliteResearchPersistence()
    store._connection = sqlite3.connect(':memory:', check_same_thread=False)
    store._connection.row_factory = sqlite3.Row
    store._connection.execute('PRAGMA foreign_keys = ON')
    store.migrate()
    return store


@pytest.fixture
def repo():
    return ResearchRepository(persistence=_store())


def seed(repo, monkeypatch, selection_extra, *, lifecycle='RUNNING', terminal_status=None):
    # The in-memory store allows one claimed cycle at a time, so each call gets its own isolated store.
    repo = ResearchRepository(persistence=_store())
    cycle_id = str(uuid4())
    store = repo.persistence
    store.create_cycle_run(cycle_id, {}, market='ETF')
    assert store.claim_cycle_run(cycle_id, 'owner')
    store.update_cycle_run(cycle_id, 'owner', selection={'scope': 'FULL_OFFICIAL_NSE_ETF', 'universe': UNIVERSE,
                                                         **selection_extra})
    if terminal_status:
        with store._connection:
            store._connection.execute('UPDATE global_opportunity_cycle_run SET status=? WHERE cycle_id=?',
                                      (terminal_status, cycle_id))
    monkeypatch.setattr(main, 'repository', repo)
    monkeypatch.setattr(store, 'opportunity_job', lambda _: {'status': lifecycle, 'cycle_id': cycle_id}, raising=False)
    return cycle_id


def get(cycle_id):
    response = TestClient(fastapi_app).get(f'/api/v1/etf-radar/cycles/{cycle_id}/status')
    assert response.status_code == 200, response.text
    return response.json()


def test_persisted_summary_appears_in_http_json(repo, monkeypatch):
    body = get(seed(repo, monkeypatch, {'evidence_outcome_summary': SUMMARY}))
    summary = body['evidence_outcome_summary']
    assert summary['version'] == 'ETF_EVIDENCE_OUTCOME_SUMMARY_V1'
    assert summary['classes']['EVIDENCE_INCOMPLETE'] == {
        'count': 8, 'reasons': {'AUM:MISSING_EVIDENCE': 4, 'TER:MISSING_EVIDENCE': 4}}
    assert summary['classes']['ACQUISITION_FAILED']['reasons'] == {'AUM:HTTP_FAILURE': 2}
    assert summary['classes']['NOT_ACQUIRED']['count'] == 3 and summary['classes']['VALID']['count'] == 1
    assert summary['reason_occurrences'] == 14


def test_missing_or_empty_summary_is_null_not_zero(repo, monkeypatch):
    assert get(seed(repo, monkeypatch, {}))['evidence_outcome_summary'] is None
    assert get(seed(repo, monkeypatch, {'evidence_outcome_summary': {}}))['evidence_outcome_summary'] is None
    assert get(seed(repo, monkeypatch, {'evidence_outcome_summary': 'oops'}))['evidence_outcome_summary'] is None


def test_invalid_reason_codes_and_malformed_counts_are_sanitized_in_the_response(repo, monkeypatch):
    raw = {'EVIDENCE_INCOMPLETE': {'TER:MISSING': 2, 'password=hunter2': 9, 'https://x.example/?token=abc': 5,
                                   'lower case free text': 4, 'AUM:NEG': -1, 'AUM:BOOL': True, 'AUM:STR': '7',
                                   'AUM:FLOAT': 1.5},
           'UNKNOWN_CLASS': {'A:B': 3}, 'VALID': ['not', 'a', 'dict'], 'ACQUISITION_FAILED': {'X': None}}
    body = get(seed(repo, monkeypatch, {'evidence_outcome_summary': raw}))
    assert body['evidence_outcome_summary']['classes'] == {
        'EVIDENCE_INCOMPLETE': {'count': 2, 'reasons': {'TER:MISSING': 2}},
        'ACQUISITION_FAILED': {'count': 0, 'reasons': {}}}
    dumped = json.dumps(body)
    for leaked in ('hunter2', 'token=abc', 'free text', 'UNKNOWN_CLASS'):
        assert leaked not in dumped


@pytest.mark.parametrize('status', ['FAILED', 'CANCELLED'])
def test_terminal_cycles_keep_a_readable_summary_and_final_counters(repo, monkeypatch, status):
    class Checkpoint:
        async def save_selection(self, selection):
            pass
    import asyncio
    selection = {'evidence_outcome_summary': json.loads(json.dumps(SUMMARY))}
    asyncio.run(record_etf_phase(Checkpoint(), selection, 'HISTORY_ONBOARDING', total=2,
                                 events=[('IN0000000001', 'PARTIAL'), ('IN0000000002', 'FAILED')]))
    cycle_id = seed(repo, monkeypatch, selection, lifecycle=status, terminal_status=status)
    body = get(cycle_id)
    assert body['status'] == status
    assert body['evidence_outcome_summary']['classes']['EVIDENCE_INCOMPLETE']['count'] == 8
    history = next(p for p in body['etf_phase_progress']['phases'] if p['phase'] == 'HISTORY_ONBOARDING')
    assert (history['partial'], history['failed'], history['remaining']) == (1, 1, 0)


def test_existing_status_fields_are_unchanged_and_summary_is_additive(repo, monkeypatch):
    with_summary = get(seed(repo, monkeypatch, {'evidence_outcome_summary': SUMMARY}))
    without = get(seed(repo, monkeypatch, {}))
    for body in (with_summary, without):
        assert body['status'] == 'RUNNING' and body['scope'] == 'FULL_OFFICIAL_NSE_ETF'
        assert body['coverage'] == {'official': 2, 'completed': 0, 'stages': {
            'baseline': {'completed': 0, 'total': 2}, 'onboarding': {'completed': 0, 'total': 2}}}
        assert body['etf_phase_progress']['overall_percentage'] is None
        assert body['etf_phase_progress']['version'] == 'ETF_PHASE_PROGRESS_V1'
    keys = lambda b: set(b) - {'cycle_id', 'evidence_outcome_summary'}
    assert keys(with_summary) == keys(without)
    assert set(with_summary) - set(without) == set()  # key is always present, null when unrecorded
    assert 'evidence_outcome_summary' in without


def test_status_read_is_read_only_and_issues_no_provider_request(repo, monkeypatch):
    cycle_id = seed(repo, monkeypatch, {'evidence_outcome_summary': SUMMARY})
    repo = main.repository
    before = repo.persistence.cycle_run(cycle_id)
    import socket
    def forbidden(*a, **k):
        raise AssertionError('status endpoint must not perform network I/O')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    get(cycle_id)
    after = repo.persistence.cycle_run(cycle_id)
    assert before['selection'] == after['selection'] and before['status'] == after['status']
