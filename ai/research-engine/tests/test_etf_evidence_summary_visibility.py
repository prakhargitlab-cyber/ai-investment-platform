"""Evidence reason summary: persisted with the fenced selection, retained by terminal cycles, sanitized on read."""
import json
import pytest

from app.etf_phase_progress import evidence_outcome_summary, etf_phase_progress, record_etf_phase


class Checkpoint:
    def __init__(self):
        self.saved = None

    async def save_selection(self, selection):
        self.saved = json.loads(json.dumps(selection))


RAW = {'NOT_ACQUIRED': {'-': 3}, 'ACQUISITION_FAILED': {'AUM:HTTP_FAILURE': 2},
       'EVIDENCE_INCOMPLETE': {'TER:MISSING_EVIDENCE': 4, 'AUM:MISSING_EVIDENCE': 4}, 'VALID': {'-': 1}}


@pytest.mark.asyncio
async def test_summary_written_during_evidence_validation_is_persisted_and_survives_terminal_status():
    selection, cp = {'evidence_outcome_summary': json.loads(json.dumps(RAW))}, Checkpoint()
    await record_etf_phase(cp, selection, 'EVIDENCE_VALIDATION', total=14, events=[('A', 'FAILED')])
    for status in ('RUNNING', 'FAILED', 'CANCELLED'):
        summary = evidence_outcome_summary({**cp.saved})
        assert summary['classes']['EVIDENCE_INCOMPLETE']['count'] == 8
        assert summary['classes']['NOT_ACQUIRED']['count'] == 3
        assert summary['classes']['ACQUISITION_FAILED']['reasons'] == {'AUM:HTTP_FAILURE': 2}
        assert summary['classes']['VALID']['count'] == 1
        assert etf_phase_progress({'selection': cp.saved, 'status': status})['overall_percentage'] is None


def test_absent_or_empty_summary_is_none_not_zero_counts():
    assert evidence_outcome_summary({}) is None
    assert evidence_outcome_summary({'evidence_outcome_summary': {}}) is None
    assert evidence_outcome_summary({'evidence_outcome_summary': 'x'}) is None
    assert evidence_outcome_summary(None) is None


def test_summary_drops_free_text_unknown_classes_negative_and_boolean_counts():
    raw = {'EVIDENCE_INCOMPLETE': {'TER:MISSING': 2, 'secret token=abc123': 9, 'https://x.example/p?k=v': 5,
                                   'AUM:BAD': -1, 'AUM:BOOL': True, 'AUM:STR': '4'},
           'SOMETHING_ELSE': {'A': 1}, 'VALID': 'oops'}
    summary = evidence_outcome_summary({'evidence_outcome_summary': raw})
    assert summary['classes'] == {'EVIDENCE_INCOMPLETE': {'count': 2, 'reasons': {'TER:MISSING': 2}}}
    assert 'secret' not in json.dumps(summary) and 'http' not in json.dumps(summary)


def test_summary_bounds_reasons_per_class_and_orders_by_count():
    raw = {'EVIDENCE_INCOMPLETE': {f'R{i:03d}': i for i in range(200)}}
    reasons = evidence_outcome_summary({'evidence_outcome_summary': raw})['classes']['EVIDENCE_INCOMPLETE']['reasons']
    assert len(reasons) == 50 and next(iter(reasons)) == 'R199'


@pytest.mark.asyncio
async def test_phase_outcomes_reconcile_with_partial_and_in_progress_not_counted_as_recorded():
    selection, cp = {}, Checkpoint()
    await record_etf_phase(cp, selection, 'HISTORY_ONBOARDING', total=10)
    for key, states in {'A': ['IN_PROGRESS', 'SUCCEEDED'], 'B': ['IN_PROGRESS', 'PARTIAL'], 'C': ['PARTIAL'],
                        'D': ['IN_PROGRESS', 'FAILED'], 'E': ['SKIPPED'], 'F': ['REUSED'], 'G': ['IN_PROGRESS']}.items():
        await record_etf_phase(cp, selection, 'HISTORY_ONBOARDING', events=[(key, s) for s in states])
    row = next(p for p in etf_phase_progress({'selection': selection, 'status': 'RUNNING'})['phases']
               if p['phase'] == 'HISTORY_ONBOARDING')
    recorded = row['succeeded'] + row['partial'] + row['failed'] + row['skipped'] + row['reused']
    assert (row['succeeded'], row['partial'], row['failed'], row['skipped'], row['reused'], row['in_progress']) == (1, 2, 1, 1, 1, 1)
    assert recorded == 6 and row['remaining'] == row['total'] - recorded == 4
    assert row['pending'] + row['in_progress'] == row['remaining']
