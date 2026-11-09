# ETF Radar evidence and recommendation-readiness investigation

Observed on 2026-11-09. Repository branch: `feature/fresh-install-image-provenance`,
commit `b3d4854fda870e1bfaa6df0346a2a0cb4f8dddf5`.

This is a diagnosis and implementation plan, not live acceptance of new acquisition or recommendations.
No application code, settings, schema, baseline, promotion evidence or audit artifact was changed.
The five pre-existing untracked patch exports were left untouched. This report is the only new file.

## Findings and evidence status

### Confirmed runtime observations

The completed source cycle is `961d2c27-681a-49b6-adbe-58e41bdb6a55`, created
2026-11-07 22:32:22 UTC and completed 22:52:33 UTC. Its source universe contains 359 entries.
The user-reported 58 ranked opportunities and zero favorable entries were not independently
recalculated; no research cycle was executed during this investigation.

Direct PostgreSQL diagnostics used bounded repeatable-read, read-only transactions with
`SHOW transaction_read_only = on`, statement timeouts and explicit rollback. Small-column results:

| Item | Observed result |
|---|---|
| Initialization status | `COMPLETED` |
| Initialization outcome | `ETF_INITIALIZATION_COMPLETED` |
| Initialization validation reason | `NULL` |
| Initialization expected/source ETF count | 359 / 359 |
| Official security-master source count at initialization | 2,632 |
| Initialization completed | 2026-11-07 22:32:09 UTC |
| Current active canonical NSE ETFs | 359, all unique ISINs and primary symbols |
| Current ETF identity snapshot | Count and source-identity SHA-256 digest match completed initialization |
| Invalid NSE mapping rows under the checked identity predicates | 0 ETF; 0 Equity |
| Equity import completion / active bootstrap lease | Completed / inactive at observation |
| Stored market-price facts | 358 instruments, official NSE, REAL, effective 2026-11-06 |
| Stored volume facts | 359 instruments, official NSE, REAL, effective 2026-11-06 |
| Stored AUM / TER / TE / TD / BID / ASK / spread facts | 0 for every metric |
| Stored ETF NAV observations | 0 |
| ETF history bars | 133,311 REAL Yahoo bars across 122 instruments, through 2026-11-06 |
| Missing market-price evidence | `LIQUIDBETA` |

The listed mapping checks cover exact provider/security/symbol/exchange/currency, VERIFIED status,
verification timestamp, confidence >=0.9 and non-broker resolution source. The matching initialization
digest proves that the ETF ISIN/symbol set has not changed since its validated initialization.
These SQL checks are not a replay of an authenticated application readiness response.

An explicitly allowlisted Settings-only diagnostic inside the running Research Engine returned:

```json
{
  "research_etf_official_document_fetch_enabled": false,
  "research_etf_amfi_navall_enabled": false,
  "research_etf_sbi_ter_enabled": false,
  "research_opportunity_recovery_paused": true,
  "research_opportunity_scheduler_enabled": false,
  "research_etf_manual_execution_enabled": true,
  "research_etf_full_universe_execution_enabled": true
}
```

Only `app.settings.Settings` was imported for this diagnostic; no application startup, persistence
constructor, worker or acquisition provider was invoked. Source-cycle `document_acquisition` is `{}`.
The acquisition-attempt table has no attempts for the five missing metrics. This is evidence of
non-invocation, not evidence of failed parsing or failed persistence for those metrics.

### The reported UI initialization failure

There is **no current persisted initialization failure code**. The actual initialization outcome is
`ETF_INITIALIZATION_COMPLETED`, with `validation_reason=NULL`, from
`portfolio.radar_initialization_state`. Its current canonical count and identity fingerprint match.

The older cycle `80e40644-e9ba-463c-93b3-0d0d663bb6a9` failed with
`ETF_CANONICAL_UNIVERSE_EMPTY` at 2026-11-07 17:37 UTC, before the successful initialization above.
That historical research-cycle failure must not be presented as a current bootstrap failure.

