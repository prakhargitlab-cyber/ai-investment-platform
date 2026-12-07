# ETF liquidity evidence policy (P2): completed-session volume only

Policy id `ETF_LIQUIDITY_P2_V1`. Applies to the ETF rule engine (`app/etf_rule_engine.py`) and the radar cycle.

## Why
NSE market-watch `totalTradedVolume` is **cumulative for the session in progress**. In cycle `d6cf4d0a` every one of the
329 evaluated ETFs carried only intraday volume (`marketStatus: Open`, stamp ~10:39 IST). Of the 50 ETFs the 1,000-unit
gate sent to AVOID, 39 had >= 1,000 on the last completed session, so provisional volume is not a valid gate input, and
removing it from the score moves scores by -49 to +24 points. Missing evidence is therefore treated as *unknown*, never
as good or bad.

## Rules
1. **Verified completed-session volume only** may trigger `EXTREME_ILLIQUIDITY` (threshold unchanged: `< 1,000`) or feed
   the authoritative liquidity score.
2. A volume fact is *verified* (`COMPLETE`) only if all hold (`app/etf_liquidity_session.py`):
   NSE market-session metadata present (`timestamp_basis = NSE_MARKET_SESSION_IST`); envelope `marketStatus.marketStatus`
   is `Closed`; the envelope timestamp (IST) is on the fact's `as_of_date`; that date has an official session in the
   persisted trading calendar (special sessions and early closes honoured, closures and weekends rejected); the timestamp
   is at or after that session's official close; and the fact was retrieved at or after the close.
   * `PROVISIONAL`: session still open / stamp before close / metadata missing, incomplete or legacy / no calendar.
   * `CONFLICT`: stamp date differs from the fact date, no official session on the date, or retrieved before the close
     while claiming `Closed`.
   Anything unproven fails closed. Legacy facts are never reinterpreted as completed-session evidence.
3. Provisional/conflicting volume is **excluded** (not zeroed, not neutral) from the authoritative score with factor
   reason `LIQUIDITY_VOLUME_SESSION_INCOMPLETE` / `LIQUIDITY_VOLUME_SESSION_CONFLICT`, and a non-blocking gate
   `LIQUIDITY_EVIDENCE_PROVISIONAL` is triggered. Freshness limits (`ETF_MAX_AGE`) are unchanged.
4. **Sensitivity comparison** (`assess_etf`): the candidate is also assessed with provisional volume scored (1,000 gate
   not applied). That is a sensitivity check only, never evidence. Final recommendation (`apply_liquidity_policy`):
   * either assessment favorable -> `INSUFFICIENT_DATA` (`LIQUIDITY_EVIDENCE_UNVERIFIED`);
   * either assessment `INSUFFICIENT_DATA` -> `INSUFFICIENT_DATA`;
   * AVOID only when both assessments are AVOID; WATCH only when both are WATCH;
   * AVOID vs WATCH disagreement -> `INSUFFICIENT_DATA` (`LIQUIDITY_EVIDENCE_UNVERIFIED`);
   * a favorable result with no fresh volume at all is also held.
   The existing UNCLASSIFIED peer-group downgrade is applied afterwards, unchanged.
5. Verified volume bypasses the hold: the same fund with a completed session keeps its classification.

## Persisted / API shape (additive)
Candidates gain `liquidity_evidence` `{policy, volume_session{state,reason,session_date,source_timestamp,market_status,
session_close_utc}, provisional_volume_excluded, authoritative_recommendation, provisional_inclusive_sensitivity,
final_recommendation, hold_reason}`; `missing_data` gains `LIQUIDITY_EVIDENCE_UNVERIFIED` when held; `risk_gates` gains
`LIQUIDITY_EVIDENCE_PROVISIONAL`. Cycles published earlier are not rewritten and have no `liquidity_evidence`
(consumers must treat absence as *unknown*, never as completed-session evidence).
New cycle payloads carry a top-level `policy_version` (`ETF_LIQUIDITY_P2_V1`); its absence marks a pre-P2 cycle.

## Operational consequence
**A cycle run while the market is open (or before verified completed-session volume exists) yields no OPPORTUNITY or
STRONG_OPPORTUNITY classifications.** Run cycles after the close (the exchange's final `16:00:00` / `Closed` stamp) or
separately acquire the previous completed session's volume. No stale NSE value is substituted and historical Yahoo bar
volumes are not assumed.

## Separation of concerns
Analysis readiness (`ready_for_analysis`), fund-evidence readiness and entry readiness (`_entry_session_verified`,
`FAVORABLE_ENTRY_ZONE`) remain independent. Entry readiness additionally requires completed-session volume: the
candidate's recorded `liquidity_evidence` must be `COMPLETE` under this policy for the same observation, and the fact is
re-assessed against the official calendar. All earlier entry gates still apply. An actionable entry also requires an
OPPORTUNITY / STRONG_OPPORTUNITY classification and no triggered blocking gate.

## Calendar
The official session calendar comes from the persisted `load_market_schedules` / `load_market_calendar_exceptions`
(read-only). Nothing is seeded; an empty or unreadable calendar leaves volume provisional.
A full cycle loads one snapshot per invocation (plus one retry before the published pass if the first was unreadable) and
shares it across every ETF. It is never persisted, so a recovered cycle reloads the current rows.

## Dashboard shortlists (`frontend/app/lib/etf-shortlists.ts`)
* **Best to Buy**: P2 cycle, favorable classification, canonical identity, verified peer group, completed-session volume no
  more than one day old when viewed, spread, aligned NAV and price, all five fund metrics, no triggered blocking gate, and a
  verified favorable entry.
* **Best to Sell**: a triggered, verified, current `exit_signal` that matches a documented rule in `DOCUMENTED_EXIT_RULES`,
  plus a verified holding for position rules. **No ETF exit rule is approved, so that registry is empty and so is the list.**
  AVOID is never an exit rule.
* **Preliminary Research Watchlist**: favorable but unverified, WATCH, liquidity-held and AVOID results. Research only.
