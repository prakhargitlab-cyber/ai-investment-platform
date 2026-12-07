"""Pure, deterministic ETF historical-coverage assessment (no I/O, no clock, no provider).

Three independent questions are answered separately:

* acquisition outcome  -- what the provider/acquisition step did (decided by the caller, never here);
* analytical sufficiency -- enough verified sessions to compute the longest return window
  (``TRADING_SESSIONS_PER_YEAR + 1``). This is NOT historical completeness;
* coverage -- whether every expected session in the target window is verified (leading, interior and trailing),
  and whether the session calendar used to define "expected" is itself verified.

COMPLETE / COMPLETE_SINCE_VERIFIED_LISTING require all three: no missing expected session anywhere in the window,
a verified calendar for every year the window spans, and a window that starts at the five-year target (or at the
verified listing date for ETFs younger than the target). A first bar "close enough" to the window start (a day
tolerance) never certifies completeness, and neither does a session count. Missing sessions are never fabricated.

``VERIFIED_CALENDAR_YEARS`` is deliberately empty and is a source-code constant: it is not read from application
configuration, the process environment, the database or a request, and calendar rows present in the database do not
verify themselves. A year is added only by a reviewed code change, after ALL of the following (see
docs/etf-history-calendar-verification.md): the NSE holiday circular(s) and any special-session circular (Muhurat,
budget day, weekend sessions) for that year are on record; the stored NSE calendar exceptions for the year match them
exactly, in both directions; and the empty-default test in tests/test_etf_history_coverage_helper.py is updated
deliberately in the same change.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Iterable

#: Years whose NSE session calendar (holidays, special sessions) has been verified against official sources.
VERIFIED_CALENDAR_YEARS: frozenset[int] = frozenset()

COMPLETE = 'COMPLETE'
COMPLETE_SINCE_LISTING = 'COMPLETE_SINCE_VERIFIED_LISTING'
PARTIAL_OLDER = 'PARTIAL_OLDER_HISTORY_UNAVAILABLE'
PARTIAL_GAPS = 'PARTIAL_SESSION_GAPS'
PARTIAL_CALENDAR = 'PARTIAL_CALENDAR_UNVERIFIED'
INSUFFICIENT = 'INSUFFICIENT_HISTORY'

#: Coverage values that certify completeness. Everything else is, and must be reported as, not complete.
CERTIFIED_COVERAGE = frozenset({COMPLETE, COMPLETE_SINCE_LISTING})
_SAMPLE = 10


@dataclass(frozen=True)
class HistoryCoverage:
    coverage: str
    stored_sessions: int
    expected_sessions: int
    analytical_sufficiency: str  # SUFFICIENT | INSUFFICIENT -- independent of coverage
    calendar_verified: bool
    leading_missing: int
    interior_missing: int
    trailing_missing: int
    missing_sample: tuple[str, ...]

    @property
    def certified(self) -> bool:
        return self.coverage in CERTIFIED_COVERAGE

    @property
    def missing_total(self) -> int:
        return self.leading_missing + self.interior_missing + self.trailing_missing

    def to_payload(self) -> dict:
        """Bounded, JSON-safe fields merged into the acquisition payload (counts and a short sample only)."""
        return {'coverage': self.coverage, 'analytical_sufficiency': self.analytical_sufficiency,
                'calendar_verified': self.calendar_verified, 'expected_sessions': self.expected_sessions,
                'verified_stored_sessions': self.stored_sessions,
                'missing_sessions': {'leading': self.leading_missing, 'interior': self.interior_missing,
                                     'trailing': self.trailing_missing, 'total': self.missing_total,
                                     'sample': list(self.missing_sample)}}


def calendar_verified_for(window_years: Iterable[int], verified_years: frozenset[int] | None = None) -> bool:
    years = set(window_years)
    verified = VERIFIED_CALENDAR_YEARS if verified_years is None else verified_years
    # Only genuine integer years count: a string such as "2025", a bool or any other truthy value never verifies.
    trusted = {y for y in verified if type(y) is int}
    return bool(years) and years <= trusted


def assess_history_coverage(*, expected: Iterable[date], present: Iterable[date], window_start: date, as_of: date,
                            target_start: date, listing_date: date | None, min_sessions: int,
                            verified_years: frozenset[int] | None = None) -> HistoryCoverage:
    """Classify stored history against the expected sessions of [window_start, as_of].

    ``expected`` are the exchange sessions the calendar says have completed in the window; ``present`` are the
    verified stored sessions (only those inside ``expected`` count). ``window_start`` is the later of the five-year
    target and the verified listing date. ``min_sessions`` is the analytical-sufficiency threshold.
    """
    expected_set = set(expected)
    stored = expected_set & set(present)
    missing = sorted(expected_set - stored)
    sufficiency = 'SUFFICIENT' if len(stored) >= min_sessions else 'INSUFFICIENT'
    years = {window_start.year, as_of.year} | {d.year for d in expected_set}
    verified = calendar_verified_for(years, verified_years)
    if not stored:
        return HistoryCoverage(INSUFFICIENT, 0, len(expected_set), sufficiency, verified, len(missing), 0, 0,
                               tuple(d.isoformat() for d in missing[:_SAMPLE]))
    first, last = min(stored), max(stored)
    leading = sum(1 for d in missing if d < first)
    trailing = sum(1 for d in missing if d > last)
    interior = len(missing) - leading - trailing
    # bounded, but shows both ends so a trailing gap is never hidden behind a long leading one
    shown = missing if len(missing) <= _SAMPLE else missing[:_SAMPLE // 2] + missing[-(_SAMPLE // 2):]
    sample = tuple(d.isoformat() for d in shown)
    if not missing and verified:
        younger_than_target = listing_date is not None and listing_date > target_start
        coverage = COMPLETE_SINCE_LISTING if younger_than_target else COMPLETE
    elif not missing:
        coverage = PARTIAL_CALENDAR
    elif interior == 0 and trailing == 0:
        coverage = PARTIAL_OLDER
    else:
        coverage = PARTIAL_GAPS
    if coverage not in CERTIFIED_COVERAGE and sufficiency == 'INSUFFICIENT':
        coverage = INSUFFICIENT  # legacy label: too shallow to analyse and not certified complete
    return HistoryCoverage(coverage, len(stored), len(expected_set), sufficiency, verified,
                           leading, interior, trailing, sample)