Current readiness-table existence, configured NSE weekday schedules and absence of active cycle slots
were also verified. Bounded sanitized log sampling did not capture a readiness error code.
An authenticated browser/API response or the exact UI error text is still needed to establish the
current UI failure's cause; no authenticated user session was available to this diagnostic.

Relevant paths:

* `services/portfolio-service/src/main/java/com/aiinvestment/portfolio/application/RadarInitializationStore.java:15`
  reads the durable initialization outcome; `RadarReadinessService.java:26` validates current identities
  and the completed snapshot before declaring canonical readiness.
* `ai/research-engine/app/portfolio_orchestration.py:121` obtains canonical readiness via an authenticated
  read. `app/radar_deployment_readiness.py:83` checks storage/calendar prerequisites; `:133` composes
  the public per-Radar result.
* `frontend/app/components/radar-business-readiness.tsx:19` fetches and validates readiness; `:23`
  turns request/contract failures into generic unavailable state. `:56` handles the explicit
  initialization request separately, but does not prove a persisted initialization failure itself.
* `frontend/app/lib/radar-readiness.ts:24` rejects incompatible payloads. A UI unavailable/error state
  can therefore reflect transport, authorization or contract failure without a failed bootstrap row.

The UI cause is **unresolved**, not confirmed as a stale browser cache, routing failure or bad source.
Re-running bootstrap is not justified by the current database evidence.

## Per-metric acquisition support

| Metric | Implemented source-to-store path | Current runtime reason absent | Evidence/units/freshness |
|---|---|---|---|
| Expense ratio / TER | Approved document parser; also normal-cycle SBI official workbook adapter with exact scheme/AMC and two-AMFI-file ISIN verification | SBI flag false; document flag false; no TER attempts or facts. Non-SBI issuers have no general enabled TER adapter. | Generic percent normalized to `PERCENT_PA`; explicit effective date needed for fresh scoring; maximum age 90 days. SBI validates Regular Total TER, components and its stricter numeric bounds. |
| AUM | Approved document ingestion with reviewed document/section identity | No usable default public approved document; fetch disabled; no AUM attempts or facts | Explicit currency and scale; INR crore/lakh amounts normalized to INR. Foreign currency is preserved, not relabeled INR. Maximum age 35 days. |
| Tracking error | Approved document parser and existing persistence/screening | Same source/enablement gap; no TE attempts or facts | Nonnegative percent, its own unambiguous reporting date, maximum age 35 days. |
| Tracking difference | Approved document parser and existing persistence/screening | Same source/enablement gap; no TD attempts or facts | Signed percent, its own unambiguous reporting date, maximum age 35 days. |
| Bid-ask spread | Fact model, store, scoring/readiness readers and UI exist; producer/derivation does not | Normal production ingestion does not obtain BID/ASK; secondary adapter has no production caller; no BID/ASK/spread facts | A future producer must prove one security/provider/venue/currency/session/snapshot and retain parent evidence; same-date labels alone are insufficient. Existing spread freshness is one day. |

For every missing metric, current absence is **not attributable to stale cached values, rejected
stored values or failure to propagate existing facts**: there are no corresponding fact rows at all.
Source availability itself remains untested; this investigation made no market-provider requests.

Source-to-persistence references:

1. Flags: `ai/research-engine/app/settings.py:256`, `:258`, `:260` default to false.
2. Normal full-cycle document acquisition: `app/etf_full_universe.py:535-610`; access-tier check at
   `:566` skips the two default authenticated Nippon Product Notes before requesting them.
3. Approved pipeline: `app/etf_official_document_pipeline.py:110-115` ->
   `app/etf_document_discovery.py:94-130` -> `app/etf_acquisition.py:299` ->
   `app/etf_document_parser.py:50` identity/provenance gates and `:120` metric parsing.
