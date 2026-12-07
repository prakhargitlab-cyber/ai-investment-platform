"""One consistent read-only calendar snapshot per ETF cycle invocation, and the explicit P2 policy version."""
import asyncio
import json
from datetime import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

import app.etf_full_universe as module
from app.cycle_checkpoint import CycleCheckpoint
from app.etf_full_universe import _ensure_etf_history
from app.etf_opportunity_cycle import _trading_calendar, run_etf_radar_cycle, etf_cycle_result_to_dict
from app.etf_rule_engine import LIQUIDITY_EVIDENCE_UNVERIFIED, LIQUIDITY_POLICY_VERSION
from app.market_sessions import MarketCalendarException
from etf_liquidity_helpers import SCHEDULES
from test_etf_full_universe import checkpoint, universe
from test_etf_ingestion import META, NOW, repo
from test_etf_preflight import compatible_dispatch
from test_etf_product_evidence_quality import ID, NOW as EVIDENCE_NOW, evidence_fixture


def _handler(rows, csv, status='Closed', clock='16:00:00'):
    def handle(request):
        if request.url.path.endswith('.csv'):
            return httpx.Response(200, text=csv)
        if 'marketWatchApi' in request.url.path:
            return httpx.Response(200, json={'data': {'timestamp': NOW.strftime('%d-%b-%Y ') + clock,
                'navDate': NOW.strftime('%d-%b-%Y'), 'marketStatus': {'marketStatus': status},
                'data': [dict(symbol=r['primarySymbol'], series='EQ', identifier=r['primarySymbol'] + 'EQN',
                              lastPrice=100, totalTradedVolume=500000, nav=100) for r in rows]}})
        row = next(r for r in rows if r['primarySymbol'] == request.url.params['symbol'])
        return httpx.Response(200, json=dict(symbol=row['primarySymbol'], isin=row['isin'], isETFSec='true',
            isDelisted='false', isSuspended='false', activeSeries=['EQ'], marketType='N'))
    return handle


def _count_calendar(monkeypatch, store, *, schedules=lambda n: list(SCHEDULES), exceptions=lambda n: []):
    """Replace only the two read methods; ``n`` is the 1-based call number. Nothing is written."""
    calls = {'schedules': 0, 'exceptions': 0}

    def load(name, values):
        def read(markets=None):
            calls[name] += 1
            return values(calls[name])
        return read
    monkeypatch.setattr(store, 'load_market_schedules', load('schedules', schedules))
    monkeypatch.setattr(store, 'load_market_calendar_exceptions', load('exceptions', exceptions))
    return calls


async def _noop_history(repository, row, *, now, checkpoint):
    return {'status': 'SUCCESS_EMPTY', 'provider': None, 'observations': 0, 'reason': 'TEST'}


async def _run(repo, size, *, history=_noop_history, cp=None, **handler):
    rows, csv = universe(size)
    cp = cp or await checkpoint(repo)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler(rows, csv, **handler))) as client:
        await module.run_full_etf_cycle(repo, SimpleNamespace(active_global_etfs=AsyncMock(return_value=rows)),
            checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client, clock=lambda: NOW,
            sleep=AsyncMock(), history_acquirer=history)
    return repo.persistence.etf_radar_cycle(cp.cycle_id)


def _states(saved):
    return {c['liquidity_evidence']['volume_session']['state'] for c in saved['candidates']}


@pytest.mark.asyncio
@pytest.mark.parametrize('size', [2, 23])
async def test_calendar_loads_do_not_grow_with_the_universe(repo, monkeypatch, size):
    calls = _count_calendar(monkeypatch, repo.persistence)
    saved = await _run(repo, size)
    assert calls == {'schedules': 1, 'exceptions': 1}
    assert len(saved['candidates']) == size and _states(saved) == {'COMPLETE'}


@pytest.mark.asyncio
async def test_default_history_onboarding_reuses_the_same_snapshot(repo, monkeypatch):
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    monkeypatch.setattr('app.etf_history.build_default_etf_history_provider', lambda: provider)
    calls = _count_calendar(monkeypatch, repo.persistence)
    await _run(repo, 6, history=None)
    assert provider.closes.await_count > 0            # the history path really ran (offline stub)
    assert calls == {'schedules': 1, 'exceptions': 1}


