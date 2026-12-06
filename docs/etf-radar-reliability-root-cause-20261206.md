# ETF Radar reliability and research readiness: root-cause matrix

Branch `feature/fresh-install-image-provenance`, base `ddd4e36`. Diagnosis was read-only against the repository
and tests. No live database, cluster, provider or deployment was touched, so live cycle data
(`35db0c7f-69ac-4973-9b89-d2992eaa9580`) was **not** inspected.

| Issue | Evidence | Root cause | Classification | Action |
|---|---|---|---|---|
| A. Cycle `FAILED` with generic `OPPORTUNITY_CYCLE_FAILED` | `opportunity_worker._run_one` catch-all stored only the generic code; budget exhaustion (`RuntimeError('ETF_REQUEST_BUDGET_EXHAUSTED')`) and the `max_seconds` `asyncio.wait_for` timeout both reached it | Terminal cause was logged only, never persisted, so the budget/time limit could not be told apart from a defect | Confirmed code defect | Fixed: cause tagged by the cycle (`safe_error_code`) and persisted; `failure_reason` saved in the checkpoint selection |
| A. Which limit actually ended `35db0c7f` | Cycle row not available here. Request ceiling 1500 vs. roughly 1 + 2 per ETF baseline calls + up to 3 history windows per ETF is plausible but not proven; 3600 s with 1 s request spacing is also possible | Unknown | Unknown / requires additional evidence | Inspect `selection.request_reservations` and `updated_at` of the cycle; with the fix a new failure states its cause |
| A. Provider failures terminating the cycle | `acquire_etf_history` converts provider exceptions to `TECHNICAL_FAILURE`; `_ensure_etf_history` returns per-instrument; checkpoint marks `RETRYABLE_FAILURE`; loop continues | Not a defect: only the global request budget, time budget, ownership loss or all-instruments-failed end the cycle | No defect found | Locked by tests |
| B. Historical windows failing (`YFPricesMissingError`, explicit chart errors, empty/malformed responses) | `HistoricalPriceProvider` fails closed on multi-day empty ranges by design; canonical NSE rows carry no verified `listingDate` (`listing_date_verification_status: MISSING` in discovery), so older windows are requested before listing | Provider has no data for pre-listing ranges and the code cannot prove emptiness | Provider limitation + data quality limitation (missing verified listing date source) | Not relaxed. Needs an approved listing-date source (see decisions) |
| B. Recent bars survive later failures | Windows persisted per window, newest first (`ddd4e36`) | n/a | No defect | Existing tests |
| C. Five core metrics absent | `research_etf_amfi_navall_enabled`, `research_etf_sbi_ter_enabled`, `research_etf_official_document_fetch_enabled` all default `False`; no source supplies bid/ask or tracking metrics | Acquisition disabled / no authorised source | Configuration limitation and missing source authorization | Not enabled. Missing stays `UNAVAILABLE` |
| D. 359 vs 360 | Published snapshot stores `official_sha256` / `official_as_of`; the failed cycle froze its own snapshot | Cannot conclude without both snapshot rows | Unknown / requires additional evidence | Compare the two `official_sha256` values and ISIN sets |
| D. Failed cycle overwriting publication | Publication happens only in the final fenced `save_etf_radar_cycle`; failure raises earlier | n/a | No defect | New test: last publication unchanged after failure |
| E. Progress semantics | `EtfPhaseProgressPanel`, stage-scoped percent, FAILED alert already present | n/a | No defect found | Existing frontend tests |
| F. `0 sessions` | `history_observations = len(select_etf_history_bars(...))`, i.e. verified persisted sessions only | Instruments whose history windows failed have no persisted bars | Truly unavailable (consequence of B) | None |

## Fix implemented

* `cycle_checkpoint.mark_safe_failure` / `safe_failure_code`.
* `etf_full_universe.classify_etf_cycle_failure`: only exact internal constants (never embedded or provider text) and a
  timeout whose elapsed time reached `max_seconds` become a specific code, e.g. `ETF_REQUEST_BUDGET_EXHAUSTED`,
  `ETF_CYCLE_TIME_BUDGET_EXHAUSTED`, `NSE_ACCESS_RESTRICTED`.
* `opportunity_worker`: persists the specific code; any other exception stays `OPPORTUNITY_CYCLE_FAILED`.
* The original exception type and message are unchanged; ownership fencing, budgets and cancellation are untouched.

## Decisions needing approval

1. Whether budget exhaustion during history onboarding should still fail the whole cycle (current, conservative) or
   publish with explicit history gaps.
2. Approving a verified listing-date source to stop pre-listing window requests.
3. Whether and when to enable AMFI NAVAll, SBI TER and official-document acquisition.
