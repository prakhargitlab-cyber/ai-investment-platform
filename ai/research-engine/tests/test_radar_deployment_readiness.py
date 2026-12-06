"""Fresh-deployment prerequisite checks over synthetic DB and HTTP fixtures."""
import copy
import asyncio
from datetime import datetime, timezone
from threading import RLock
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from app.persistence import DisabledResearchPersistence, SqliteResearchPersistence
from app.portfolio_orchestration import PortfolioResearchOrchestrator, PortfolioServiceUnavailableError
from app.radar_deployment_readiness import read_radar_deployment_readiness
from test_etf_preflight import ADMIN


NOW = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)


def canonical_ready():
    return {key: {'status': 'READY', 'canonical_count': count, 'codes': []}
            for key, count in (('equity', 3), ('etf', 2))}


@pytest.fixture
def ready_deployment(monkeypatch, repo):
    """Supply actual prerequisite storage plus a synthetic canonical GET contract.

    Legacy admission tests keep exercising their real authorization/worker paths;
    this fixture supplies the new dependency rather than bypassing its guard.
    """
    import sqlite3
    import app.main as main
    replacement = sqlite3.connect(':memory:', check_same_thread=False)
    replacement.row_factory = sqlite3.Row
    repo.persistence._connection.backup(replacement)
    repo.persistence._connection.close()
    repo.persistence._connection = replacement
    monkeypatch.setattr(main, 'repository', repo)
    monkeypatch.setattr(main.settings, 'research_live_enabled', True)
    monkeypatch.setattr(main.settings, 'research_demo_enabled', False)
    monkeypatch.setattr(main.settings, 'research_persistence_enabled', True)
    source = AsyncMock(return_value=canonical_ready())
    monkeypatch.setattr(main.portfolio_orchestrator, 'radar_deployment_readiness', source)
    return source


@pytest.fixture
def dependencies():
    store = SqliteResearchPersistence()
    settings = SimpleNamespace(environment='LOCAL', research_live_enabled=True,
        research_demo_enabled=False, research_persistence_enabled=True,
        research_opportunity_recovery_paused=True, research_opportunity_scheduler_enabled=False,
        research_equity_manual_execution_enabled=True, research_etf_full_universe_execution_enabled=True)
    async def dispatch(operation, *args, **kwargs):
        return operation(*args, **kwargs)
    repository = SimpleNamespace(persistence=store, settings=settings,
        _run_blocking_persistence=dispatch, _persistence_worker_lock=RLock())
    source = SimpleNamespace(radar_deployment_readiness=AsyncMock(return_value=canonical_ready()))
    yield repository, source, settings
    store._connection.close()


async def readiness(dependencies):
    repository, source, settings = dependencies
    return await read_radar_deployment_readiness(repository, source, settings,
        identity_headers=ADMIN, correlation_id='synthetic-correlation', now=NOW)


@pytest.mark.asyncio
async def test_ready_reads_only_and_does_not_require_existing_market_evidence(dependencies):
    repository, source, _ = dependencies
    before = list(repository.persistence._connection.iterdump())
    changes = repository.persistence._connection.total_changes
    queries = []
    repository.persistence._connection.set_trace_callback(queries.append)
    result = await readiness(dependencies)
    assert result['status'] == 'READY' and result['checked_at'] == NOW.isoformat()
    assert all(item['can_submit'] for item in result['radars'].values())
    assert list(repository.persistence._connection.iterdump()) == before
    assert repository.persistence._connection.total_changes == changes
    assert any('query_only=ON' in query for query in queries)
    assert not any(query.lstrip().upper().startswith(('INSERT', 'UPDATE', 'DELETE', 'CREATE', 'DROP')) for query in queries)
    assert source.radar_deployment_readiness.await_args.kwargs == {
        'identity_headers': ADMIN, 'correlation_id': 'synthetic-correlation'}
    assert repository.persistence.active_cycle_run('NSE') is None
    assert repository.persistence.active_cycle_run('ETF') is None


