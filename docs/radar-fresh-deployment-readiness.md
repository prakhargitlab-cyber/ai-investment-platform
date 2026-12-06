# Fresh LOCAL Radar readiness

Business readiness is separate from Kubernetes readiness and from research evidence completeness.
`READY` means an authenticated, authorized manual research request can be admitted with its reference
universe and storage available. It is not a buy recommendation or a promise that external market-data
providers will satisfy every acquisition request.

## Root causes

* `CanonicalIdentityBootstrap.tick()` initializes NSE equities and their mapping jobs, not the
  official ETF list. No fresh-deployment workflow called the existing explicit ETF synchronization.
* `NseEtfUniverseBootstrapService.bootstrapMissingEtfs()` deliberately skips every existing ISIN.
  Therefore an ETF previously imported as EQUITY needs authoritative reclassification, not another
  missing-only apply. The original `POST .../nse-etf/apply` contract remains unchanged.
* The research manual-submit routes admitted a new cycle before canonical universe discovery.
  An enabled flag and a healthy worker could therefore accept a doomed empty-universe cycle.
* `Start-Platform` checked rollouts and HTTP reachability and printed a ready banner without
  verifying either Radar's canonical prerequisites. Neither Radar page read business readiness.

## Initialization and readiness contracts

`GET /api/v1/market-universe/india/radars/readiness` is authenticated and database-only. It returns
separate `equity` and `etf` states with `status`, `canonical_count`, and structured diagnostic `codes`.
The `etf_initialization_allowed` field separately proves general canonical import prerequisites;
it is not permission to run research. Equity execution also waits for initial ETF classification,
because the general master can contain ETF ISINs labeled as equities. This distinction lets LOCAL
initialization proceed without declaring Equity executable prematurely. After classification is
proved, a later ETF-source outage does not block Equity if the prior validated ETF snapshot still
matches persisted identities.
States are `INITIALIZING`, `READY`, `BLOCKED`, or `FAILED`. No official source, market provider,
reference refresh, user provisioning or research submission runs from this GET.

`POST /api/v1/market-universe/india/nse-etf/initialize` requires ADMIN. It is an explicit bounded
reference initialization, not a research run. It uses the official NSE ETF list plus official security
master conflict checks, the existing creation workflow, and a restricted authoritative ETF
reclassification path. It preserves instrument UUID/ISIN, only corrects exact validated ETF
identities, and leaves unrelated equities alone. A missing/unavailable source or identity conflict
does not authorize a partial universe as ready. A shared database lease fences the scheduled
canonical bootstrap and explicit initialization; busy admission returns 409.

Portfolio migration `V22__radar_initialization_state.sql` adds workflow metadata, not another
instrument registry. A successful initialization records a source-identity snapshot fingerprint and
expected count. Subsequent database-only checks validate canonical identities/mappings against
that completed snapshot, including after restart. A populated but unproven or changed universe is
blocked until the explicit workflow establishes its validity. Existing instrument/provider tables
remain authoritative. The migration must be applied by the existing Portfolio Flyway startup flow;
it was not applied to the running cluster during implementation.

`GET /api/v1/research/radars/readiness` combines that canonical contract with live/non-demo
configuration, existing manual permissions, research storage/schema, NSE session-calendar
configuration and active-cycle admission. It returns `radars.EQUITY` and `radars.ETF`, each with
`status`, `can_submit`, `canonical_count` (null when unavailable), and diagnostic `codes`.
Fresh full-universe submissions fail before new cycle/job creation or queueing with HTTP 409,
`detail.code=RADAR_NOT_READY` and the relevant readiness record. Existing active-cycle,
worker ownership, recovery, cancellation and research evidence gates remain authoritative.

Neither health probes nor LOCAL startup submit a full Radar cycle. ETF bounded execution and full-universe
authorization retain their existing separate controls. LOCAL keeps recovery paused, scheduler
disabled, and all three existing manual execution permissions enabled. Base/production policy is
unchanged; no automatic production reference initialization is introduced.

## LOCAL workflow and retry

After an explicitly requested `platform.ps1 up`, the workflow waits for deployment/migration
readiness and gateway reachability, provisions/checks the existing first-ADMIN workflow, and then
verifies Radar prerequisites. A freshly created ADMIN session authorizes reference initialization
in memory. On subsequent invocations, supply an ADMIN session or log in at the secure prompt.
Tokens are not written to a file or printed. Run from the repository containing the reviewed fix:

```powershell
# Readiness only; uses an ADMIN login prompt, never initializes references or runs research.
.\platform.ps1 radar-readiness

# Explicitly initialize/retry reference prerequisites without reinstalling or running research.
.\platform.ps1 radar-initialize

# Optional existing session, entered securely (never a literal token in shell history).
$radarToken = Read-Host 'ADMIN bearer token' -AsSecureString
.\platform.ps1 radar-initialize -RadarAdminToken $radarToken
Remove-Variable radarToken
```

The LOCAL HTTP helper only accepts a loopback gateway URL and fixed readiness/initialization paths.
Polling is bounded by 120 iterations and a ten-minute elapsed deadline; an in-flight HTTP call has
its own 180-second timeout. A busy lease may be polled/re-admitted, but an actual initialization
failure is not automatically retried. Repeat `radar-initialize` only after reviewing/fixing its
diagnostics. A repeated deployment with a valid completed snapshot makes no official-source calls.
Failure leaves infrastructure running, prints actionable diagnostic codes and exits without a
business-ready banner. It does not submit research as a recovery action.

Each Radar page disables Run until the readiness contract permits admission, exposes explicit
readiness retry and diagnostic codes, and preserves published results. ADMINs can explicitly confirm
ETF reference initialization from the panel. Mounting a page never invokes initialization.

## Manual acceptance after release approval

No full fresh installation or live research was performed for this change. After reviewing the
commit and normal deployment/migration diff:

1. Use the existing supported LOCAL deployment procedure; do not delete volumes or reset data.
2. Log in as ADMIN and run `radar-readiness`. Require both states `READY`, positive canonical counts,
   `can_submit=true`, and no blocking codes. Check that no research cycle was created by startup.
3. Open each Radar page. Confirm the Run control agrees with readiness. On a disposable fresh
   installation, an unavailable official source must leave initialization failed/blocked, not ready.
4. Explicitly start one ETF full-universe cycle as ADMIN. Observe it passing Universe Discovery and
   canonical validation. Do not substitute completion of an offline test for this runtime check.
5. Separately verify an administrator-triggered Equity run. Respect existing single-cycle controls.
6. Re-run `radar-initialize` with a populated valid universe and verify no identity duplication or
   unrelated asset-type changes. Initialization does not recalculate or publish research.

## Rollback and limitations

Use the existing reviewed image/deployment rollback workflow; do not reset PostgreSQL, delete
canonical instruments, undo validated ETF classification, or delete initialization metadata as a
rollback shortcut. Do not drop the additive workflow table or edit Flyway history; verify the older
image's Flyway compatibility on a disposable copy before an approved rollback. Follow the existing
backup policy before an approved live initialization.

Official source availability is only established during explicit initialization, not continuously
polled by readiness. Subsequent listing changes require an explicit refresh/review; no scheduler
fetches the ETF list. Readiness does not guarantee future Yahoo/NSE/search availability, complete
market evidence, ranking publication, or entry eligibility. Those existing research checks remain
separate and fail closed.

## Implementation map

* Portfolio: `RadarReadinessController` exposes the two authenticated contracts. `NseEtfUniverseApplyService`
  shares its admission guard with the new initializer; the existing bootstrap supplies validated
  creation and `AuthoritativeAssetTypeReclassificationService` supplies exact existing-row correction.
  `NseEtfInitializationService` validates both complete source snapshots and
  `NseEtfInitializationTransaction` fences and commits canonical changes plus completion together.
  `RadarInitializationStore`, `RadarCanonicalIdentity` and `RadarReadinessService` prove stored readiness.
* `CanonicalIdentityBootstrap` / its store reject partial imports as completion, renew ownership and
  expose lease/import state. Both official bulk CSV parsers now reject malformed identity rows,
  duplicate headers and inconsistent record widths; per-ISIN lookup contracts remain unchanged.
* Research Engine: `app/radar_deployment_readiness.py` composes read-only prerequisites;
  `portfolio_orchestration.py` supplies the authenticated portfolio bridge. `main.py` exposes readiness
  and passes admission checks into the existing `opportunity_worker.py` submission lock. A diagnostic
  typo in `etf_full_universe.py` now correctly says “no active ETFs”.
* Frontend: `radar-business-readiness.tsx` / `radar-readiness.ts` supply the shared panel and validated
  contract. `etf-radar.tsx`, `opportunity-radar.tsx` and minimal styles integrate it without replacing
  published-result layouts. A terminal cycle transition refreshes readiness without a timer.