4. Atomic fact/attempt persistence: `app/etf_acquisition.py:92` -> `app/etf_persistence.py:99-125`.
   Authority/effective-date selection is in `app/etf_persistence.py:128-139` and
   `app/etf_evidence.py:180-187`; freshness windows are `:194-213`.
5. SBI invocation: `app/etf_full_universe.py:614-627` -> `app/etf_sbi_ter_acquisition.py:69-124` ->
   `app/etf_identity_resolution.py:80-162` -> `app/sbi_ter_workbook_adapter.py:292`.
   Both exact identity confirmation and source validation remain required.
6. Nippon monthly records are staging only: `app/etf_nippon_persistence_guard.py:26-30,165-167`.
   No scoring-visible persistence should be enabled from them merely to fill gaps.
7. The existing `ai/research-engine/docs/etf-radar-evidence-source-matrix.md` SBI description and
   parts of `ai/research-engine/docs/etf-official-tracking-ingestion.md` reflect older staging policy. Current SBI
   opt-in implementation, not those historical descriptions, governs runtime capability.

### Why `include_tracking=False` is not the missing invocation

`app/etf_document_discovery.py:94-96` defaults the legacy single-document interface to AUM/TER only.
The batch helper at `:133-135` preserves that default. Its only callers are tests/internal helpers.
The actual production approved-document pipeline explicitly passes `include_tracking=True` at
`app/etf_official_document_pipeline.py:114`. There is no demonstrated production omission to fix.

`app/etf_document_parser.py:180-198` rejects TE/TD values without their own valid dates and never
borrows a shared AUM/TER date. Undated AUM/TER can be retained as evidence, but freshness is
`UNKNOWN_AS_OF` and screening rejects them as valid current metrics (`app/etf_screening.py:197-225`).

### BID/ASK are not yet a verified authoritative spread

* `app/etf_ingestion.py:87-95` and `app/nse_etf_market.py:178-180` acquire price, volume and NAV,
  not a bid/ask book.
* `app/etf_acquisition.py:253-293` supports secondary BID/ASK fields but has no production caller.
  It calls provider collection per invocation, reduces the datetime to a date, and omits the
  snapshot's venue/session metadata. Calling it twice would not prove a common quote snapshot.
* Shared Yahoo normalization stamps BID/ASK using `regularMarketTime`, not independently proved
  book timestamps (`app/structured_market.py:464-466,543-545,985-986,1021-1033`). It is secondary
  evidence and cannot be relabeled official-exchange evidence.
* The adapter/model permit zero BID/ASK (`tests/test_etf_acquisition_persistence.py:435-444`). A zero
  quote must never produce a spread or become a fabricated zero-spread observation.
* `app/etf_screening.py:119-180` requires selected price, volume and spread to have one provider,
  NSE venue and consistent session/security metadata, plus compatible official NAV and history.
  A Yahoo spread would not become compatible with the currently selected official NSE price/volume.
  Keep that gate intact. Existing optional metadata comparisons do not prove absent metadata.

NAV is another independent entry blocker: all 359 NSE NAV attempts returned
`SUCCESS_EMPTY / NSE_NAV_ZERO_UNAVAILABLE`; no ETF NAV observations exist. The disabled AMFI
path does not authorize equating an arbitrary AMFI scheme NAV with an exchange-listed ETF NAV.

## Exact current history failure classification

Source-scoped `ETF_ONBOARD` checkpoint results:

| Latest persisted reason | Instruments | Checkpoint state | Interpretation |
|---|---:|---|---|
| `HISTORICAL_PRICE_PROVIDER_UNAVAILABLE:YFPricesMissingError` | 236 | `RETRYABLE_FAILURE / TECHNICAL_FAILURE` | Provider acquisition failed; no proof of genuine historical absence |
| `VERIFIED_HISTORICAL_IDENTITY_MISMATCH:QUOTE_TYPE_MISMATCH` | 1 (`NV20`) | `RETRYABLE_FAILURE / TECHNICAL_FAILURE` | Explicit provider identity-type rejection; must remain blocked pending trustworthy resolution |
| No error; `SUCCESS_WITH_DATA` | 122 | `COMPLETED` | Successful acquisition; does not alone prove approved-range completeness |

