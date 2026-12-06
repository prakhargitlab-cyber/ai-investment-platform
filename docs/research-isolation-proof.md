# Research ingress isolation proof under kube-router reconciliation

Status: implemented and unit-tested with mocks only. Nothing here has been run
against the live cluster. The live recovery in section 5 needs your explicit,
separate authorization.

## 1. What failed and what is (and is not) proven

A protected deploy failed in `FINAL_ARTIFACT_AND_PATCH_REVIEW` with
`exit=1 refused=True counter=4->1`. The probe itself was refused; only the
counter comparison rejected it.

The old proof read `iptables-save` to find the Pod chain, then ran a *second*
command (`iptables -L <chain> -v -x`) for the counter, once before and once
after the probe. Three separate firewall reads could straddle a kube-router
reconciliation.

kube-router derives per-policy chain names as
`KUBE-NWPLCY-` + base32(sha256(namespace + policy name + **version** + ipFamily))[:16]
(confirmed in `pkg/controllers/netpol/policy.go`). A new sync version therefore
produces new chain names and fresh counters. That matches what you observed
(both the Pod chain and the policy chain renamed, current counter 0).

Not proven: *why* a sync ran when it did, and that the Pod chain name is
derived the same way (its definition was not in the code I could read; the
observation is consistent with it). The fix does not depend on either point.
The `4->1` result is consistent with the probe having been rejected by the
**new** chain (one packet) after a reconciliation, but the old code could not
tell that apart from a counter reset, which is the point.

## 2. How the corrected proof works

1. **One atomic snapshot per read.** `Get-DeploymentResearchEnforcementState`
   runs a single `iptables-save -c -t filter`. Rule text, chain names and
   packet counters come from the same kernel read, so a counter is always bound
   to the chain it was read from. The separate `iptables -L` read is gone.
2. **Rule-instance fingerprint.** SHA-256 over node, Pod chain, policy chain and
   the text of every rule in both chains (counters excluded). The existing
   checks stay: Pod UID/IP/node, exactly one routing chain for the Pod IP,
   exactly one jump to the `research-bootstrap-isolation` chain, exactly one
   `REJECT --reject-with icmp-port-unreachable` rule, chains declared.
3. **Comparison only inside one instance.** `Compare-DeploymentRejectEnforcement`
   returns `IdentityChanged` if node, chains or fingerprint differ, and only
   then looks at counters: decreased, unchanged, or increased. A higher number
   from a different rule instance never counts.
4. **Accept only with all of:** probe exit code 1, `Connection refused`, stable
   rule instance before/after, counter strictly increased, and the NetworkPolicy
   (name, UID, resourceVersion, empty ingress, `Ingress` policy type, pod
   selector) unchanged and re-verified before and after.
5. **Bounded retry, never combined.** If the probe was refused but the rule
   instance changed, that attempt is discarded and re-run from a fresh,
   fully re-verified start (pod identity, policy identity, new "before"
   snapshot). Up to 3 attempts, with a 3-second pause between them. Evidence
   from different attempts is never merged; each attempt must succeed on its own.
6. **Fail closed** on: non-refusal (timeout, generic exit 1, other exit codes),
   unchanged or decreased counter inside one instance, REJECT rule / policy
   jump / routing chain disappearing, ambiguous chains, pod replacement,
   policy UID change (pinned on the gate at first sight), policy
   modification during the probe, or attempts exhausted.

Residual limit, stated plainly: the counter belongs to a generic kube-router
REJECT rule for the Pod, so an increase shows the rule rejected something, and
together with the caller's own `Connection refused` it is strong but not
packet-level proof that *this* connection hit it. If a rule were recreated with
an identical name and identical rule text, a reset is only detectable if the
counter decreases. kube-router renames chains on each sync, so this is not
expected.

`Get-VerifiedResearchRejectCounter` is kept only for compatibility and is no
longer used by the proof.

## 3. Tests (deterministic, no cluster)

`scripts/database/tests/IsolationRejectProof.Tests.ps1` (script-style, as
before) covers: stable counter, decreasing counter, chain replacement (the
`4->1` case) with retry, evidence from different attempts not combined, same
names with different rule text, continuous replacement failing after 3
attempts, non-refused probe never retried, rule/jump disappearance, pod
replacement, stale policy UID, policy modified during the probe, policy drift,
and success with corroboration. `DeploymentSafety.Tests.ps1` was updated for
the new seam (the mocks now replace `Get-DeploymentResearchEnforcementState`
and `Get-DeploymentIsolationPolicyIdentity`).

## 4. What `-ResumeAuditTag` does (code-verified)

* Artifact-only: for each component it calls `Get-VerifiedRegistryImage name tag`
  (registry manifests, config and blobs re-verified) and `continue`s. With
  `-ResumeAuditTag` the script runs **no Maven packaging, no `docker build`, no
  image tagging and no `docker push`**; the Java `JAVA_PACKAGE` phase and
  `Assert-BuildPrerequisites` are skipped. `-NoCache`, `-DryRun`, `-Profile`
  and `-RecoverInterruptedCycleId` are rejected with it.