@pytest.mark.asyncio
async def test_old_universe_failure_cannot_override_current_ready_or_hide_published_research(dependencies):
    repository, source, _ = dependencies
    store = repository.persistence
    failed_id = '00000000-0000-0000-0000-000000000801'
    published_id = '00000000-0000-0000-0000-000000000802'
    store.create_cycle_run(failed_id, {}, market='ETF')
    assert store.claim_cycle_run(failed_id, 'synthetic-former-worker')
    store.update_cycle_run(failed_id, 'synthetic-former-worker', status='FAILED',
                           error_code='ETF_CANONICAL_UNIVERSE_EMPTY')
    published = {'cycle_id': published_id, 'candidates': [], 'synthetic_fixture': True}
    store.save_etf_radar_cycle(published_id, 'fixture', 'fixture-correlation', NOW, published)
    canonical = canonical_ready()
    canonical['etf']['canonical_count'] = 359
    source.radar_deployment_readiness.return_value = canonical
    before = list(store._connection.iterdump())
    changes = store._connection.total_changes

    result = await readiness(dependencies)

    assert result['radars']['ETF'] == {
        'status': 'READY', 'canonical_count': 359, 'codes': [],
        'can_submit': True, 'active_cycle_id': None,
    }
    assert store.cycle_run(failed_id)['error_code'] == 'ETF_CANONICAL_UNIVERSE_EMPTY'
    assert store.latest_etf_radar_cycle() == published
    assert list(store._connection.iterdump()) == before
    assert store._connection.total_changes == changes


@pytest.mark.asyncio
@pytest.mark.parametrize('status,code,retryable', [
    ('INITIALIZING', 'ETF_INITIALIZATION_IN_PROGRESS', True),
    ('BLOCKED', 'ETF_INITIALIZATION_REQUIRED', False),
    ('FAILED', 'ETF_INITIALIZATION_INTERRUPTED', False),
    ('FAILED', 'ETF_OFFICIAL_SOURCE_UNAVAILABLE', True),
    ('BLOCKED', 'ETF_CANONICAL_UNIVERSE_EMPTY', False),
    ('FAILED', 'ETF_SECURITY_MASTER_UNAVAILABLE', True),
    ('FAILED', 'ETF_OFFICIAL_IDENTITY_INVALID', False),
])
async def test_dependency_states_are_explicit_without_fabricated_empty_ready(dependencies, status, code, retryable):
    _, source, _ = dependencies
    payload = canonical_ready()
    payload['etf'] = {'status': status, 'canonical_count': 0,
        'codes': [{'code': code, 'message': 'Synthetic dependency state', 'retryable': retryable}]}
    source.radar_deployment_readiness.return_value = payload
    result = await readiness(dependencies)
    assert result['radars']['ETF']['status'] == status
    assert not result['radars']['ETF']['can_submit']
    assert result['radars']['EQUITY']['can_submit']
    assert result['radars']['ETF']['codes'][0]['code'] == code


@pytest.mark.asyncio
@pytest.mark.parametrize('equity_status', ['BLOCKED', 'INITIALIZING'])
async def test_first_etf_classification_blocks_both_radars_without_an_initialization_deadlock(dependencies, equity_status):
    _, source, _ = dependencies
    source.radar_deployment_readiness.return_value = {
        'equity': {'status': equity_status, 'canonical_count': 3, 'codes': [{
            'code': 'EQUITY_ETF_CLASSIFICATION_REQUIRED', 'message': 'Synthetic first classification required',
            'retryable': equity_status == 'INITIALIZING'}]},
        'etf': {'status': 'BLOCKED', 'canonical_count': 0, 'codes': [{
            'code': 'ETF_CANONICAL_UNIVERSE_EMPTY', 'message': 'Synthetic empty ETF reference', 'retryable': False}]},
        'etf_initialization_allowed': True,
    }
    result = await readiness(dependencies)
    assert result['radars']['EQUITY']['status'] == equity_status
    assert result['radars']['ETF']['status'] == 'BLOCKED'
    assert all(not radar['can_submit'] for radar in result['radars'].values())
    assert result['radars']['EQUITY']['codes'][0]['code'] == 'EQUITY_ETF_CLASSIFICATION_REQUIRED'