Every row has one recorded checkpoint attempt in this source cycle. Total failed units: 237.
There are zero persisted `SUCCESS_EMPTY` history outcomes or explicit unsupported-source outcomes
in this source cycle. That is not proof that all 236 ETFs possess complete provider history.

Important interpretation and source references:

* `app/etf_full_universe.py:519,531-532` keys `ETF_ONBOARD` records by ISIN even though the column
  is named `global_instrument_id`; join to this source selection's ISIN, then its canonical UUID.
* The specific reason is in `payload.reason`; `failure_reason` is null for these rows.
  Failure preservation is `app/etf_history.py:280-301`.
* `app/historical_market_data.py:391-424` distinguishes single-day independently confirmed absence
  from a multiday Yahoo exception. Do not interpret Yahoo's “may be delisted” exception class as
  authoritative absence, delisting or a confirmed rate limit.
* Underlying Yahoo subtype, requested dates and response details are log-only in normal onboarding
  (`app/historical_market_data.py:229-262,298-320`); checkpoint SQL cannot recover information that
  was never persisted. Technical outages/rate limiting versus old-range availability remain unresolved.
* The oldest-first, <=731-day window loop stops at the first technical failure
  (`app/etf_full_universe.py:266-330`). It could prevent newer-window acquisition, but the current
  records alone do not prove that causal explanation. No new provider probes were made.
* Checkpoint retry records overwrite the prior outcome (`app/cycle_checkpoint.py:460-466`). They are
  not a complete append-only HTTP attempt ledger. A failure can coexist with earlier valid stored bars.
* Resumed restorable rows can be marked phase `REUSED`, including exhausted failures
  (`app/etf_full_universe.py:511-514`); counters should retain the original outcome distinction.

Existing targeted recovery eligibility (`app/etf_history_recovery.py:88-124`) distinguishes technical
provider failures from populated identity conflicts. Reuse it for a reviewed bounded plan; do not
automatically retry NV20, overwrite valid bars or start another full-universe cycle.

## Recommendation, API, UI and portfolio capabilities

The research path is present end-to-end:

1. `app/etf_rule_engine.py:445-475` derives the existing research recommendation without changing
   its financial thresholds. Enum `:73-78` is `STRONG_OPPORTUNITY`, `OPPORTUNITY`, `WATCH`,
   `AVOID`, `INSUFFICIENT_DATA`.
2. `app/etf_opportunity_cycle.py:219-237` loads persisted facts and runs scoring/risk/recommendation.
   `app/etf_screening.py:34-95` separately publishes preliminary score basis, five-metric completeness,
   entry assessment and actionable status. Missing AUM/TER/TE/TD/spread blocks actionable entry.
3. Bounded publication wires evidence at `app/etf_opportunity_cycle.py:443-478,540-550`;
   full publication does so at `app/etf_full_universe.py:650-670,708-734,761-763`.
4. `app/etf_persistence.py:157-183` persists/reads the full published payload;
   `app/main.py:539-547,580-585` exposes current/cycle results with no acquisition.
5. Gateway `services/api-gateway/src/main/java/com/aiinvestment/apigateway/PortfolioRouteController.java:151-171`
   forwards the research/ETF routes.
6. `frontend/app/components/etf-radar.tsx:1099-1105` fetches the result;
   `frontend/app/lib/etf-radar-model.ts:344-354,470-503` preserves the fields and independently
   withholds verified favorable entry unless the complete current contract passes.

Mandatory research readiness and five-field recommendation completeness are distinct contracts
(`app/etf_readiness.py:91-99`). The five metrics are supporting research evidence, so an evaluated,
ranked **preliminary research opportunity** can legitimately coexist with zero actionable entries.
Changing scoring weights or thresholds would not recover missing evidence.

