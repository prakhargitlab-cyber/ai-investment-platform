"""Frozen replay of the 329 persisted EVALUATED candidates of cycle d6cf4d0a (read-only snapshot, no provider/DB).

The persisted factor results carry no raw bars, so the replay re-derives every recommendation with the repository's
own functions (derive_etf_recommendation, _score_data_completeness, apply_liquidity_policy, assess_volume_session,
peer_results) applied to the stored factors/gates. ``test_factor_level_exclusion_matches_engine`` ties that factor
surgery to the real ``score_etf`` so the two cannot drift apart."""
import collections
import gzip
import json
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest

from app.etf_evidence import EtfFact, EtfMetric
from app.etf_full_universe import peer_results
from app.etf_liquidity_session import assess_volume_session
from app.etf_rule_engine import (
    EtfConfidenceLevel, EtfFactorScoreResult, EtfFactorStatus, EtfRecommendation as R, EtfRiskGate,
    EtfRiskGateCategory, EtfRiskGateSeverity, EtfRuleEngineFactor, EtfRuleEngineResult, _score_data_completeness,
    apply_liquidity_policy, derive_etf_recommendation, score_etf, LIQUIDITY_VOLUME_SESSION_INCOMPLETE,
)
from etf_liquidity_helpers import CALENDAR, engine_input, provisional_volume
from test_etf_rule_engine import ID, provenance

FIXTURE = Path(__file__).parent / "fixtures" / "etf_cycle_d6cf4d0a_evaluated_329.json.gz"
FAVORABLE = ("OPPORTUNITY", "STRONG_OPPORTUNITY")


def _load():
    return json.loads(gzip.decompress(FIXTURE.read_bytes()))


def _factor(d):
    return EtfFactorScoreResult(factor=EtfRuleEngineFactor(d["factor"]), weight=d["weight"], status=EtfFactorStatus(d["status"]),
        raw_metric=d.get("raw_metric"), normalized_score=d.get("normalized_score"), weighted_contribution=d.get("weighted_contribution"),
        freshness=d.get("freshness"), source_provenance=d.get("source_provenance"), confidence=d.get("confidence"), reason=d.get("reason"))


def _gate(d):
    return EtfRiskGate(gate_id=d["gate_id"], category=EtfRiskGateCategory(d["category"]), severity=EtfRiskGateSeverity(d["severity"]),
                       triggered=d["triggered"], reason=d.get("reason") or "")


def _result(rr, factors):
    scored = [f for f in factors if f.status == EtfFactorStatus.SCORED]
    weight = sum(f.weight for f in scored)
    dc = weight / 100
    return EtfRuleEngineResult(rule_engine_version=rr["rule_engine_version"], instrument_id=rr["instrument_id"],
        as_of=datetime.fromisoformat(rr["as_of"]), factor_results=tuple(factors),
        overall_score=(sum(f.weighted_contribution for f in scored) * 100 / weight) if weight else None, data_completeness=dc,
        confidence=EtfConfidenceLevel.HIGH if dc >= .8 else EtfConfidenceLevel.MEDIUM if dc >= .5 else EtfConfidenceLevel.LOW)


def _exclude_provisional_liquidity(factors):
    out = [replace(f, status=EtfFactorStatus.UNAVAILABLE, normalized_score=None, weighted_contribution=None,
                   reason=LIQUIDITY_VOLUME_SESSION_INCOMPLETE)
           if f.factor == EtfRuleEngineFactor.LIQUIDITY and f.status == EtfFactorStatus.SCORED else f for f in factors]
    rest = [f for f in out if f.factor != EtfRuleEngineFactor.DATA_COMPLETENESS]
    return rest + [_score_data_completeness(rest)]


def _volume_fact(v):
    f = v["volume_fact"]
    metadata = {"session": {"timestamp": f["timestamp"], "marketStatus": {"marketStatus": f["market_status"]}},
                "timestamp_basis": f["basis"]}
    return EtfFact(instrument_id=ID, metric=EtfMetric.TRADING_VOLUME, value=f["value"], unit="shares",
        as_of_date=date.fromisoformat(f["as_of"]), provenance=provenance(provider="NSE", source_type="NSE_ETF_MARKET_WATCH",
            retrieved_at=datetime.fromisoformat(f["retrieved_at"]), source_metadata=metadata))


def replay(v):
    rr = v["rule_engine_result"]
    factors, gates = [_factor(f) for f in rr["factor_results"]], [_gate(g) for g in v["risk_gates"]]
    stored_engine = derive_etf_recommendation(_result(rr, factors), gates)
    session = assess_volume_session(_volume_fact(v), CALENDAR)
    # authoritative: provisional volume excluded from the gate and the score, completeness recomputed
    pf = _exclude_provisional_liquidity(factors) if not session.verified else factors
    pres = _result(rr, pf)
    pg = [replace(g, triggered=False) if g.gate_id == "EXTREME_ILLIQUIDITY" and not session.verified else
          replace(g, triggered=pres.data_completeness < 0.3) if g.gate_id == "INSUFFICIENT_COMPLETENESS" else g for g in gates]
    authoritative = derive_etf_recommendation(pres, pg)
    # sensitivity: provisional volume scored, 1,000 gate not applied
    sg = [replace(g, triggered=False) if g.gate_id == "EXTREME_ILLIQUIDITY" and not session.verified else g for g in gates]
    sensitivity = derive_etf_recommendation(_result(rr, factors), sg)
    final, hold = apply_liquidity_policy(authoritative, sensitivity, session)
    return dict(symbol=v["symbol"], stored=v["stored"], engine=stored_engine.value, session=session, authoritative=authoritative.value,
                sensitivity=sensitivity.value, final=final.value, hold=hold, pres=pres, res=_result(rr, factors),
                gated=any(g.gate_id == "EXTREME_ILLIQUIDITY" and g.triggered for g in gates), peer=v["peer_group"])


