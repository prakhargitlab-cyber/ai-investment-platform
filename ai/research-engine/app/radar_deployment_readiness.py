"""Read-only prerequisites for starting a Radar, separate from research evidence.

No provider acquisition, bootstrap trigger, job creation or recommendation
publication occurs here. A READY deployment can start research; it does not
certify a security's evidence, score or entry conditions.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.persistence import DisabledResearchPersistence
from app.portfolio_orchestration import PortfolioServiceUnavailableError


STATES = frozenset({'INITIALIZING', 'READY', 'BLOCKED', 'FAILED'})
CANONICAL_CODES = {
    'CANONICAL_BOOTSTRAP_IN_PROGRESS': 'Canonical reference bootstrap is still running.',
    'EQUITY_CANONICAL_UNIVERSE_UNAVAILABLE': 'Initialize the canonical NSE equity reference universe.',
    'EQUITY_CANONICAL_IDENTITY_INVALID': 'Repair canonical NSE equity identity metadata.',
    'EQUITY_ETF_CLASSIFICATION_REQUIRED': 'Initialize official ETF references before Equity Radar so ETFs are excluded from equities.',
    'ETF_INITIALIZATION_REQUIRED': 'Initialize the official NSE ETF reference universe.',
    'ETF_CANONICAL_UNIVERSE_EMPTY': 'The canonical ETF universe is empty; initialize the official NSE ETF references.',
    'ETF_INITIALIZATION_IN_PROGRESS': 'Official NSE ETF reference initialization is running.',
    'ETF_INITIALIZATION_INTERRUPTED': 'ETF reference initialization was interrupted; review and retry initialization.',
    'ETF_OFFICIAL_SOURCE_UNAVAILABLE': 'The official NSE ETF source was unavailable; retry initialization.',
    'ETF_SECURITY_MASTER_UNAVAILABLE': 'The NSE security master was unavailable; retry initialization.',
    'ETF_OFFICIAL_IDENTITY_INVALID': 'Official ETF identity data is malformed or ambiguous; review initialization diagnostics.',
    'ETF_OFFICIAL_IDENTITY_CONFLICT': 'Official ETF identities conflict; review canonical mappings.',
    'ETF_INITIALIZATION_FAILED': 'ETF reference initialization failed; review initialization diagnostics.',
    'ETF_CANONICAL_IDENTITY_INVALID': 'Repair canonical NSE ETF identity metadata.',
    'ETF_CANONICAL_SNAPSHOT_MISMATCH': 'Canonical ETFs do not match the initialized official reference snapshot.',
}
_TABLES = (
    'global_opportunity_cycle_run', 'global_opportunity_cycle_active',
    'global_opportunity_cycle_progress', 'global_opportunity_top_selection',
    'global_opportunity_snapshot', 'global_stock_rule_engine_results',
    'global_daily_market_bars', 'etf_fact_observations', 'etf_nav_observations',
    'etf_listing_observations', 'etf_acquisition_attempts', 'etf_radar_cycles',
)


def issue(code, message, *, retryable=False):
    return {'code': code, 'message': message, 'retryable': retryable}


def _canonical_states(payload):
    """Fail closed on incompatible dependency contracts, including bool counts."""
    if not isinstance(payload, dict):
        raise ValueError('CANONICAL_READINESS_INVALID_RESPONSE')
    result = {}
    for key in ('equity', 'etf'):
        item = payload.get(key)
        if (not isinstance(item, dict) or item.get('status') not in STATES
                or type(item.get('canonical_count')) is not int or item['canonical_count'] < 0
                or not isinstance(item.get('codes'), list) or len(item['codes']) > 64):
            raise ValueError('CANONICAL_READINESS_INVALID_RESPONSE')
        codes = []
        for value in item['codes']:
            if (not isinstance(value, dict) or not isinstance(value.get('code'), str)
                    or value['code'] not in CANONICAL_CODES
                    or not isinstance(value.get('message'), str)
                    or not 1 <= len(value['message']) <= 300
                    or type(value.get('retryable')) is not bool):
                raise ValueError('CANONICAL_READINESS_INVALID_RESPONSE')
            # Dependency errors never become arbitrary response excerpts.
            codes.append(issue(value['code'], CANONICAL_CODES[value['code']],
                               retryable=value['retryable']))
        if item['status'] == 'READY' and item['canonical_count'] == 0:
            raise ValueError('CANONICAL_READINESS_INVALID_RESPONSE')
        if item['status'] == 'READY' and codes:
            raise ValueError('CANONICAL_READINESS_INVALID_RESPONSE')
        if item['status'] != 'READY' and not codes:
            raise ValueError('CANONICAL_READINESS_INVALID_RESPONSE')
        result[key.upper()] = {'status': item['status'], 'canonical_count': item['canonical_count'],
                               'codes': codes}
    return result


def _storage_prerequisites(store):
    """Use the existing connection and enforced snapshot; never test with writes."""
    if isinstance(store, DisabledResearchPersistence):
        return [issue('RESEARCH_PERSISTENCE_DISABLED', 'Enable research persistence before starting Radar.')], {}
    try:
        with store.read_only_snapshot():
            for table in _TABLES:
                store._connection.execute(f'SELECT 1 FROM {table} LIMIT 0')
            schedules = store.load_market_schedules({'NSE', 'XNSE'})
            store.load_market_calendar_exceptions({'NSE', 'XNSE'})
            active = {radar: store.active_cycle_run(market) for radar, market in
                      (('EQUITY', 'NSE'), ('ETF', 'ETF'))}
    except Exception:
        return [issue('RESEARCH_STORAGE_UNAVAILABLE', 'Research schema or database is unavailable; check migration and service status.',
                      retryable=True)], {}
    # Match session_bounds('NSE') exactly; an unsupported alias must not make
    # the deployment ready when the actual runners would resolve no sessions.
    usable = [s for s in schedules if s.enabled and 'NSE' in
              {str(s.market_code).upper(), str(s.mic or '').upper()}]
    try:
        if (not usable or len({s.timezone for s in usable}) != 1
                or {s.trading_day for s in usable} != set(range(5))
                or any(s.regular_open_time >= s.regular_close_time for s in usable)):
            raise ValueError('Invalid calendar')
        ZoneInfo(usable[0].timezone)
    except (ValueError, ZoneInfoNotFoundError, AttributeError, TypeError):
        return [issue('NSE_SESSION_CALENDAR_UNAVAILABLE', 'Configure the NSE session calendar before starting Radar.')], active
    return [], active


def _execution_issues(settings, radar):
    if radar == 'ETF' and not getattr(settings, 'research_etf_full_universe_execution_enabled', False):
        return [issue('FULL_UNIVERSE_EXECUTION_NOT_AUTHORIZED', 'ETF full-universe execution is disabled by configuration.')]
    if not getattr(settings, 'research_opportunity_recovery_paused', False):
        return []
    scheduler_disabled = getattr(settings, 'research_opportunity_scheduler_enabled', True) is False
    if radar == 'ETF':
        allowed = scheduler_disabled and getattr(settings, 'research_etf_full_universe_execution_enabled', False)
    else:
        allowed = (getattr(settings, 'environment', None) == 'LOCAL' and scheduler_disabled
                   and getattr(settings, 'research_equity_manual_execution_enabled', False))
    return [] if allowed else [issue('RECOVERY_PAUSED', 'Recovery is paused; an authorized manual execution configuration is required.')]


async def read_radar_deployment_readiness(repository, orchestrator, settings, *, identity_headers,
                                          correlation_id=None, now=None):
    now = now or datetime.now(timezone.utc)
    try:
        canonical = _canonical_states(await orchestrator.radar_deployment_readiness(
            identity_headers=identity_headers, correlation_id=correlation_id))
    except PortfolioServiceUnavailableError:
        canonical = {radar: {'status': 'BLOCKED', 'canonical_count': None, 'codes': [issue(
            'CANONICAL_READINESS_UNAVAILABLE', 'Canonical reference service is unavailable; retry after service initialization.',
            retryable=True)]} for radar in ('EQUITY', 'ETF')}
    except (ValueError, TypeError):
        canonical = {radar: {'status': 'BLOCKED', 'canonical_count': None, 'codes': [issue(
            'CANONICAL_READINESS_INVALID_RESPONSE', 'Canonical readiness response is incompatible; check service versions.',
            retryable=True)]} for radar in ('EQUITY', 'ETF')}
    common = []
    if not getattr(settings, 'research_persistence_enabled', False):
        common.append(issue('RESEARCH_PERSISTENCE_DISABLED', 'Enable research persistence before starting Radar.'))
    if (not getattr(settings, 'research_live_enabled', False)
            or getattr(settings, 'research_demo_enabled', True)):
        common.append(issue('RESEARCH_LIVE_NON_DEMO_REQUIRED', 'Radar requires live research with demo mode disabled.'))
    storage_issues, active = await repository._run_blocking_persistence(
        lambda: _storage_prerequisites(repository.persistence))
    common.extend(storage_issues)
    radars = {}
    raw_roles = (identity_headers or {}).get('X-AIP-User-Roles')
    roles = {value.strip().upper() for value in raw_roles.split(',')} if isinstance(raw_roles, str) else set()
    for radar, reference in canonical.items():
        local = [*common, *_execution_issues(settings, radar)]
        if (radar == 'ETF' or getattr(settings, 'research_opportunity_recovery_paused', False)) and 'ADMIN' not in roles:
            local.append(issue('RADAR_ADMIN_REQUIRED', 'An administrator must authorize this Radar action.'))
        run = active.get(radar)
        if run is not None:
            local.append(issue('RADAR_ACTIVE_CYCLE', 'An active cycle already occupies this Radar; inspect or cancel that cycle.'))
        status = reference['status']
        if status != 'FAILED' and local:
            status = 'BLOCKED'
        radars[radar] = {**reference, 'status': status, 'can_submit': status == 'READY',
            'codes': list({item['code']: item for item in [*reference['codes'], *local]}.values()),
            'active_cycle_id': str(run['cycle_id']) if run is not None else None}
    overall = next((state for state in ('FAILED', 'BLOCKED', 'INITIALIZING')
                    if any(r['status'] == state for r in radars.values())), 'READY')
    return {'status': overall, 'checked_at': now.isoformat(), 'radars': radars}
