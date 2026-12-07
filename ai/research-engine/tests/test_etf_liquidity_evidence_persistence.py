"""P2 diagnostics survive the cycle result -> persisted payload path; legacy payloads without them stay valid."""
import json
from datetime import datetime, timezone
from uuid import UUID

from app.etf_opportunity_cycle import EtfCycleCandidateResult, EtfCycleDisposition, EtfCycleResult, etf_cycle_result_to_dict, _trading_calendar
from app.etf_rule_engine import LIQUIDITY_EVIDENCE_UNVERIFIED, assess_etf
from etf_liquidity_helpers import engine_input, provisional_volume

NOW = datetime(2026, 9, 25, 11, tzinfo=timezone.utc)


def _payload(candidate):
    result = EtfCycleResult(radar_version="t", cycle_id=UUID(int=1), correlation_id=None, as_of=NOW, candidates=(candidate,),
                            ranked=(), excluded_by_reason={})
    return etf_cycle_result_to_dict(result)


def _candidate(**kw):
    a = assess_etf(engine_input(provisional_volume(900000), growth=1.001))
    base = dict(global_instrument_id=UUID(int=9), symbol="GOLDBEES", disposition=EtfCycleDisposition.EVALUATED, reason="EVALUATED",
                rule_engine_result=a.result, risk_gates=a.gates, recommendation=str(a.recommendation),
                liquidity_evidence=a.liquidity_evidence)
    return EtfCycleCandidateResult(**(base | kw))


def test_liquidity_evidence_and_hold_reason_are_persisted_and_json_round_trip():
    payload = _payload(_candidate())
    c = payload["candidates"][0]
    assert c["recommendation"] == "INSUFFICIENT_DATA"
    assert c["liquidity_evidence"]["volume_session"]["state"] == "PROVISIONAL"
    assert c["liquidity_evidence"]["hold_reason"] == LIQUIDITY_EVIDENCE_UNVERIFIED
    assert LIQUIDITY_EVIDENCE_UNVERIFIED in c["missing_data"] and "LIQUIDITY" in c["missing_data"]
    assert json.loads(json.dumps(payload)) == payload


def test_provisional_gate_is_visible_in_persisted_risk_gates():
    gates = {g["gate_id"]: g for g in _payload(_candidate())["candidates"][0]["risk_gates"]}
    assert gates["LIQUIDITY_EVIDENCE_PROVISIONAL"]["triggered"] is True
    assert gates["EXTREME_ILLIQUIDITY"]["triggered"] is False


def test_candidate_without_p2_diagnostics_still_serializes_for_legacy_consumers():
    c = _payload(_candidate(liquidity_evidence=None))["candidates"][0]
    assert c["liquidity_evidence"] is None and LIQUIDITY_EVIDENCE_UNVERIFIED not in (c.get("missing_data") or [])


def test_trading_calendar_loader_never_seeds_and_fails_closed():
    class Store:
        def load_market_schedules(self, markets=None): return []
        def load_market_calendar_exceptions(self, markets=None): return []
    class Broken:
        def load_market_schedules(self, markets=None): raise RuntimeError("db down")
    assert _trading_calendar(Store()) is None      # empty schedules -> unavailable, not invented
    assert _trading_calendar(Broken()) is None     # error -> unavailable
    assert _trading_calendar(object()) is None     # store without calendar support
