# ETF Radar - history onboarding, request volume and evidence classification (2026-12-07)

Scope: code and fixtures only. No live cycle was run; persisted cycle records for `0058381b`, `3d66da43`
and `339c5c74` were not reachable from the development sandbox, so live counts are stated as unverified.

| Symptom | Cause | Status | Fix / test |
|---|---|---|---|
| History onboarding: 0 successes | An older Yahoo window returning "no data" made the whole ETF `TECHNICAL_FAILURE` even though newer bars were stored; the old test pinned that behaviour | Confirmed by code | Older no-data window after stored recent bars -> `SUCCESS_WITH_DATA` with `coverage=PARTIAL_OLDER_HISTORY_UNAVAILABLE`; transient errors still fail. `test_etf_history_request_bound.py` |
| ~1 request/second for hours | Gap repair issued one window per isolated missing run; holidays absent from the stored calendar and no-trade days become single-session gaps | Confirmed by code and fixture (131 windows for one fixture); live mix unverified | At most `ETF_MAX_HISTORY_WINDOWS=3` contiguous windows per ETF per cycle; no in-loop retries |
| `YAHOO_EMPTY_OR_MALFORMED_RESPONSE` | The label is chosen when Yahoo gives no explicit reason; yfinance raises `YFPricesMissingError` for an empty range, so "malformed" is an unproven name for "empty" | Confirmed (classifier reading) | Not renamed; behaviour documented. No listing date is inferred from Yahoo errors |
| `PHARMAIETF`, `ICICIB22`, `PSUBNKIETF` | ICICIB22 2022-04-14..16 is two NSE holidays; PHARMAIETF is an explicit Yahoo chart error; PSUBNKIETF 2023-07-31..08-03 are ordinary sessions | Hypotheses (symbol mapping, listing date, thin trading) not separated without live data | Bounded by the window ceiling; evidence kept as partial coverage |
| 359 evidence failures | `FAILED` = no acquisition result or any technical-failure attempt; `VERIFIED` needs `READY`. Reason codes were not aggregated | Counter logic is correct; per-reason causes unknown | `classify_etf_evidence` adds `evidence_classification`/`evidence_reasons` per ETF and `selection.evidence_outcome_summary` counts (secret-free). Official AUM/TER sources remain unavailable by design (AMFI/SBI/doc flags off) |
| Progress bar looked ~35% | `.bar-track-indeterminate span { width: 35% }` | Confirmed | ETF shows text "Overall progress unavailable"; `overall_percentage` is hard-coded `None` in the API (not calculated) |

Not changed: request budgets, fencing, identity checks, readiness rules, AMFI/SBI/document flags, Equity Radar.
Open: cross-cycle persistence of "older window unavailable" for ETFs with fewer than 253 sessions; they may re-request up to 3 windows per cycle.