@pytest.mark.asyncio
async def test_calendar_change_during_a_cycle_cannot_split_its_candidates(repo, monkeypatch):
    closed = MarketCalendarException('NSE', NOW.date(), 'CLOSED')
    _count_calendar(monkeypatch, repo.persistence, exceptions=lambda n: [] if n == 1 else [closed])
    assert _states(await _run(repo, 7)) == {'COMPLETE'}


@pytest.mark.asyncio
async def test_unreadable_calendar_fails_closed_with_bounded_attempts(repo, monkeypatch):
    def broken(n):
        raise RuntimeError('db down')
    calls = _count_calendar(monkeypatch, repo.persistence, schedules=broken)
    saved = await _run(repo, 9)
    assert calls['schedules'] == 2                     # start + one retry before the published pass, never per ETF
    assert _states(saved) == {'PROVISIONAL'}
    assert {c['liquidity_evidence']['volume_session']['reason'] for c in saved['candidates']} == {'TRADING_CALENDAR_UNAVAILABLE'}
    assert not any(c['actionable_recommendation']['is_actionable'] for c in saved['candidates'])


@pytest.mark.asyncio
async def test_transient_calendar_failure_recovers_for_the_whole_published_pass(repo, monkeypatch):
    def once(n):
        if n == 1:
            raise RuntimeError('db down')
        return list(SCHEDULES)
    calls = _count_calendar(monkeypatch, repo.persistence, schedules=once)
    assert _states(await _run(repo, 6)) == {'COMPLETE'} and calls['schedules'] == 2


@pytest.mark.asyncio
async def test_cancellation_then_recovery_reloads_the_calendar_once(repo, monkeypatch):
    calls = _count_calendar(monkeypatch, repo.persistence)
    cp = await checkpoint(repo)
    finish, done = cp.finish, 0

    async def interrupted(*args, **kwargs):
        nonlocal done
        await finish(*args, **kwargs)
        done += 1
        if done == 3:
            raise asyncio.CancelledError()
    monkeypatch.setattr(cp, 'finish', interrupted)
    with pytest.raises(asyncio.CancelledError):
        await _run(repo, 6, cp=cp)
    assert calls['schedules'] == 1 and repo.persistence.latest_etf_radar_cycle() is None
    restored = await CycleCheckpoint(repo.persistence, cp.cycle_id, cp.owner_id, run_blocking=repo._run_blocking_persistence).load()
    assert 'calendar' not in json.dumps(sorted((await restored.selection()).keys()))   # never persisted
    saved = await _run(repo, 6, cp=restored)
    assert calls['schedules'] == 2 and len(saved['candidates']) == 6


def test_cancellation_is_not_swallowed_by_the_fail_closed_loader():
    class Store:
        def load_market_schedules(self, markets=None):
            raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        _trading_calendar(Store())


def test_snapshot_is_immutable():
    schedules, exceptions = _trading_calendar(SimpleNamespace(load_market_schedules=lambda m: list(SCHEDULES),
                                                              load_market_calendar_exceptions=lambda m: []))
    assert isinstance(schedules, tuple) and isinstance(exceptions, tuple)


# 2026-09-27 (the fixture's session) is a Sunday; the envelope is stamped 16:00 IST / Closed.
_DAY = EVIDENCE_NOW.date()
_SPECIAL = MarketCalendarException('NSE', _DAY, 'SPECIAL_SESSION', time(9, 15), time(15, 30))


@pytest.mark.parametrize('exceptions,state', [
    ([_SPECIAL], 'COMPLETE'),
    ([MarketCalendarException('NSE', _DAY, 'SPECIAL_SESSION', time(9, 15), time(12, 0))], 'COMPLETE'),   # early close
    ([MarketCalendarException('NSE', _DAY, 'SPECIAL_SESSION', time(17, 0), time(18, 0))], 'PROVISIONAL'),  # evening session
    ([], 'CONFLICT'),                                                                                   # weekend
    ([MarketCalendarException('NSE', _DAY, 'CLOSED')], 'CONFLICT'),
])
def test_shared_snapshot_gives_the_same_verdict_as_a_per_etf_load(exceptions, state):
    store, _, _ = evidence_fixture()
    store.load_market_schedules = lambda markets=None: list(SCHEDULES)
    store.load_market_calendar_exceptions = lambda markets=None: list(exceptions)
    rows = [{'globalInstrumentId': str(ID), 'canonicalName': 'Synthetic', 'symbol': 'SYNTHETICETF', 'assetType': 'ETF',
             'exchange': 'NSE', 'status': 'ACTIVE'}]

    def evaluate(**kw):
        payload = etf_cycle_result_to_dict(run_etf_radar_cycle(rows, store, now=EVIDENCE_NOW, cycle_id=ID, **kw))
        return payload['candidates'][0]
    shared, loaded = evaluate(trading_calendar=_trading_calendar(store)), evaluate()
    assert shared == loaded
    assert shared['liquidity_evidence']['volume_session']['state'] == state


