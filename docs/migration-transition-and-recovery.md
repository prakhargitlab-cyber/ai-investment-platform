# Post-rollout migration check: root cause, fix and recovery decision

Incident: audit tag `review-20261107-211558-30f5022be3a14f05b01ba510ff2ba104`.
All three rollouts succeeded; `POST_ROLLOUT_VERIFICATION` failed with
`MIGRATION_MISMATCH`. Nothing in this change has been run against the cluster.

## 1. Root cause (what is proven and what is inferred)

Proven from source and evidence:

* `deployment_observation.py` compares the Flyway history with the expected
  dictionary by exact equality (`actual != expected_migrations`).
* The expected dictionary came from `Initialize-DeploymentSafety`, which ran
  `pathlib.Path('services/portfolio-service/src/main/resources/db/migration')`
  **relative to the process working directory** (the old line 2277). Build
  contexts, the audit directory and the observer script all use `$ProjectRoot`;
  only this manifest did not.
* The manifest was built once and reused unchanged for the baseline, every quiet
  sample and the post-rollout check (`Gate.Migrations` is assigned in exactly
  one place).
* The checkout `ai-investment-platform` has exactly V1..V21; this worktree has
  V1..V22. Running the same code from each directory gives 21 vs 22 entries
  (reproduced read-only); `V22__radar_initialization_state.sql` computes to
  `1024461911` in this tree, equal to the checksum in the database.
* The running images before the rollout were tagged `dev-20261107-181600`, which
  predates commit `e4d696c` (V22), so before the rollout the database had V1..V21
  and the baseline and all 43 recorded quiet samples passed only because the
  manifest also had 21 entries.
* The new portfolio-service image applied V22 during the rollout, so the final
  observation compared a V1..V21 expectation with a V1..V22 history.

Inferred, not proven: that the shell's working directory during the run was a
checkout without V22 (e.g. `ai-investment-platform`). No artifact records the
working directory. Check read-only: `(Get-PSReadLineOption).HistorySavePath`
and look for the `cd`/`Set-Location` before the `platform.ps1` call. The fix
below does not depend on the answer.

A second, independent defect was hidden by the first: even with a correct
manifest, a deployment that **adds** a migration could never pass, because the
baseline (database at V1..V21) would be compared with a V1..V22 manifest.

## 2. The fix (smallest change that keeps exact verification)

* `Get-DeploymentMigrationManifest -ProjectRoot` (platform.ps1): the manifest is
  built from the project root, passed to Python as `sys.argv[1]`, and validated
  (non-empty, `V<n>__*.sql` names, integer checksums).
* `deployment_observation.py`: new pure `check_migrations`. Default behavior is
  unchanged (exact equality). A transition is allowed only when it is declared:
  - baseline observation passes `"DISCOVER"` and records `migration_pending`;
  - every later observation passes that exact list, so a migration applied early
    (or any other change) is rejected;
  - after the rollouts `Complete-DeploymentSafety` passes `[]`, so every manifest
    script must be applied with the manifest checksum.
  Always rejected: extra, missing-but-undeclared, failed, duplicated, altered or
  NULL-checksum rows, a pending script not newer than every applied one, and an
  empty history (it is not a baseline to measure a transition from).
* `Invoke-InterruptedPromotionRecovery` no longer refuses `portfolio-service`; it
  builds the manifest from `-ProjectRoot` and requires the exact history with
  nothing pending. Research-only recovery is unchanged.
* The research scheduler and recovery pause, fingerprint, isolation and
  rollback-baseline logic are untouched.

## 3. Recovery decision

The existing mechanism fits this scenario once the fix is in: all rollouts done,
final observation failed, images running, isolation active, no promotion
evidence. It did **not** before the fix, because it refused `portfolio-service`.
Preconditions it checks: audit files present; the single saved
`research-bootstrap-isolation` policy (or none); no active Job/CronJob; unrelated
workloads identical to the saved snapshot; each component's deployment UID equals
the saved one, fully rolled out, one ready pod, running image re-verified in the
registry and equal to the pod imageID; research scheduler disabled and recovery
paused; Helm release settled; durable-state fingerprint equal to the last quiet
sample; and now the exact V1..V22 Flyway history.

Without `-AuthorizeRecovery` it only reads and previews. With it, it deletes the
isolation policy and writes
`rollback-baseline-candidate-<tag>.json`; it never approves or changes the
rollback baseline. That step needs your explicit authorization after review.

The recovered evidence is promotion evidence, not an approved baseline; baseline
v11 stays untouched.

## 4. Next read-only command (after the tests pass)

    .\platform.ps1 recover-interrupted-promotion `
        -RecoveryTag review-20261107-211558-30f5022be3a14f05b01ba510ff2ba104 `
        -RecoveryComponent research-engine,portfolio-service,frontend

(no `-AuthorizeRecovery`): `kubectl get`/`exec` of a read-only SQL observer
(`default_transaction_read_only=on`), registry reads, and a local Python run. It
writes nothing.