@pytest.mark.asyncio
@pytest.mark.parametrize('mutate', [
    lambda p: p.pop('etf'),
    lambda p: p['etf'].update(status='UNKNOWN'),
    lambda p: p['etf'].update(canonical_count=True),
    lambda p: p['etf'].update(canonical_count=-1),
    lambda p: p['etf'].update(canonical_count=0),
    lambda p: p['etf'].update(codes='not-a-list'),
    lambda p: p['etf'].update(status='BLOCKED', codes=[{
        'code': 'ETF_CANONICAL_UNIVERSE_EMPTY', 'message': 'Synthetic bounded diagnostic', 'retryable': False}] * 65),
    lambda p: p['etf'].update(status='BLOCKED', codes=[]),
    lambda p: p['etf'].update(codes=[{'code': 'PRIVATE_TOKEN_VALUE', 'message': 'private', 'retryable': False}]),
])
async def test_malformed_dependency_payload_is_sanitized_and_blocked(dependencies, mutate):
    _, source, _ = dependencies
    payload = canonical_ready()
    mutate(payload)
    source.radar_deployment_readiness.return_value = payload
    result = await readiness(dependencies)
    assert result['status'] == 'BLOCKED'
    assert all(r['canonical_count'] is None and not r['can_submit'] for r in result['radars'].values())
    assert all(r['codes'][0]['code'] == 'CANONICAL_READINESS_INVALID_RESPONSE' for r in result['radars'].values())
    assert 'PRIVATE_TOKEN_VALUE' not in str(result)


@pytest.mark.asyncio
async def test_unavailable_dependency_is_not_reported_as_empty_universe(dependencies):
    _, source, _ = dependencies
    source.radar_deployment_readiness.side_effect = PortfolioServiceUnavailableError('PRIVATE_INTERNAL_ERROR')
    result = await readiness(dependencies)
    assert result['radars']['ETF']['canonical_count'] is None
    assert result['radars']['ETF']['codes'][0]['code'] == 'CANONICAL_READINESS_UNAVAILABLE'
    assert 'PRIVATE_INTERNAL_ERROR' not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize('flag,value,code', [
    ('research_live_enabled', False, 'RESEARCH_LIVE_NON_DEMO_REQUIRED'),
    ('research_demo_enabled', True, 'RESEARCH_LIVE_NON_DEMO_REQUIRED'),
    ('research_persistence_enabled', False, 'RESEARCH_PERSISTENCE_DISABLED'),
    ('research_equity_manual_execution_enabled', False, 'RECOVERY_PAUSED'),
    ('research_opportunity_scheduler_enabled', True, 'RECOVERY_PAUSED'),
    ('environment', 'PRD', 'RECOVERY_PAUSED'),
])
async def test_existing_configuration_flags_remain_enforced(dependencies, flag, value, code):
    _, _, settings = dependencies
    setattr(settings, flag, value)
    result = await readiness(dependencies)
    assert not result['radars']['EQUITY']['can_submit']
    assert code in [item['code'] for item in result['radars']['EQUITY']['codes']]


@pytest.mark.asyncio
async def test_etf_full_universe_authorization_is_independent(dependencies):
    _, _, settings = dependencies
    settings.research_etf_full_universe_execution_enabled = False
    settings.research_etf_manual_execution_enabled = True
    result = await readiness(dependencies)
    assert result['radars']['EQUITY']['can_submit']
    assert not result['radars']['ETF']['can_submit']
    assert result['radars']['ETF']['codes'][0]['code'] == 'FULL_UNIVERSE_EXECUTION_NOT_AUTHORIZED'


@pytest.mark.asyncio
async def test_missing_calendar_and_missing_schema_are_explicit(dependencies):
    repository, _, _ = dependencies
    with repository.persistence._connection:
        repository.persistence._connection.execute('DELETE FROM market_trading_schedules')
    result = await readiness(dependencies)
    assert result['radars']['ETF']['codes'][0]['code'] == 'NSE_SESSION_CALENDAR_UNAVAILABLE'
    with repository.persistence._connection:
        repository.persistence._connection.execute('DROP TABLE etf_radar_cycles')
    result = await readiness(dependencies)
    assert result['radars']['ETF']['codes'][0]['code'] == 'RESEARCH_STORAGE_UNAVAILABLE'


@pytest.mark.asyncio
async def test_calendar_gate_matches_the_existing_nse_session_lookup(dependencies):
    repository, _, _ = dependencies
    with repository.persistence._connection:
        repository.persistence._connection.execute(
            "UPDATE market_trading_schedules SET market_code='XNSE' WHERE market_code='NSE'")
    result = await readiness(dependencies)
    assert not result['radars']['ETF']['can_submit']
    assert result['radars']['ETF']['codes'][0]['code'] == 'NSE_SESSION_CALENDAR_UNAVAILABLE'


