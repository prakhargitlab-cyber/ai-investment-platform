"""P2 entry safety: only completed-session volume can back a verified entry; every other mandatory gate still applies."""
from copy import deepcopy
from datetime import timedelta

import pytest

from app.etf_screening import enrich_candidate, liquidity_session_verified, screening_evidence
from test_etf_product_evidence_quality import ID, NOW, candidate_for, evidence_fixture


def _present(mutate=None, *, calendar='cycle', rebuild=True):
    """Build a fully verified candidate, apply ``mutate(store, selected, full, candidate)``, then run the real path."""
    store, selected, full = evidence_fixture()
    if mutate and rebuild:
        mutate(selected)
    candidate = candidate_for(store, full)
    if mutate and not rebuild:
        mutate(selected, candidate)
    candidate.update(screening_evidence(store, ID, selected, candidate, now=NOW,
                                        trading_calendar=full.trading_calendar if calendar == 'cycle' else calendar))
    enrich_candidate(candidate, now=NOW)
    return candidate


def _not_an_entry(candidate):
    assert candidate['entry_inputs']['verified'] is False and candidate['entry_inputs']['current'] is False
    assert candidate['entry_assessment']['classification'] == 'INSUFFICIENT_EVIDENCE'
    assert candidate['actionable_recommendation'] == {**candidate['actionable_recommendation'],
                                                      'status': 'INSUFFICIENT_EVIDENCE', 'is_actionable': False}


def _session(selected, **changes):
    """Rewrite the shared market-watch envelope on price, volume and spread so only session state differs."""
    for metric in ('MARKET_PRICE', 'TRADING_VOLUME', 'BID_ASK_SPREAD'):
        metadata = deepcopy(selected[metric].provenance.source_metadata)
        if 'drop' in changes:
            metadata.pop(changes['drop'], None)
        if 'status' in changes:
            metadata['session']['marketStatus'] = {'marketStatus': changes['status']}
        if 'stamp' in changes:
            metadata['session']['timestamp'] = changes['stamp']
        selected[metric].provenance.source_metadata = metadata


def test_control_completed_session_is_a_verified_entry():
    candidate = _present()
    assert candidate['liquidity_evidence']['volume_session']['state'] == 'COMPLETE'
    assert candidate['entry_assessment']['classification'] == 'FAVORABLE_ENTRY_ZONE'
    assert candidate['actionable_recommendation']['is_actionable'] is True


@pytest.mark.parametrize('change,state', [
    ({'status': 'Open'}, 'PROVISIONAL'),
    ({'stamp': '27-Sep-2026 11:00:00'}, 'PROVISIONAL'),
    ({'drop': 'session'}, 'PROVISIONAL'),             # legacy fact without session metadata
    ({'drop': 'timestamp_basis'}, 'PROVISIONAL'),
    ({'stamp': '26-Sep-2026 16:00:00'}, 'CONFLICT'),
])
def test_unproven_volume_session_is_never_an_entry(change, state):
    candidate = _present(lambda selected: _session(selected, **change))
    assert candidate['liquidity_evidence']['volume_session']['state'] == state
    assert candidate['entry_inputs']['reason'] == 'COMPLETED_SESSION_VOLUME_REQUIRED'
    _not_an_entry(candidate)
    # analysis readiness is a different question and is unaffected by entry readiness
    assert candidate['research_readiness']['summary']['ready_for_analysis'] is True


def test_stale_volume_is_never_an_entry():
    _not_an_entry(_present(lambda selected: setattr(selected['TRADING_VOLUME'], 'as_of_date', NOW.date() - timedelta(days=3))))


def test_missing_volume_is_never_an_entry():
    _not_an_entry(_present(lambda selected, _: selected.pop('TRADING_VOLUME'), rebuild=False))


@pytest.mark.parametrize('calendar', [None, (), ([], [])])
def test_without_an_official_calendar_nothing_is_verified(calendar):
    """Even a recorded COMPLETE state is re-proven against the calendar before it backs an entry."""
    _not_an_entry(_present(calendar=calendar))


