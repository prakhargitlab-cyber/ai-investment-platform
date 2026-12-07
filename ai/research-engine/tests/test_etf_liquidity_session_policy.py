"""P2 intraday-liquidity policy: completed-session verification, gate/score exclusion, sensitivity comparison."""
import json
from datetime import date, datetime, time, timezone

import pytest

from app.etf_liquidity_session import VolumeSessionState as St, assess_volume_session
from app.etf_rule_engine import (
    EtfFactorStatus, EtfRecommendation as R, EtfRiskGateCategory, EtfRiskGateSeverity, LIQUIDITY_EVIDENCE_UNVERIFIED,
    LIQUIDITY_VOLUME_SESSION_CONFLICT, LIQUIDITY_VOLUME_SESSION_INCOMPLETE, apply_liquidity_policy, assess_etf,
    derive_etf_recommendation, evaluate_etf_risk_gates, score_etf,
)
from app.market_sessions import MarketCalendarException as X
from etf_liquidity_helpers import (CALENDAR, FRIDAY, NOW_AFTER_CLOSE, calendar_with, engine_input, provisional_volume,
                                   session_volume)

SPECIAL = X("NSE", FRIDAY, "SPECIAL_SESSION", time(18, 15), time(19, 15))
EARLY = X("NSE", FRIDAY, "EARLY_CLOSE", None, time(13, 0))
RETRIEVED_LATE = datetime(2026, 9, 25, 14, 0, tzinfo=timezone.utc)


# ---- 1. session-completion predicate (table driven) -------------------------------------------------------------
PREDICATE = [
    ("market open intraday", dict(stamp="25-Sep-2026 11:00:00", status="Open"), CALENDAR, St.PROVISIONAL, "MARKET_NOT_CLOSED"),
    ("closed with final 16:00 stamp", dict(), CALENDAR, St.COMPLETE, "COMPLETED_SESSION_VERIFIED"),
    ("closed exactly at 15:30 close", dict(stamp="25-Sep-2026 15:30:00"), CALENDAR, St.COMPLETE, "COMPLETED_SESSION_VERIFIED"),
    ("closed but stamp before close", dict(stamp="25-Sep-2026 15:29:59"), CALENDAR, St.PROVISIONAL, "SOURCE_TIMESTAMP_BEFORE_SESSION_CLOSE"),
    ("Open flag after close time", dict(status="Open"), CALENDAR, St.PROVISIONAL, "MARKET_NOT_CLOSED"),
    ("status case/whitespace tolerated", dict(status=" closed "), CALENDAR, St.COMPLETE, "COMPLETED_SESSION_VERIFIED"),
    ("stamp date differs from fact date", dict(stamp="24-Sep-2026 16:00:00"), CALENDAR, St.CONFLICT, "SESSION_DATE_CONFLICT"),
    ("retrieved before the close contradicts Closed", dict(retrieved=datetime(2026, 9, 25, 8, 0, tzinfo=timezone.utc)),
     CALENDAR, St.CONFLICT, "RETRIEVED_BEFORE_SESSION_CLOSE"),
    ("legacy fact without metadata", dict(metadata=None), CALENDAR, St.PROVISIONAL, "SESSION_METADATA_MISSING"),
    ("metadata without session envelope", dict(metadata={"timestamp_basis": "NSE_MARKET_SESSION_IST"}), CALENDAR, St.PROVISIONAL, "SESSION_METADATA_MISSING"),
    ("wrong timestamp basis", dict(basis="RETRIEVED_AT"), CALENDAR, St.PROVISIONAL, "SESSION_METADATA_MISSING"),
    ("missing marketStatus", dict(metadata={"session": {"timestamp": "25-Sep-2026 16:00:00"}, "timestamp_basis": "NSE_MARKET_SESSION_IST"}),
     CALENDAR, St.PROVISIONAL, "SESSION_METADATA_INCOMPLETE"),
    ("marketStatus not an object", dict(metadata={"session": {"timestamp": "25-Sep-2026 16:00:00", "marketStatus": "Closed"},
                                               "timestamp_basis": "NSE_MARKET_SESSION_IST"}), CALENDAR, St.PROVISIONAL, "SESSION_METADATA_INCOMPLETE"),
    ("unparseable timestamp", dict(stamp="2026-09-25T16:00"), CALENDAR, St.PROVISIONAL, "SESSION_TIMESTAMP_UNPARSEABLE"),
    ("no calendar supplied", dict(), None, St.PROVISIONAL, "TRADING_CALENDAR_UNAVAILABLE"),
    ("empty calendar tuple", dict(), (), St.PROVISIONAL, "TRADING_CALENDAR_UNAVAILABLE"),
    ("weekend fact date", dict(stamp="26-Sep-2026 16:00:00", as_of=date(2026, 9, 26)), CALENDAR, St.CONFLICT, "NO_OFFICIAL_SESSION_ON_DATE"),
    ("declared closure", dict(), calendar_with(X("NSE", FRIDAY, "CLOSED")), St.CONFLICT, "NO_OFFICIAL_SESSION_ON_DATE"),
    ("special session complete after its own close", dict(stamp="25-Sep-2026 19:30:00", retrieved=RETRIEVED_LATE.replace(hour=14, minute=30)),
     calendar_with(SPECIAL), St.COMPLETE, "COMPLETED_SESSION_VERIFIED"),
    ("special session: regular-close 16:00 stamp is too early", dict(), calendar_with(SPECIAL), St.PROVISIONAL, "SOURCE_TIMESTAMP_BEFORE_SESSION_CLOSE"),
    ("special session without times fails closed", dict(), calendar_with(X("NSE", FRIDAY, "SPECIAL_SESSION")), St.CONFLICT, "NO_OFFICIAL_SESSION_ON_DATE"),
    ("early close: 13:30 stamp after 13:00 close", dict(stamp="25-Sep-2026 13:30:00", retrieved=datetime(2026, 9, 25, 8, 30, tzinfo=timezone.utc)),
     calendar_with(EARLY), St.COMPLETE, "COMPLETED_SESSION_VERIFIED"),
    ("early close: 12:59 stamp before the early close", dict(stamp="25-Sep-2026 12:59:00", retrieved=datetime(2026, 9, 25, 8, 30, tzinfo=timezone.utc)),
     calendar_with(EARLY), St.PROVISIONAL, "SOURCE_TIMESTAMP_BEFORE_SESSION_CLOSE"),
    ("malformed calendar never proves completion", dict(), ("not", "a calendar"), St.CONFLICT, "NO_OFFICIAL_SESSION_ON_DATE"),
]