@pytest.mark.asyncio
async def test_disabled_persistence_never_opens_a_connection(dependencies):
    repository, _, _ = dependencies
    repository.persistence = DisabledResearchPersistence()
    result = await readiness(dependencies)
    assert not result['radars']['ETF']['can_submit']
    assert result['radars']['ETF']['codes'][0]['code'] == 'RESEARCH_PERSISTENCE_DISABLED'


@pytest.mark.asyncio
async def test_active_cycle_is_reported_without_claim_or_progress_mutation(dependencies):
    repository, _, _ = dependencies
    from uuid import UUID
    key = str(UUID(int=1))
    repository.persistence.create_cycle_run(key, {}, market='ETF')
    before = copy.deepcopy(repository.persistence.cycle_run(key))
    result = await readiness(dependencies)
    assert result['radars']['ETF']['active_cycle_id'] == key
    assert not result['radars']['ETF']['can_submit']
    assert result['radars']['EQUITY']['can_submit']
    assert repository.persistence.cycle_run(key) == before


@pytest.mark.asyncio
async def test_orchestrator_get_uses_only_readonly_route_and_forwards_identity():
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=canonical_ready())
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        orchestrator = object.__new__(PortfolioResearchOrchestrator)
        orchestrator._client = client
        orchestrator.settings = SimpleNamespace(portfolio_service_base_url='http://synthetic.invalid')
        assert await orchestrator.radar_deployment_readiness(identity_headers=ADMIN,
            correlation_id='synthetic-correlation') == canonical_ready()
    assert len(seen) == 1 and seen[0].method == 'GET'
    assert seen[0].url.path == '/api/v1/market-universe/india/radars/readiness'
    assert seen[0].headers['X-AIP-User-Id'] == ADMIN['X-AIP-User-Id']
    assert seen[0].headers['X-Correlation-Id'] == 'synthetic-correlation'


@pytest.mark.asyncio
@pytest.mark.parametrize('radar', ['EQUITY', 'ETF'])
@pytest.mark.parametrize('paused', [False, True])
async def test_http_readiness_auth_and_empty_universe_blocks_before_queue_admission(dependencies, monkeypatch, radar, paused):
    import app.main as main
    from app.opportunity_worker import OpportunityCycleWorker
    repository, source, settings = dependencies
    payload = canonical_ready()
    settings.research_opportunity_recovery_paused = paused
    code = 'ETF_CANONICAL_UNIVERSE_EMPTY' if radar == 'ETF' else 'EQUITY_CANONICAL_UNIVERSE_UNAVAILABLE'
    payload[radar.lower()] = {'status': 'BLOCKED', 'canonical_count': 0, 'codes': [
        {'code': code, 'message': 'Synthetic initialization required', 'retryable': False}]}
    source.radar_deployment_readiness.return_value = payload
    monkeypatch.setattr(main, 'repository', repository)
    monkeypatch.setattr(main, 'portfolio_orchestrator', source)
    monkeypatch.setattr(main, 'settings', settings)
    runner = AsyncMock(side_effect=AssertionError('No research execution before prerequisites'))
    worker = OpportunityCycleWorker(repository, runner, market='NSE' if radar == 'EQUITY' else 'ETF')
    worker_factory = Mock(return_value=worker)
    monkeypatch.setattr(main, '_etf_radar_worker' if radar == 'ETF' else '_opportunity_worker', worker_factory)
    path = '/api/v1/etf-radar/full-universe-cycles' if radar == 'ETF' else '/api/v1/research/opportunities/cycles'
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://synthetic.invalid') as client:
            response = await client.get('/api/v1/research/radars/readiness')
            assert response.status_code == 401
            source.radar_deployment_readiness.assert_not_awaited()
            response = await client.get('/api/v1/research/radars/readiness', headers=ADMIN)
            assert response.status_code == 200 and response.json()['radars'][radar]['status'] == 'BLOCKED'
            response = await client.post(path, headers=ADMIN, json={})
            assert response.status_code == 409
            assert response.json()['detail']['code'] == 'RADAR_NOT_READY'
            assert response.json()['detail']['radar'] == radar
        assert repository.persistence.active_cycle_run('ETF') is None
        assert repository.persistence.active_cycle_run('NSE') is None
        assert repository.persistence.opportunity_jobs() == []
        runner.assert_not_awaited()
        assert worker.queue.empty()
    finally:
        await worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('radar', ['EQUITY', 'ETF'])