* `Assert-ResumeAudit` requires the saved audit directory
  (`.tmp/<tag>/original-deployments.json`, `original-workloads.json`,
  `isolation.json`, `observations.jsonl`) and `.tmp/rollback-<tag>.json`; the
  component set must match the audited set exactly; live deployments must have
  the same UID, resourceVersion and spec as saved; the isolation policy must
  match the saved one; no active Job/CronJob; the fresh PostgreSQL fingerprint
  must equal the last fingerprint recorded in the interrupted attempt.
* It re-runs the isolation probes (now with the corrected proof), the **full
  600 s quiet period**, final image/rollback re-verification and patch
  construction before any rollout.
* **Immutable patch artifacts.** The interrupted attempt's
  `.tmp/<component>-<tag>.patch.json` files are never opened for writing, copied,
  moved or removed by a resume. Each resumed patch is written to a new path
  `.tmp/<component>-<tag>.resume-<UTC>-<random>.patch.json` chosen by
  `New-DeploymentPatchPath`, which fails closed if that path already exists
  (and validates component, tag and suffix). The rollout runs
  `kubectl patch --patch-file <that exact new path>`. A failure at any point
  (collision, verification, quiet period, rollout) leaves the original files
  byte-for-byte unchanged; a half-finished attempt can leave only its own new
  `*.resume-*` file, which a later resume does not reuse. Non-resume runs also
  refuse to overwrite an existing patch file.
* `rollback-<tag>.json`, `isolation.json` and the old observations are not
  rewritten; new observations are appended to `observations.jsonl`.
* Unchanged requirements: explicit `-AcceptBootstrapRisk -ConfirmCallerFreeze`,
  the full 600 s quiet period, final rollback-image re-verification (verified
  rollback provenance) and the corrected isolation proof before any rollout.

## 5. Recovery runbook (do not start without explicit authorization)

Authorization needed from you, in writing in chat, before step 3: that the
interrupted attempt `review-20261107-211558-30f5022be3a14f05b01ba510ff2ba104`
may be resumed with the same component set, that the NetworkPolicy stays in
place until the resumed run finishes, and that rollout (a real deployment) is
approved. Research stays paused; do not approve rollback baseline v11. No Maven, Docker build or push happens during the resume, so Maven/Docker need not be run.

**Step 1 – Non-mutating preflight (PowerShell, read-only).**

    $tag='review-20261107-211558-30f5022be3a14f05b01ba510ff2ba104'
    # record hashes of the evidence before anything runs
    Get-ChildItem .tmp -Filter "*$tag*" -Recurse | Get-FileHash | Format-Table Path,Hash
    foreach($f in 'original-deployments.json','original-workloads.json','isolation.json','observations.jsonl'){ Test-Path ".tmp/$tag/$f" }
    Test-Path ".tmp/rollback-$tag.json"
    kubectl --context k3d-ai-investment-dev -n ai-investment get networkpolicy research-bootstrap-isolation -o json
    kubectl --context k3d-ai-investment-dev -n ai-investment get pods -o wide
    kubectl --context k3d-ai-investment-dev -n ai-investment get deploy -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.metadata.resourceVersion}{" "}{.spec.template.spec.containers[0].image}{"\n"}{end}'

Check: exactly one policy named `research-bootstrap-isolation` with no ingress
rules; one Research Pod, `Running`; deployment resourceVersions and images equal
those in `.tmp/<tag>/original-deployments.json` and `rollback-<tag>.json`;
the three published images still resolve in the registry; research recovery
pause and scheduler flags unchanged.

**Step 2 – Read-only firewall check** (informational; the script re-verifies):

    docker exec k3d-ai-investment-dev-server-0 iptables-save -c -t filter | findstr "<research pod IP>"

(use the node the Pod runs on). Expect one `KUBE-POD-FW-*` chain and one
`REJECT` rule; chain names may differ from before, which is expected.

**Step 3 – Authorized resume** (mutating; only after approval and a clean
step 1):

    .\platform.ps1 deploy -Component <exactly the audited components> `
        -AcceptBootstrapRisk -ConfirmCallerFreeze -ResumeAuditTag $tag

**Step 4 – Verify.** Hashes of the original `.tmp` evidence files unchanged
(`rollback-<tag>.json`, `isolation.json`, the original
`<component>-<tag>.patch.json` files, the first observations). The applied
patches are the new `<component>-<tag>.resume-*.patch.json` files.

If any gate fails, the policy stays in place and nothing is rolled back
automatically; stop and report the message.

## 6. Failure messages

| Message | Meaning |
| --- | --- |
| `verdict=IdentityChanged ... attempt=3/3` | rules were replaced on every attempt; investigate kube-router churn |
| `verdict=CounterUnchanged` / `CounterDecreased` | refused but no trustworthy enforcement evidence |
| `Isolation policy identity changed (policy replaced)` | the reviewed policy UID changed during the run |
| `Research isolation policy changed during REJECT proof` | policy modified mid-probe |
| `Research firewall routing chain absent/ambiguous`, `Isolation policy firewall jump missing`, `Expected kube-router reject rule absent` | enforcement not present / not unambiguous |