@pytest.mark.parametrize('mutation', [
    lambda c: c.pop('liquidity_evidence'),
    lambda c: c.update(liquidity_evidence=None),
    lambda c: c.update(liquidity_evidence='COMPLETE'),
    lambda c: c['liquidity_evidence'].update(policy='ETF_LIQUIDITY_P1'),
    lambda c: c['liquidity_evidence'].update(hold_reason='LIQUIDITY_EVIDENCE_UNVERIFIED'),
    lambda c: c['liquidity_evidence'].update(volume_session=None),
    lambda c: c['liquidity_evidence']['volume_session'].update(state='COMPLETE_ISH'),
    lambda c: c['liquidity_evidence']['volume_session'].update(session_date='2026-09-25'),
    lambda c: c['liquidity_evidence']['volume_session'].update(source_timestamp='27-Sep-2026 16:30:00'),
])
def test_absent_malformed_or_mismatched_recorded_evidence_is_not_proof(mutation):
    _not_an_entry(_present(lambda _, candidate: mutation(candidate), rebuild=False))


def test_enrichment_does_not_trust_entry_inputs_that_claim_verified_on_their_own():
    candidate = _present()
    for evidence in (None, {'policy': 'ETF_LIQUIDITY_P2_V1', 'hold_reason': None,
                            'volume_session': {'state': 'PROVISIONAL'}}):
        row = {**deepcopy(candidate), 'liquidity_evidence': evidence}
        assert row['entry_inputs']['verified'] is True
        enrich_candidate(row, now=NOW)
        assert row['entry_assessment']['classification'] == 'INSUFFICIENT_EVIDENCE'
        assert row['actionable_recommendation']['is_actionable'] is False


@pytest.mark.parametrize('metric', ['BID_ASK_SPREAD', 'NAV', 'MARKET_PRICE'])
def test_completed_volume_does_not_waive_the_other_mandatory_evidence(metric):
    candidate = _present(lambda selected, _: selected.pop(metric), rebuild=False)
    assert liquidity_session_verified(candidate) is True
    _not_an_entry(candidate)


def test_nav_and_price_must_still_share_a_session():
    _not_an_entry(_present(lambda selected, _: setattr(selected['NAV'], 'nav_date', NOW.date() - timedelta(days=1)), rebuild=False))


def test_analysis_fund_evidence_and_entry_readiness_stay_distinct():
    """Dropping one kind of evidence must move only the readiness it belongs to."""
    no_fund = _present(lambda selected, _: selected.pop('AUM'), rebuild=False)
    assert no_fund['entry_inputs']['verified'] is True
    assert no_fund['entry_assessment']['classification'] == 'FAVORABLE_ENTRY_ZONE'
    assert no_fund['evidence_completeness']['status'] == 'PARTIAL'
    assert no_fund['actionable_recommendation']['is_actionable'] is False

    open_market = _present(lambda selected: _session(selected, status='Open'))
    assert open_market['research_readiness']['status'] == 'READY'
    assert open_market['evidence_completeness']['status'] == 'COMPLETE'
    assert open_market['entry_inputs']['verified'] is False


@pytest.mark.parametrize('recommendation', ['WATCH', 'AVOID', 'INSUFFICIENT_DATA', None])
def test_a_favorable_zone_is_not_actionable_without_a_favorable_classification(recommendation):
    candidate = {**_present(), 'recommendation': recommendation}
    enrich_candidate(candidate, now=NOW)
    assert candidate['actionable_recommendation']['is_actionable'] is False


def test_a_triggered_blocking_gate_is_never_actionable():
    candidate = {**_present(), 'risk_gates': [{'gate_id': 'EXTREME_ILLIQUIDITY', 'severity': 'BLOCKING',
                                               'triggered': True, 'reason': 'x'}]}
    enrich_candidate(candidate, now=NOW)
    assert candidate['actionable_recommendation']['is_actionable'] is False