@pytest.mark.parametrize('paused', [False, True])
async def test_ready_new_cycle_still_uses_existing_manual_worker(dependencies, monkeypatch, radar, paused):
    import app.main as main
    repository, source, settings = dependencies
    settings.research_opportunity_recovery_paused = paused
    monkeypatch.setattr(main, 'repository', repository)
    monkeypatch.setattr(main, 'portfolio_orchestrator', source)
    monkeypatch.setattr(main, 'settings', settings)
    worker = SimpleNamespace(submit_manual_equity_async=AsyncMock(return_value={'status': 'ACCEPTED'}),
        submit_manual_etf_async=AsyncMock(return_value={'status': 'ACCEPTED'}),
        submit_async=AsyncMock(return_value={'status': 'ACCEPTED'}))
    monkeypatch.setattr(main, '_opportunity_worker' if radar == 'EQUITY' else '_etf_radar_worker', lambda: worker)
    path = '/api/v1/research/opportunities/cycles' if radar == 'EQUITY' else '/api/v1/etf-radar/full-universe-cycles'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://synthetic.invalid') as client:
        response = await client.post(path, headers=ADMIN, json={})
    assert response.status_code == 202
    target = ((worker.submit_manual_equity_async if radar == 'EQUITY' else worker.submit_manual_etf_async)
              if paused else worker.submit_async)
    target.assert_awaited_once()
    assert callable(target.await_args.kwargs['pre_admission'])


@pytest.mark.asyncio
async def test_existing_active_cycle_retains_worker_conflict_without_rechecking_bootstrap(dependencies, monkeypatch):
    import app.main as main
    from app.opportunity_worker import ManualEtfAdmissionError
    from uuid import UUID
    repository, source, settings = dependencies
    repository.persistence.create_cycle_run(str(UUID(int=1)), {}, market='ETF')
    monkeypatch.setattr(main, 'repository', repository)
    monkeypatch.setattr(main, 'portfolio_orchestrator', source)
    monkeypatch.setattr(main, 'settings', settings)
    worker = SimpleNamespace(submit_manual_etf_async=AsyncMock(side_effect=ManualEtfAdmissionError('ETF_ACTIVE_CYCLE_REQUIRES_REVIEW')))
    monkeypatch.setattr(main, '_etf_radar_worker', lambda: worker)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://synthetic.invalid') as client:
        response = await client.post('/api/v1/etf-radar/full-universe-cycles', headers=ADMIN, json={})
    assert response.status_code == 409
    assert response.json() == {'detail': 'ETF_ACTIVE_CYCLE_REQUIRES_REVIEW'}
    source.radar_deployment_readiness.assert_not_awaited()


@pytest.mark.asyncio
async def test_old_cycle_finishing_before_admission_does_not_skip_fresh_prerequisites(dependencies, monkeypatch):
    import app.main as main
    from app.opportunity_worker import OpportunityCycleWorker
    from uuid import UUID
    repository, source, settings = dependencies
    old_id = str(UUID(int=8))
    repository.persistence.create_cycle_run(old_id, {}, market='ETF')
    assert repository.persistence.claim_cycle_run(old_id, 'synthetic-old-owner')
    payload = canonical_ready()
    payload['etf'] = {'status': 'BLOCKED', 'canonical_count': 0, 'codes': [
        {'code': 'ETF_CANONICAL_UNIVERSE_EMPTY', 'message': 'Synthetic empty reference', 'retryable': False}]}
    source.radar_deployment_readiness.return_value = payload
    monkeypatch.setattr(main, 'repository', repository)
    monkeypatch.setattr(main, 'portfolio_orchestrator', source)
    monkeypatch.setattr(main, 'settings', settings)
    runner = AsyncMock()
    worker = OpportunityCycleWorker(repository, runner, market='ETF')
    def after_old_cycle_finishes():
        repository.persistence.update_cycle_run(old_id, 'synthetic-old-owner', status='COMPLETED')
        return worker
    monkeypatch.setattr(main, '_etf_radar_worker', after_old_cycle_finishes)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://synthetic.invalid') as client:
            response = await client.post('/api/v1/etf-radar/full-universe-cycles', headers=ADMIN, json={})
        assert response.status_code == 409 and response.json()['detail']['code'] == 'RADAR_NOT_READY'
        assert repository.persistence.cycle_run(old_id)['status'] == 'COMPLETED'
        assert repository.persistence._connection.execute('SELECT count(*) FROM global_opportunity_cycle_run').fetchone()[0] == 1
        assert all(job['cycle_id'] == old_id for job in repository.persistence.opportunity_jobs())
        assert worker.queue.empty()
        runner.assert_not_awaited()
        source.radar_deployment_readiness.assert_awaited_once()
    finally:
        await worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('radar', ['EQUITY', 'ETF'])