@pytest.mark.parametrize("name,fact_kw,calendar,state,reason", PREDICATE, ids=[p[0] for p in PREDICATE])
def test_session_completion_predicate(name, fact_kw, calendar, state, reason):
    assessment = assess_volume_session(session_volume(1000000, **fact_kw), calendar)
    assert (assessment.state, assessment.reason) == (state, reason)
    assert assessment.verified is (state is St.COMPLETE)


def test_assessment_is_json_safe_and_exposes_the_evidence_used():
    d = assess_volume_session(session_volume(5), CALENDAR).to_dict()
    assert json.loads(json.dumps(d)) == d
    assert d["state"] == "COMPLETE" and d["market_status"] == "Closed" and d["session_date"] == "2026-09-25"


# ---- 2. 1,000-unit gate: verified volume only --------------------------------------------------------------------
def _gate(data, gate_id):
    return next(g for g in evaluate_etf_risk_gates(data, score_etf(data)) if g.gate_id == gate_id)


GATE = [
    ("complete 500 keeps the gate", session_volume(500), True, False),
    ("complete 999 keeps the gate", session_volume(999), True, False),
    ("complete 1000 is not below the threshold", session_volume(1000), False, False),
    ("complete zero volume (real zero-trade session)", session_volume(0), True, False),
    ("provisional 500 never triggers the gate", provisional_volume(500), False, True),
    ("provisional zero never triggers the gate", provisional_volume(0), False, True),
    ("provisional 900000 neither triggers nor clears", provisional_volume(900000), False, True),
    ("conflicting 500 never triggers the gate", session_volume(500, stamp="24-Sep-2026 16:00:00"), False, True),
    ("legacy metadata-less 500 never triggers the gate", session_volume(500, metadata=None), False, True),
]


@pytest.mark.parametrize("name,volume,illiquid,provisional", GATE, ids=[g[0] for g in GATE])
def test_extreme_illiquidity_gate_uses_only_verified_completed_session_volume(name, volume, illiquid, provisional):
    data = engine_input(volume)
    gate, warn = _gate(data, "EXTREME_ILLIQUIDITY"), _gate(data, "LIQUIDITY_EVIDENCE_PROVISIONAL")
    assert gate.triggered is illiquid and gate.severity == EtfRiskGateSeverity.BLOCKING
    assert warn.triggered is provisional
    assert warn.severity == EtfRiskGateSeverity.WARNING and warn.category == EtfRiskGateCategory.INSUFFICIENT_DATA
    if illiquid:
        assert assess_etf(data).recommendation == R.AVOID