* Deployment: `platform.ps1`, `scripts/database/RadarDeploymentReadiness.psm1` and the corrected DEV
  values comment connect the explicit authenticated LOCAL initialization and final business gate.
  The five protected execution values themselves did not change. Gateway production routing already
  handles these paths; only gateway routing/authentication tests changed.
* Tests: new Portfolio readiness/controller/initialization/H2 persistence tests, stricter official
  parser and canonical bootstrap fixtures, research readiness/admission/worker regressions, frontend
  readiness/workflow regressions and standalone PowerShell deployment tests. Two embedded JPA test
  configuration classes were made non-component configurations to prevent leakage into full Spring
  context discovery; synthetic bootstrap ISIN check digits were corrected rather than bypassed.

## Offline verification record

Final selections passed with zero remaining failures/skips:

| Selection | Passed |
|---|---:|
| Portfolio Java, including fresh Spring/Flyway H2 startup | 145 unique |
| Gateway routing/authentication | 18 |
| Python readiness, manual execution, worker and selected full-ETF phases | 128 |
| Frontend readiness and both Radar workflows | 120 |
| Helm protected LOCAL execution policy | 32 |
| Standalone PowerShell deployment/readiness cases | 17 |

The Portfolio batch had 143 passes, followed by 27 parser passes after the last parser hardening
(25 overlap). Python ran with outbound socket connections blocked; only Windows asyncio's internal
loopback socket pair was allowed. Official provider responses were mocked, and databases were
disposable SQLite/H2. The final Python selection included authenticated HTTP admission through the
real worker/full ETF orchestrator over seven synthetic instruments, all eight observed phases and
publication. It does not establish live source availability or live installation acceptance.

Frontend TypeScript semantic checking returned zero diagnostics with no emit. Existing installed
frontend dependencies were resolved from the main workspace in memory; nothing was installed there.
Helm DEV lint passed (offline lookup-related informational messages remain part of the existing
credential-preservation helper). Helm templates were parsed by the 32 offline tests without printing
rendered Secrets. `git diff --check` passed.

Reproducible selections, from the relevant working directories with existing dependencies:

```powershell
# Repository root; no network-backed Maven resolution.
$portfolioTests = 'RadarReadinessServiceTest,RadarReadinessControllerTest,NseEtfInitializationServiceTest,NseEtfInitializationPersistenceTest,NseEtfUniverseBootstrapServiceTest,NseEtfUniverseApplyServiceTest,NseEtfSinglePersistenceTest,NseEtfUniverseControllerTest,AuthoritativeAssetTypeReclassificationServiceTest,CanonicalIdentityBootstrapFailureTest,CanonicalIdentityBootstrapTest,OfficialNseEtfSecurityListClientTest,OfficialNseSecurityMasterClientTest'
mvn -o -pl services/portfolio-service -am "-Dtest=$portfolioTests" '-Dsurefire.failIfNoSpecifiedTests=false' test
mvn -o -pl services/api-gateway -am '-Dtest=PortfolioRouteControllerTest' '-Dsurefire.failIfNoSpecifiedTests=false' test
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/database/tests/Test-RadarDeploymentReadiness.ps1
python -m pytest infrastructure/helm/ai-investment-platform/tests/test_research_deployment_safety.py -q -p no:cacheprovider
helm lint infrastructure/helm/ai-investment-platform -f infrastructure/helm/ai-investment-platform/values-dev.yaml

# ai/research-engine, using Python 3.12 and synthetic fixtures only.
python -B -m pytest tests/test_radar_deployment_readiness.py tests/test_etf_manual_execution.py tests/test_equity_manual_local.py tests/test_opportunity_worker.py 'tests/test_etf_full_universe.py::test_complete_fixture_coverage[7]' tests/test_etf_phase_progress.py -q --disable-warnings --tb=short -p no:cacheprovider

# frontend, with dependencies available to Node.
node --test tests/radar-business-readiness.test.mjs tests/etf-radar.test.mjs tests/radar-run-action.test.mjs
```

Earlier verification attempts exposed test-only Spring configuration scanning and an over-strict
Windows socket-blocking harness. Both were corrected before the passing final selections. No remaining
implementation failure is known from these selections. A browser screenshot/full production frontend
build and a live PostgreSQL/NSE fresh-install acceptance run were not performed.