@pytest.mark.parametrize('paused', [False, True])
async def test_parallel_accepted_operator_posts_keep_existing_coalescing_or_conflict(dependencies, monkeypatch, radar, paused):
    import app.main as main
    from app.opportunity_worker import OpportunityCycleWorker
    repository, source, settings = dependencies
    settings.research_opportunity_recovery_paused = paused
    entered, release, finish, start_work = asyncio.Event(), asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def canonical_get(**kwargs):
        entered.set()
        await release.wait()
        return canonical_ready()
    source.radar_deployment_readiness.side_effect = canonical_get
    async def runner(**kwargs):
        await finish.wait()
        return {'cycle_id': kwargs['cycle_id'], 'universe_count': 1}
    worker = OpportunityCycleWorker(repository, runner, market='NSE' if radar == 'EQUITY' else 'ETF')
    original_work = worker._work
    async def keep_accepted_until_submissions_finish():
        await start_work.wait()
        await original_work()
    monkeypatch.setattr(worker, '_work', keep_accepted_until_submissions_finish)
    monkeypatch.setattr(main, 'repository', repository)
    monkeypatch.setattr(main, 'portfolio_orchestrator', source)
    monkeypatch.setattr(main, 'settings', settings)
    monkeypatch.setattr(main, '_opportunity_worker' if radar == 'EQUITY' else '_etf_radar_worker', lambda: worker)
    path = '/api/v1/research/opportunities/cycles' if radar == 'EQUITY' else '/api/v1/etf-radar/full-universe-cycles'
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://synthetic.invalid') as client:
            first = asyncio.create_task(client.post(path, headers=ADMIN, json={}))
            await asyncio.wait_for(entered.wait(), 2)
            second = asyncio.create_task(client.post(path, headers=ADMIN, json={}))
            await asyncio.sleep(0)
            release.set()
            responses = await asyncio.wait_for(asyncio.gather(first, second), 3)
        if paused and radar == 'EQUITY':
            assert sorted(response.status_code for response in responses) == [202, 409]
            conflict = next(response for response in responses if response.status_code == 409)
            assert conflict.json() == {'detail': 'ETF_ACTIVE_CYCLE_REQUIRES_REVIEW'}
        else:
            assert [response.status_code for response in responses] == [202, 202]
            assert len({response.json()['cycle_id'] for response in responses}) == 1
        source.radar_deployment_readiness.assert_awaited_once()
        assert repository.persistence._connection.execute('SELECT count(*) FROM global_opportunity_cycle_run').fetchone()[0] == 1
        start_work.set()
        finish.set()
        await asyncio.wait_for(worker.queue.join(), 3)
    finally:
        release.set()
        start_work.set()
        finish.set()
        await worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('paused', [False, True])
async def test_user_specific_readiness_preserves_existing_admin_scopes(dependencies, paused):
    repository, source, settings = dependencies
    settings.research_opportunity_recovery_paused = paused
    result = await read_radar_deployment_readiness(repository, source, settings,
        identity_headers=ADMIN | {'X-AIP-User-Roles': 'USER'}, now=NOW)
    assert not result['radars']['ETF']['can_submit']
    assert 'RADAR_ADMIN_REQUIRED' in [code['code'] for code in result['radars']['ETF']['codes']]
    assert result['radars']['EQUITY']['can_submit'] is (not paused)
    if paused:
        assert 'RADAR_ADMIN_REQUIRED' in [code['code'] for code in result['radars']['EQUITY']['codes']]


