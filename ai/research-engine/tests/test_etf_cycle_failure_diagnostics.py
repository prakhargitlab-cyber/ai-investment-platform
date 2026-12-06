"""Terminal ETF cycle failures persist a truthful, bounded cause (never provider text)."""
import asyncio
from threading import RLock
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.cycle_checkpoint import mark_safe_failure, safe_failure_code
from app.etf_full_universe import (ETF_TIME_BUDGET_EXHAUSTED, SAFE_ETF_FAILURE_CODES,
                                   classify_etf_cycle_failure, run_full_etf_cycle)
from app.opportunity_worker import OpportunityCycleWorker
from app.persistence import SqliteResearchPersistence
from test_etf_full_universe import checkpoint, universe
from test_etf_ingestion import repo, NOW  # noqa: F401  (fixture)
from test_etf_preflight import compatible_dispatch  # noqa: F401  (fixture)


@pytest.mark.parametrize('code', sorted(SAFE_ETF_FAILURE_CODES))
@pytest.mark.parametrize('kind', [RuntimeError, ValueError])
def test_only_exact_internal_constants_become_the_terminal_code(code, kind):
    assert classify_etf_cycle_failure(kind(code), elapsed=1, max_seconds=100) == code


@pytest.mark.parametrize('error', [
    RuntimeError('provider said ETF_REQUEST_BUDGET_EXHAUSTED'),  # embedded text is never trusted
    RuntimeError('ETF_REQUEST_BUDGET_EXHAUSTED', 'extra'),
    RuntimeError('secret-token-xyz'),
    KeyError('ETF_REQUEST_BUDGET_EXHAUSTED'),
    httpx.ReadTimeout('upstream timeout'),
    type('Sub', (RuntimeError,), {})('ETF_REQUEST_BUDGET_EXHAUSTED'),
])
def test_unrecognised_failures_stay_generic(error):
    assert classify_etf_cycle_failure(error, elapsed=1, max_seconds=100) is None


def test_timeout_is_a_time_budget_failure_only_when_the_deadline_elapsed():
    assert classify_etf_cycle_failure(asyncio.TimeoutError(), elapsed=100.2, max_seconds=100) == ETF_TIME_BUDGET_EXHAUSTED
    assert classify_etf_cycle_failure(asyncio.TimeoutError(), elapsed=3, max_seconds=100) is None


@pytest.mark.asyncio
async def test_request_budget_exhaustion_is_reported_and_persisted_without_weakening_the_budget(repo):
    rows, csv = universe(3)
    cp = await checkpoint(repo)
    published = {'cycle_id': '00000000-0000-0000-0000-000000000901', 'candidates': [], 'synthetic_fixture': True}
    repo.persistence.save_etf_radar_cycle(published['cycle_id'], 'fixture', 'fixture-correlation', NOW, published)
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, text=csv)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(RuntimeError) as raised:
            await run_full_etf_cycle(repo, SimpleNamespace(active_global_etfs=AsyncMock(return_value=rows)),
                checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client, clock=lambda: NOW,
                sleep=AsyncMock(), limits={'max_universe': 10, 'max_requests': 2, 'max_seconds': 60})
    assert str(raised.value) == 'ETF_REQUEST_BUDGET_EXHAUSTED'  # original exception contract unchanged
    assert safe_failure_code(raised.value) == 'ETF_REQUEST_BUDGET_EXHAUSTED'
    assert len(calls) <= 2  # the global request ceiling was honoured, not raised
    assert (await cp.selection())['failure_reason'] == 'ETF_REQUEST_BUDGET_EXHAUSTED'
    # A failed cycle never replaces or refreshes the last successful publication.
    assert repo.persistence.latest_etf_radar_cycle() == published


@pytest.mark.asyncio
async def test_time_budget_exhaustion_is_reported_as_such(repo):
    rows, csv = universe(2)
    cp = await checkpoint(repo)

    async def slow(**_):
        await asyncio.sleep(5)

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=csv))) as client:
        with pytest.raises(asyncio.TimeoutError) as raised:
            await run_full_etf_cycle(repo, SimpleNamespace(active_global_etfs=slow),
                checkpoint=cp, cycle_id=cp.cycle_id, identity_headers={}, client=client, clock=lambda: NOW,
                sleep=AsyncMock(), limits={'max_universe': 10, 'max_requests': 50, 'max_seconds': 0.05})
    assert safe_failure_code(raised.value) == ETF_TIME_BUDGET_EXHAUSTED
    assert (await cp.selection())['failure_reason'] == ETF_TIME_BUDGET_EXHAUSTED
    assert repo.persistence.latest_etf_radar_cycle() is None


@pytest.mark.asyncio
@pytest.mark.parametrize('error,expected', [
    (mark_safe_failure(RuntimeError('ETF_REQUEST_BUDGET_EXHAUSTED'), 'ETF_REQUEST_BUDGET_EXHAUSTED'), 'ETF_REQUEST_BUDGET_EXHAUSTED'),
    (mark_safe_failure(asyncio.TimeoutError(), ETF_TIME_BUDGET_EXHAUSTED), ETF_TIME_BUDGET_EXHAUSTED),
    (RuntimeError('Bearer secret-provider-text'), 'OPPORTUNITY_CYCLE_FAILED'),
])
async def test_worker_persists_specific_or_generic_terminal_code_without_exception_text(error, expected):
    store = SqliteResearchPersistence()
    worker = OpportunityCycleWorker(SimpleNamespace(persistence=store, _persistence_worker_lock=RLock()),
                                    AsyncMock(side_effect=error))
    try:
        job = worker.submit({'top_n': 4})
        await asyncio.wait_for(worker.queue.join(), 2)
        run = store.cycle_run(job['cycle_id'])
        record = next(j for j in store.opportunity_jobs() if j['cycle_id'] == job['cycle_id'])
        for final in (run, record):
            assert final['status'] == 'FAILED' and final['error_code'] == expected
            assert 'secret' not in repr(final)
    finally:
        await worker.close()