@pytest.fixture(scope="module")
def replayed():
    data = _load()
    rows = [replay(v) for v in data]
    # real peer step (etf_full_universe.peer_results) for UNCLASSIFIED peers; classified peers are not downgraded by it
    for label in ("engine", "final"):
        cands = [{"global_instrument_id": r["symbol"], "recommendation": r[label], "rule_engine_result": {"overall_score": 0}}
                 for r in rows if r["peer"] == "UNCLASSIFIED"]
        peer_results(cands, {})
        after = {c["global_instrument_id"]: c["recommendation"] for c in cands}
        for r in rows:
            r[label + "_peer"] = after.get(r["symbol"], r[label])
    return rows


def test_fixture_is_the_complete_frozen_cycle(replayed):
    assert len(replayed) == 329 and len({r["symbol"] for r in replayed}) == 329
    assert collections.Counter(r["peer"] == "UNCLASSIFIED" for r in replayed)[True] == 147


def test_replay_reproduces_the_stored_baseline_exactly(replayed):
    assert [(r["symbol"], r["stored"], r["engine_peer"]) for r in replayed if r["stored"] != r["engine_peer"]] == []
    assert collections.Counter(r["stored"] for r in replayed) == {"WATCH": 124, "INSUFFICIENT_DATA": 75, "AVOID": 61,
                                                                  "OPPORTUNITY": 64, "STRONG_OPPORTUNITY": 5}
    assert sum(r["engine"] in FAVORABLE and r["engine_peer"] == "INSUFFICIENT_DATA" for r in replayed) == 73


def test_every_persisted_volume_is_provisional_intraday_evidence(replayed):
    assert collections.Counter((r["session"].state.value, r["session"].reason) for r in replayed) == {("PROVISIONAL", "MARKET_NOT_CLOSED"): 329}


def test_frozen_p2_outcome_counts(replayed):
    assert collections.Counter(r["final_peer"] for r in replayed) == {"INSUFFICIENT_DATA": 240, "WATCH": 80, "AVOID": 9}


def test_frozen_p2_transition_matrix(replayed):
    matrix = collections.Counter((r["stored"], r["final_peer"]) for r in replayed)
    assert dict(matrix) == {("AVOID", "AVOID"): 9, ("AVOID", "WATCH"): 15, ("AVOID", "INSUFFICIENT_DATA"): 37,
                            ("WATCH", "WATCH"): 65, ("WATCH", "INSUFFICIENT_DATA"): 59,
                            ("OPPORTUNITY", "INSUFFICIENT_DATA"): 64, ("STRONG_OPPORTUNITY", "INSUFFICIENT_DATA"): 5,
                            ("INSUFFICIENT_DATA", "INSUFFICIENT_DATA"): 75}


def test_no_favorable_and_no_new_avoid(replayed):
    assert not [r["symbol"] for r in replayed if r["final_peer"] in FAVORABLE]
    assert not [r["symbol"] for r in replayed if r["final_peer"] == "AVOID" and r["stored"] != "AVOID"]


def test_the_fifty_gated_avoids(replayed):
    gated = [r for r in replayed if r["gated"]]
    assert len(gated) == 50 and all(r["stored"] == "AVOID" for r in gated)
    assert collections.Counter(r["final_peer"] for r in gated) == {"INSUFFICIENT_DATA": 34, "WATCH": 15, "AVOID": 1}
    favorable = [r for r in gated if r["authoritative"] in FAVORABLE or r["sensitivity"] in FAVORABLE]
    assert len(favorable) == 33 and sum(r["peer"] == "UNCLASSIFIED" for r in favorable) == 15


def test_score_confidence_and_coverage_changes(replayed):
    assert collections.Counter(round(r["res"].data_completeness, 2) for r in replayed) == {0.65: 326, 0.2: 2, 0.4: 1}
    assert collections.Counter(round(r["pres"].data_completeness, 2) for r in replayed) == {0.5: 326, 0.05: 2, 0.25: 1}
    assert all(r["res"].confidence == r["pres"].confidence for r in replayed)
    deltas = sorted(r["pres"].overall_score - r["res"].overall_score for r in replayed)
    assert round(deltas[0], 1) == -49.1 and round(deltas[-1], 1) == 24.1


def test_every_provisional_result_names_its_reason(replayed):
    held = [r for r in replayed if r["hold"]]
    assert len(held) == 237 and all(r["hold"] == "LIQUIDITY_EVIDENCE_UNVERIFIED" for r in held)


def test_factor_level_exclusion_matches_engine():
    data = engine_input(provisional_volume(900000), growth=1.001)
    engine_result = score_etf(data)
    inclusive = score_etf(data, include_provisional_volume=True)
    surgery = _exclude_provisional_liquidity(list(inclusive.factor_results))
    assert [(f.factor, f.status, f.reason) for f in surgery] == [(f.factor, f.status, f.reason) for f in engine_result.factor_results]
    assert _result({"rule_engine_version": "x", "instrument_id": "i", "as_of": "2026-09-25T11:00:00+00:00"}, surgery).overall_score \
        == pytest.approx(engine_result.overall_score)