@pytest.mark.asyncio
async def test_authenticated_nonadmin_readiness_is_blocked_and_post_auth_is_unchanged(dependencies, monkeypatch):
    import app.main as main
    repository, source, settings = dependencies
    monkeypatch.setattr(main, 'repository', repository)
    monkeypatch.setattr(main, 'portfolio_orchestrator', source)
    monkeypatch.setattr(main, 'settings', settings)
    headers = ADMIN | {'X-AIP-User-Roles': 'USER'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://synthetic.invalid') as client:
        response = await client.get('/api/v1/research/radars/readiness', headers=headers)
        assert response.status_code == 200
        assert all(not row['can_submit'] for row in response.json()['radars'].values())
        before = source.radar_deployment_readiness.await_count
        response = await client.post('/api/v1/etf-radar/full-universe-cycles', headers=headers, json={})
        assert response.status_code == 403
        assert source.radar_deployment_readiness.await_count == before


@pytest.mark.asyncio
async def test_ready_http_admission_runs_real_full_etf_discovery_and_all_phases_on_synthetic_sources(dependencies, monkeypatch):
    import app.main as main
    from app.etf_full_universe import _ensure_etf_history, run_full_etf_cycle
    from app.etf_phase_progress import etf_phase_progress
    from app.opportunity_worker import OpportunityCycleWorker
    from test_etf_full_universe import universe
    from test_etf_ingestion import NOW as FIXTURE_NOW
    repository, source, settings = dependencies
    rows, csv = universe(7)
    canonical = canonical_ready()
    canonical['etf']['canonical_count'] = len(rows)
    source.radar_deployment_readiness.return_value = canonical
    source.active_global_etfs = AsyncMock(return_value=rows)
    source.etf_catalog_onboarding_unsupported = True
    calls = []
    def response(request):
        calls.append(request.url.path)
        if request.url.path.endswith('.csv'):
            return httpx.Response(200, text=csv)
        if 'marketWatchApi' in request.url.path:
            return httpx.Response(200, json={'data': {
                'timestamp': FIXTURE_NOW.strftime('%d-%b-%Y %H:%M:%S'), 'navDate': FIXTURE_NOW.strftime('%d-%b-%Y'),
                'data': [dict(symbol=r['primarySymbol'], series='EQ', identifier=r['primarySymbol'] + 'EQN',
                              lastPrice=100, totalTradedVolume=500000, nav=100) for r in rows]}})
        row = next(r for r in rows if r['primarySymbol'] == request.url.params['symbol'])
        return httpx.Response(200, json=dict(symbol=row['primarySymbol'], isin=row['isin'], isETFSec='true',
            isDelisted='false', isSuspended='false', activeSeries=['EQ'], marketType='N'))
    async def history(repository, row, *, now, checkpoint):
        return await _ensure_etf_history(repository, row, now=now, checkpoint=checkpoint,
            provider=SimpleNamespace(closes=AsyncMock(return_value=[])))
    async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as exchange:
        async def runner(**kwargs):
            return await run_full_etf_cycle(repository, source, checkpoint=kwargs['checkpoint'],
                cycle_id=kwargs['cycle_id'], identity_headers=ADMIN, client=exchange, clock=lambda: FIXTURE_NOW,
                sleep=AsyncMock(), limits=kwargs['full_universe_limits'], history_acquirer=history)
        worker = OpportunityCycleWorker(repository, runner, market='ETF')
        monkeypatch.setattr(main, 'repository', repository)
        monkeypatch.setattr(main, 'portfolio_orchestrator', source)
        monkeypatch.setattr(main, 'settings', settings)
        monkeypatch.setattr(main, '_etf_radar_worker', lambda: worker)
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://synthetic.invalid') as client:
                result = await client.post('/api/v1/etf-radar/full-universe-cycles', headers=ADMIN,
                    json={'max_universe': 7, 'max_requests': 100, 'max_seconds': 30})
            assert result.status_code == 202
            cycle_id = result.json()['cycle_id']
            await asyncio.wait_for(worker.queue.join(), 10)
            saved = repository.persistence.etf_radar_cycle(cycle_id)
            assert repository.persistence.cycle_run(cycle_id)['status'] == 'COMPLETED'
            assert saved['coverage']['official'] == saved['coverage']['evaluated'] == 7
            phases = etf_phase_progress(repository.persistence.cycle_run(cycle_id))['phases']
            assert len(phases) == 8 and all(phase['observed'] for phase in phases)
            assert next(phase for phase in phases if phase['phase'] == 'PUBLICATION')['succeeded'] == 1
            source.radar_deployment_readiness.assert_awaited_once()
            source.active_global_etfs.assert_awaited_once()
            assert len(calls) == 9  # Synthetic CSV, watch records and seven metadata records only.
            assert repository.persistence.active_cycle_run('NSE') is None
        finally:
            await worker.close()