def test_known_unavailable_snapshot_is_not_reloaded():
    store, _, _ = evidence_fixture()

    def fail(markets=None):
        raise AssertionError('must not reload')
    store.load_market_schedules = store.load_market_calendar_exceptions = fail
    rows = [{'globalInstrumentId': str(ID), 'symbol': 'SYNTHETICETF', 'assetType': 'ETF', 'exchange': 'NSE', 'status': 'ACTIVE'}]
    result = run_etf_radar_cycle(rows, store, now=EVIDENCE_NOW, trading_calendar=())
    assert result.candidates[0].liquidity_evidence['volume_session']['reason'] == 'TRADING_CALENDAR_UNAVAILABLE'


@pytest.mark.asyncio
async def test_history_assessment_is_identical_with_and_without_the_snapshot(repo, monkeypatch):
    _count_calendar(monkeypatch, repo.persistence)
    cp = await checkpoint(repo)
    provider = SimpleNamespace(closes=AsyncMock(return_value=[]))
    results = [await _ensure_etf_history(repo, META, now=NOW, checkpoint=cp, provider=provider, trading_calendar=c)
               for c in (None, (tuple(SCHEDULES), ()))]
    assert results[0] == results[1]


# --- policy version -------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_new_full_cycle_carries_the_policy_version_and_held_evidence_through_persistence_and_api(repo, monkeypatch):
    _count_calendar(monkeypatch, repo.persistence)
    saved = await _run(repo, 2, status='Open', clock='11:00:00')
    assert saved['policy_version'] == LIQUIDITY_POLICY_VERSION
    assert {c['liquidity_evidence']['policy'] for c in saved['candidates']} == {LIQUIDITY_POLICY_VERSION}
    assert _states(saved) == {'PROVISIONAL'}
    held = [c for c in saved['candidates'] if c['liquidity_evidence']['hold_reason']]
    assert all(LIQUIDITY_EVIDENCE_UNVERIFIED in c['missing_data'] for c in held)
    import app.main as main
    monkeypatch.setattr(main, 'repository', SimpleNamespace(persistence=repo.persistence))

    async def read(fn, *args, **kwargs):
        return fn(*args, **kwargs)
    monkeypatch.setattr(main, '_radar_read', read)
    for body in (await main.etf_radar_current(), await main.etf_radar_cycle_status(saved['cycle_id'])):
        assert json.loads(json.dumps(body)) == saved


def test_new_bounded_cycle_result_carries_the_policy_version():
    payload = etf_cycle_result_to_dict(run_etf_radar_cycle([], evidence_fixture()[0], now=EVIDENCE_NOW))
    assert payload['policy_version'] == LIQUIDITY_POLICY_VERSION


def test_legacy_published_cycle_is_served_unchanged(repo):
    legacy = {'cycle_id': 'legacy', 'radar_version': 'ETF_RADAR_V1', 'as_of': NOW.isoformat(), 'ranked': [],
              'candidates': [{'symbol': 'OLD', 'disposition': 'EVALUATED', 'recommendation': 'OPPORTUNITY'}]}
    store = repo.persistence
    store.save_etf_radar_cycle('legacy', 'ETF_RADAR_V1', None, NOW, legacy)
    store.save_etf_radar_cycle('legacy', 'ETF_RADAR_V1', None, NOW, {**legacy, 'policy_version': LIQUIDITY_POLICY_VERSION})
    assert store.etf_radar_cycle('legacy') == legacy == store.latest_etf_radar_cycle()   # no rewrite, no back-fill
