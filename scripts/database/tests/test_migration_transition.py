"""Pure (no database) tests of the Flyway-history contract used by the deployment observer."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('observation', Path(__file__).parents[1] / 'deployment_observation.py')
obs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(obs)

V22 = 'V22__radar_initialization_state.sql'


def manifest(last):
    return {f'V{i}__m{i}.sql': 1000 + i for i in range(1, last + 1)} | ({V22: 1024461911} if last >= 22 else {})


def manifest_22():
    m = {f'V{i}__m{i}.sql': 1000 + i for i in range(1, 22)}
    m[V22] = 1024461911
    return m


def rows(m, schema=True, failed=()):
    out = [{'script': '"portfolio"', 'checksum': None, 'success': True, 'type': 'SCHEMA'}] if schema else []
    for rank, (script, checksum) in enumerate(m.items(), 1):
        out.append({'script': script, 'checksum': checksum, 'success': script not in failed, 'type': 'SQL'})
    return out


def mismatch():
    return pytest.raises(obs.Unknown, match='MIGRATION_MISMATCH')


V1_21 = manifest(21)
V1_22 = manifest_22()


def test_incident_v1_v21_expectation_rejects_v1_v22_history():
    with mismatch():
        obs.check_migrations(rows(V1_22), V1_21)
    with mismatch():
        obs.check_migrations(rows(V1_22), V1_21, [])


def test_exact_history_accepted_under_matching_manifest():
    assert obs.check_migrations(rows(V1_22), V1_22) == []
    assert obs.check_migrations(rows(V1_22), V1_22, []) == []
    assert obs.check_migrations(rows(V1_21), V1_21) == []


def test_unaccounted_pending_migration_is_rejected():
    with mismatch():
        obs.check_migrations(rows(V1_21), V1_22)
    with mismatch():
        obs.check_migrations(rows(V1_21), V1_22, [])


def test_baseline_records_the_single_declared_transition():
    assert obs.check_migrations(rows(V1_21), V1_22, obs.DISCOVER_PENDING) == [V22]


def test_declared_pending_must_match_exactly():
    assert obs.check_migrations(rows(V1_21), V1_22, [V22]) == [V22]
    with mismatch():
        obs.check_migrations(rows(V1_21), V1_22, ['V21__m21.sql'])
    with mismatch():
        obs.check_migrations(rows(V1_21), V1_22, [V22, 'V23__x.sql'])
    with mismatch():
        obs.check_migrations(rows(V1_21), V1_22, [V22, V22])


def test_migration_applied_early_during_quiet_period_is_rejected():
    # quiet samples declare V22 pending; Flyway applying it before the rollout is a state change
    with mismatch():
        obs.check_migrations(rows(V1_22), V1_22, [V22])


def test_post_rollout_requires_everything_applied():
    with mismatch():
        obs.check_migrations(rows(V1_21), V1_22, [])
    assert obs.check_migrations(rows(V1_22), V1_22, []) == []


def test_missing_applied_migration_is_rejected_even_when_pending_declared():
    partial = {k: v for k, v in V1_21.items() if k != 'V5__m5.sql'}
    with mismatch():
        obs.check_migrations(rows(partial), V1_22, obs.DISCOVER_PENDING)
    with mismatch():
        obs.check_migrations(rows(partial), V1_22, ['V5__m5.sql', V22])


def test_extra_unknown_migration_is_rejected():
    extra = dict(V1_21) | {'V23__unknown.sql': 1}
    with mismatch():
        obs.check_migrations(rows(extra), V1_22, obs.DISCOVER_PENDING)
    with mismatch():
        obs.check_migrations(rows(extra), V1_22, [])


def test_checksum_mismatch_is_rejected():
    altered = dict(V1_22) | {V22: 7}
    with mismatch():
        obs.check_migrations(rows(altered), V1_22)
    with mismatch():
        obs.check_migrations(rows(altered), V1_22, [])
    with mismatch():
        obs.check_migrations(rows(dict(V1_21) | {'V3__m3.sql': 1}), V1_22, obs.DISCOVER_PENDING)


def test_failed_migration_is_rejected():
    with mismatch():
        obs.check_migrations(rows(V1_22, failed=(V22,)), V1_22)
    with mismatch():
        obs.check_migrations(rows(V1_21, failed=('V9__m9.sql',)), V1_22, obs.DISCOVER_PENDING)


def test_out_of_order_pending_migration_is_rejected():
    # a pending script older than an applied one would be an out-of-order Flyway run
    target = dict(V1_21) | {'V10_5__late.sql': 1}
    with mismatch():
        obs.check_migrations(rows(V1_21), target, obs.DISCOVER_PENDING)
    low = {k: v for k, v in V1_22.items() if k != 'V3__m3.sql'}
    with mismatch():
        obs.check_migrations(rows(low), V1_22, obs.DISCOVER_PENDING)


def test_empty_history_is_not_a_baseline_and_corrupt_rows_are_rejected():
    with mismatch():
        obs.check_migrations(rows({}), V1_22, obs.DISCOVER_PENDING)
    corrupt = rows(V1_22) + [{'script': 'x', 'checksum': None, 'success': True, 'type': 'SQL'}]
    with mismatch():
        obs.check_migrations(corrupt, V1_22)
    duplicate = rows(V1_22) + [{'script': V22, 'checksum': 1024461911, 'success': True, 'type': 'SQL'}]
    with mismatch():
        obs.check_migrations(duplicate, V1_22)


def test_invalid_pending_declarations_are_rejected():
    for bad in ('V22', ('x',), [1], {'a': 1}, 'discover'):
        with mismatch():
            obs.check_migrations(rows(V1_21), V1_22, bad)


def test_schema_row_does_not_participate():
    assert obs.check_migrations(rows(V1_22, schema=True), V1_22) == obs.check_migrations(rows(V1_22, schema=False), V1_22)