Portfolio ETF HOLD/SELL is **not implemented**. `app/etf_persistence.py:185-233` receives only
canonical IDs and returns the same global research signal to all holders. It has no quantity, cost,
weight, user constraints or private portfolio context. The endpoint is `app/main.py:300-311`;
frontend mapping is `frontend/app/components/investment-workspace.tsx:585-607,3308-3309,3345-3353`.
`frontend/app/components/portfolio-radar-signal.tsx:88-101,132-145` keeps WATCH and AVOID labels.
Reused HOLD/exit CSS tones are not portfolio decisions. The ETF dashboard intentionally has no
BUY/SELL/HOLD counts (`etf-radar.tsx:1383-1389`). A position-aware private policy is a separate feature.

## Minimal implementation plan, in impact order

Diagnosis is presented before any proposed code implementation. No acquisition/feature flag should
be enabled merely to make a dashboard look complete.

1. **Reproduce and clarify the UI diagnostic.** Obtain the authenticated readiness response/code and
   distinguish canonical initialization, service/authorization failure and research evidence readiness.
   Preserve fixed error codes and show the last verified initialization outcome where appropriate;
   never infer a failed bootstrap from a failed GET. Fix only the reproduced request/contract defect.
   Correct historical SBI documentation separately; no runtime setting changes are needed for that.
2. **Offline regression closure for supported acquisition.** Add a real four-metric approved-document
   pipeline-to-reopened-store-to-published-candidate test, an explicit legacy AUM/TER-only default test,
   and document lifecycle fence tests. The current pipeline's nested acquisition service lacks the
   cycle fence/dispatch passed by SBI (`app/etf_document_discovery.py:116`, full cycle `:591`);
   first reproduce ownership-loss behavior, then pass the existing fence/dispatcher if needed.
   Do not activate that currently unused public-document path without the lifecycle test.
3. **Review existing opt-in SBI TER operation.** Independently approve the exact SBI/AMFI sources and
   identity eligibility, then plan a small, budgeted authorized acquisition. Non-SBI TER remains
   unavailable. Setting the flag is an operational/acquisition authorization decision, not an offline fix.
4. **Establish missing source contracts.** AUM/TE/TD require reviewed issuer documents with exact
   ISIN/scheme identity and effective dates. Entry also needs eligible NAV and quote-book evidence.
   For spread, specify the financial formula/unit/version and require positive finite, non-crossed
   quotes from one verified snapshot/session; retain parent evidence IDs and actual authority.
   Do not select a denominator implicitly, treat Yahoo `regularMarketTime` as book time, or relax
   same-provider NSE entry alignment. A pure helper cannot make the absent producer authoritative.
5. **Target history recovery independently.** Use existing read-only discovery and canonical eligibility
   for at most five selected technical failures, compute real persisted gaps and preserve existing bars.
   Persist bounded stable failure subtype/range diagnostics so future errors can be classified better.
   Any provider probe or recovery apply requires a separately reviewed execution plan/budgets;
   discovery is not authorization. NV20 stays excluded while the quote-type conflict is unresolved.
6. **Separate private HOLD/SELL design.** Define position-aware hold/exit requirements and a private
   assessment API using authenticated holdings plus global evidence. Do not extend global research
   recommendations by renaming WATCH/AVOID, or expose private inputs on shared ETF signals.

No scoring, risk or entry threshold changes are proposed. No migration is established as necessary
for steps 1-5; existing append-only fact/attempt, provenance, checkpoint and bar interfaces should be reused.

## Tests and acceptance criteria

Executed without code changes, provider access or database connections:

```text
Python 3.12:
python -B -m pytest tests/test_etf_product_evidence_quality.py tests/test_etf_metrics.py \
  -k 'not serialization' -q --disable-warnings --tb=short -p no:cacheprovider
36 passed; 0 failed; 1 deselected.

Frontend:
node --test tests/etf-radar-model.test.mjs tests/portfolio-radar-signal.test.mjs
58 passed; 0 failed; 0 skipped.
```

Python network and SQLite/PostgreSQL connection functions were blocked for the executed pure tests;
the deselected case invokes a synthetic cycle serializer and was intentionally omitted. Node used
the existing installed TypeScript/React dependencies via an in-memory module resolver, with fetch
blocked. Nothing was installed and no package lockfiles were changed.

Required focused tests when implementing the plan (not executed in this diagnosis):

* `test_etf_document_trust.py::test_approved_document_can_extract_all_four_metrics_in_one_pass`,
  `::test_verified_official_tracking_evidence_is_persisted`,
  `::test_tracking_without_unambiguous_valid_report_date_is_rejected`,
  `::test_tracking_does_not_borrow_aum_ter_shared_date`.
* `test_etf_full_universe_document_acquisition.py::test_opt_in_approved_document_fact_reaches_final_published_score`;
  extend it to invoke the actual four-metric pipeline rather than an injected direct TER writer.
* `test_etf_sbi_ter_cycle.py::test_cycle_persists_only_exact_verified_sbi_ter_and_marks_the_rest_unavailable`,
  `::test_source_failures_are_bounded_and_persist_nothing`,
  `::test_canonical_exact_isin_gate_is_enforced_in_the_running_cycle`.
* `test_etf_history_identity_classification.py::test_stable_provider_error_remains_a_technical_failure`,
  `::test_verified_etf_rejects_explicit_conflict_before_persistence`,
  `test_etf_history_discovery.py` read-only/no-provider/idempotency tests, and
  `test_etf_history_recovery_diagnostics.py` bounded/sanitized failure tests.
* `test_etf_portfolio_integration.py::test_private_fields_never_appear_in_global_signal`,
  `::test_same_etf_held_by_multiple_users_reuses_identical_global_row`.
* `frontend/tests/radar-business-readiness.test.mjs` transport/authorization/invalid-contract and
  initialization-outcome cases, with the actual reproduced UI response added as a sanitized fixture.

Acceptance must demonstrate: all five valid metric values survive real parser-to-store-to-publication
and API/frontend projection; missing/stale/zero/invalid remain distinct; incorrect identity/unit/date/
provider/venue/snapshot is rejected; a same-session positive spread retains real parent provenance;
no failed validation or ownership loss persists evidence; no source failure is called historical
absence; reruns are idempotent; and high preliminary scores never become actionable when entry
evidence is incomplete. HOLD/SELL additionally requires private position context and independently
specified policy. No live acceptance is claimed by these offline tests.

## Diagnostic incident and operational safety

One read-only query attempted multiple JSONB conversions of the published cycle payload. At
2026-11-09 21:04:26 UTC the PostgreSQL container was OOM-killed and restarted once; its memory
limit is 512 MiB. The exec returned 137. The query was abandoned; no reset, rollout, tuning or data
repair was performed. Subsequent diagnostics used small checkpoint/column aggregates and completed.
The stored payload is 13,031,900 raw bytes / 3,579,894 stored bytes. PostgreSQL's official
[`textoctetlen` implementation](https://github.com/postgres/postgres/blob/master/src/backend/utils/adt/varlena.c)
reads the raw length without detoasting; that bounded size check was
used instead of parsing the payload again. A 13 MB response is a potential API/UI efficiency concern,
but this incident does not establish that ordinary application reads cause the same OOM.

There were no SQL writes/migrations, provider requests, new live ETF runs, scheduler activation,
redeployments, registry/baseline updates, commits or pushes. The diagnostic-induced PostgreSQL
restart is an actual runtime impact and must not be hidden by a blanket “cluster unchanged” claim.
The approved v11 baseline and all prior audit/promotion artifacts were left untouched.