def test_threshold_constant_is_unchanged():
    gate = _gate(engine_input(session_volume(999)), "EXTREME_ILLIQUIDITY")
    assert gate.triggered and "1,000" in gate.reason


def test_stale_completed_volume_is_ignored_by_existing_freshness_rules():
    stale = session_volume(500, stamp="22-Sep-2026 16:00:00", as_of=date(2026, 9, 22),
                           retrieved=datetime(2026, 9, 22, 10, 40, tzinfo=timezone.utc))
    data = engine_input(stale)
    assert not _gate(data, "EXTREME_ILLIQUIDITY").triggered and not _gate(data, "LIQUIDITY_EVIDENCE_PROVISIONAL").triggered
    liquidity = next(f for f in score_etf(data).factor_results if f.factor == "LIQUIDITY")
    assert liquidity.status == EtfFactorStatus.UNAVAILABLE and liquidity.reason == "NO_FRESH_LIQUIDITY_EVIDENCE"


# ---- 3. score: provisional volume excluded, never positive evidence ---------------------------------------------
def _liquidity(data, **kw):
    return next(f for f in score_etf(data, **kw).factor_results if f.factor == "LIQUIDITY")


SCORE = [
    ("provisional high", provisional_volume(900000), EtfFactorStatus.UNAVAILABLE, LIQUIDITY_VOLUME_SESSION_INCOMPLETE),
    ("provisional low", provisional_volume(10), EtfFactorStatus.UNAVAILABLE, LIQUIDITY_VOLUME_SESSION_INCOMPLETE),
    ("conflicting", session_volume(900000, stamp="24-Sep-2026 16:00:00"), EtfFactorStatus.UNAVAILABLE, LIQUIDITY_VOLUME_SESSION_CONFLICT),
    ("legacy metadata", session_volume(900000, metadata=None), EtfFactorStatus.UNAVAILABLE, LIQUIDITY_VOLUME_SESSION_INCOMPLETE),
    ("complete", session_volume(900000), EtfFactorStatus.SCORED, None),
]


@pytest.mark.parametrize("name,volume,status,reason", SCORE, ids=[s[0] for s in SCORE])
def test_liquidity_factor_scores_only_verified_volume_with_explicit_diagnostic(name, volume, status, reason):
    factor = _liquidity(engine_input(volume))
    assert factor.status == status and factor.reason == reason
    if status == EtfFactorStatus.UNAVAILABLE:
        assert factor.normalized_score is None and factor.weighted_contribution is None  # never coerced to 0 or neutral


def test_provisional_high_volume_does_not_improve_the_score_and_is_identical_to_no_volume():
    with_provisional = score_etf(engine_input(provisional_volume(900000)))
    without = score_etf(engine_input(None))
    assert with_provisional.overall_score == without.overall_score
    assert with_provisional.data_completeness == without.data_completeness
    assert score_etf(engine_input(session_volume(900000))).overall_score > with_provisional.overall_score


def test_provisional_low_volume_does_not_lower_the_score_either():
    assert score_etf(engine_input(provisional_volume(10))).overall_score == score_etf(engine_input(None)).overall_score


def test_sensitivity_flag_includes_provisional_volume_but_only_when_explicitly_requested():
    data = engine_input(provisional_volume(900000))
    assert _liquidity(data, include_provisional_volume=True).status == EtfFactorStatus.SCORED
    assert _liquidity(data).status == EtfFactorStatus.UNAVAILABLE


# ---- 4. amended P2 combination (table driven) -------------------------------------------------------------------
PROV = assess_volume_session(provisional_volume(10), CALENDAR)
VERIFIED = assess_volume_session(session_volume(10), CALENDAR)
P2 = [
    # authoritative (provisional excluded), sensitivity (provisional included), final, hold reason
    (R.STRONG_OPPORTUNITY, R.STRONG_OPPORTUNITY, R.INSUFFICIENT_DATA, LIQUIDITY_EVIDENCE_UNVERIFIED),
    (R.OPPORTUNITY, R.OPPORTUNITY, R.INSUFFICIENT_DATA, LIQUIDITY_EVIDENCE_UNVERIFIED),
    (R.OPPORTUNITY, R.WATCH, R.INSUFFICIENT_DATA, LIQUIDITY_EVIDENCE_UNVERIFIED),
    (R.WATCH, R.OPPORTUNITY, R.INSUFFICIENT_DATA, LIQUIDITY_EVIDENCE_UNVERIFIED),   # favorable from EITHER assessment
    (R.AVOID, R.STRONG_OPPORTUNITY, R.INSUFFICIENT_DATA, LIQUIDITY_EVIDENCE_UNVERIFIED),
    (R.AVOID, R.AVOID, R.AVOID, None),                                              # AVOID needs both assessments
    (R.WATCH, R.WATCH, R.WATCH, None),
    (R.AVOID, R.WATCH, R.INSUFFICIENT_DATA, LIQUIDITY_EVIDENCE_UNVERIFIED),         # disagreement
    (R.WATCH, R.AVOID, R.INSUFFICIENT_DATA, LIQUIDITY_EVIDENCE_UNVERIFIED),
    (R.INSUFFICIENT_DATA, R.WATCH, R.INSUFFICIENT_DATA, None),                      # existing data gate already explains it
    (R.WATCH, R.INSUFFICIENT_DATA, R.INSUFFICIENT_DATA, None),
]


@pytest.mark.parametrize("authoritative,sensitivity,final,hold", P2)
def test_amended_p2_combination(authoritative, sensitivity, final, hold):
    assert apply_liquidity_policy(authoritative, sensitivity, PROV) == (final, hold)


@pytest.mark.parametrize("rec", list(R))
def test_verified_volume_bypasses_the_p2_hold(rec):
    assert apply_liquidity_policy(rec, R.AVOID, VERIFIED) == (rec, None)


def test_favorable_without_any_fresh_volume_is_held_but_other_outcomes_are_untouched():
    assert apply_liquidity_policy(R.OPPORTUNITY, R.OPPORTUNITY, None) == (R.INSUFFICIENT_DATA, LIQUIDITY_EVIDENCE_UNVERIFIED)
    assert apply_liquidity_policy(R.WATCH, R.WATCH, None) == (R.WATCH, None)
    assert apply_liquidity_policy(R.AVOID, R.AVOID, None) == (R.AVOID, None)


# ---- 5. end to end through the real engine ----------------------------------------------------------------------
def test_provisional_volume_cannot_produce_a_favorable_recommendation():
    data = engine_input(provisional_volume(900000), growth=1.001)
    a = assess_etf(data)
    assert a.liquidity_evidence["authoritative_recommendation"] in ("OPPORTUNITY", "STRONG_OPPORTUNITY")
    assert a.recommendation == R.INSUFFICIENT_DATA and a.liquidity_evidence["hold_reason"] == LIQUIDITY_EVIDENCE_UNVERIFIED
    assert a.liquidity_evidence["provisional_volume_excluded"] is True


def test_the_same_fund_with_verified_volume_keeps_its_favorable_classification():
    a = assess_etf(engine_input(session_volume(900000), growth=1.001))
    assert a.recommendation in (R.OPPORTUNITY, R.STRONG_OPPORTUNITY) and a.liquidity_evidence["hold_reason"] is None


def test_provisional_inclusive_assessment_is_a_sensitivity_check_only():
    a = assess_etf(engine_input(provisional_volume(900000), growth=1.001))
    assert a.liquidity_evidence["provisional_inclusive_sensitivity"] is not None
    liquidity = next(f for f in a.result.factor_results if f.factor == "LIQUIDITY")
    assert liquidity.status == EtfFactorStatus.UNAVAILABLE           # the reported (authoritative) result excludes it
    assert not next(g for g in a.gates if g.gate_id == "EXTREME_ILLIQUIDITY").triggered


def test_missing_market_price_does_not_change_the_liquidity_policy():
    a = assess_etf(engine_input(provisional_volume(900000), growth=1.001, market_price_fact=None))
    assert a.recommendation == R.INSUFFICIENT_DATA
    assert a.liquidity_evidence["volume_session"]["state"] == "PROVISIONAL"


def test_independent_poor_characteristics_still_decide_avoid_when_both_assessments_agree():
    # a verified sub-1,000 volume is a genuine, independent AVOID and is never softened by the P2 step
    assert assess_etf(engine_input(session_volume(5), growth=1.001)).recommendation == R.AVOID


def test_no_calendar_means_even_a_closed_late_fact_stays_provisional():
    a = assess_etf(engine_input(session_volume(900000), growth=1.001, calendar=None))
    assert a.liquidity_evidence["volume_session"]["reason"] == "TRADING_CALENDAR_UNAVAILABLE"
    assert a.recommendation == R.INSUFFICIENT_DATA


def test_market_status_changes_between_open_and_closed_snapshots_of_the_same_session():
    openv = assess_etf(engine_input(provisional_volume(900000), growth=1.001)).recommendation
    closed = assess_etf(engine_input(session_volume(900000), growth=1.001)).recommendation
    assert openv == R.INSUFFICIENT_DATA and closed in (R.OPPORTUNITY, R.STRONG_OPPORTUNITY)
