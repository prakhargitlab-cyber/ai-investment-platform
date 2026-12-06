# Fresh-install image provenance and the rollback baseline

Status: implemented, **not yet verified** - the Pester suites in section 8 must
pass on a Windows machine, and the live procedure in section 7 must be run by
an operator, before this is relied on.

## 1. The problem

`platform.ps1 up` builds the four application images and **imports them
directly into k3d** (`k3d image import`), tagging them
`localhost:5001/ai-investment/<component>:dev-<timestamp>`. It never pushes
them to the local registry and records no digests. The protected component
deployment (`deploy`, `Deploy-VerifiedRadarComponentsCore`) establishes the
identity of what is *running* **only through the registry**:

1. every approved rollback-baseline digest is resolved with
   `Get-VerifiedRegistryImage`;
2. the running image reference is resolved the same way;
3. the running image must equal the baseline image or the latest durable
   promotion evidence (itself re-resolved in the registry).

After a fresh `up`, the registry answers `GET /v2/` with HTTP 200 but returns
HTTP 404 for the running tags and for the historical baseline manifests
(approved baseline v11 points at manifests from an earlier installation). Step 1
therefore throws before any other evidence is considered, and a protected
deployment cannot start - correctly failing closed, but with no supported way to
establish new provenance.

## 2. Four different identities (never interchangeable)

| Identity | Where it comes from | Meaning |
| --- | --- | --- |
| Docker image `.Id` | `docker image inspect` | Classic store: the **config** digest. containerd store: the manifest/index digest. Local to the Docker daemon. |
| Pod `status.containerStatuses[].imageID` | kubelet/containerd | The digest containerd recorded for the image it ran: config, manifest or index digest depending on how the image was imported. |
| Registry manifest digest | `Docker-Content-Digest` of `/v2/.../manifests/<ref>`, re-hashed locally | The only pinnable identity: `ai-investment-registry:5000/ai-investment/<c>@sha256:<root>`. |
| Approved rollback-baseline entry | `scripts/database/rollback-baseline/` (versioned, explicitly approved) | A **trust anchor and a recovery target**, not a statement about what is running. |

Equality between any two of these is *established* (by the checks below), never
assumed. `Assert-VerifiedPodImage` accepts a pod digest only if it is the root,
a platform-selected child manifest or the config digest of the **verified**
registry graph; layer digests are not identities.

## 3. What was added

| File | Change |
| --- | --- |
| `scripts/database/fresh-install-provenance.ps1` | New. 404 classification, workload snapshots, re-verification, `record-fresh-image-provenance`. |
| `platform.ps1` | New command `record-fresh-image-provenance`, switches `-PublishFreshImages` and `-AuthorizeFreshImagePublication`; `Deploy-VerifiedRadarComponentsCore` now resolves baselines through `Resolve-RollbackBaselineRegistryImage`. |
| `scripts/database/tests/FreshInstallProvenance.Tests.ps1` | New. Unit and contract tests. |
| `scripts/database/tests/VerifiedDeployment.Tests.ps1` | Harness extended; new "fresh `up` followed by protected deployment" cases. Existing tests unchanged in intent. |

Not changed: `rollback-baseline.ps1`, `Approve-RollbackBaseline`,
`Write-AdvancedRollbackBaseline`, `Approve-RollbackBaselineReconciliation`, the
approved baseline files, `Get-VerifiedRegistryImage`.

## 4. How the protected deployment now decides

For every container it is about to trust (main container, and for
`research-engine` the `wait-for-research-migrations` init container, each with
its own baseline entry):

| Approved-baseline manifest | Result |
| --- | --- |
| Malformed or missing digest | **Fail** (unchanged) |
| Registry request fails with anything other than HTTP 404 (5xx, 401, timeout, refused, redirect, unhealthy `/v2/`) | **Fail** |
| Exists, graph verification fails (digest mismatch, missing blob, ...) | **Fail** (unchanged) |
| Exists, running image equals it | Trusted (unchanged) |
| Exists, running image differs | Promotion evidence, else **fail** (unchanged). Fresh-install provenance is *not* consulted. |
| **HTTP 404 (unavailable)** | Running image must be proven by section 5, otherwise **fail before any mutation** |

For the unavailable case the running image is accepted only if one of these
holds, re-verified **now**:

1. a fresh-install provenance record for this exact container re-verifies
   (section 5); or
2. the latest durable promotion evidence names the running image **and** a
   complete, unbroken promotion chain leads back to a fresh-install record of
   the *same Deployment object* (section 5a), **and** the running container is
   referenced by digest (never a tag) and every live Pod runs a digest inside
   that image's verified registry graph. For the init container this route also
   requires the very same image as the main container. This keeps the second
   and later protected deployments possible, because after the first promotion
   the running image is no longer the one `up` imported. It goes slightly
   beyond "fresh-install provenance proves the exact running image"; remove it
   by deleting the `PromotionImage` branch of `Resolve-UnavailableBaselineTrust`.

The unavailable baseline image is **never** used as a rollback target. The
rollback reference file written before mutation (`rollback-<tag>.json`) holds
only the verified running images, and the deployment prints a warning naming the
unavailable baseline entry as *not* an executable rollback target.
`Get-RollbackBaselineAvailability` reports the same per component.

## 5. The provenance record and what makes it trustworthy

`.tmp/fresh-install-provenance-<utc>.json` contains the Deployment UID, the
image reference each container used, the verified registry image, the verified
graph digests, and every Pod's name, UID, image and runtime `imageID`.

**The file is not trusted.** It has no checksum or signature on purpose - a
self-hashed file proves nothing about who wrote it. It is a pointer; on every
use `Get-VerifiedFreshInstallProvenance` re-derives every claim:

- the recorded image is in the expected repository for that component, in
  `ai-investment-registry:5000/ai-investment/<component>@sha256:...` form;
- the live Deployment has the **same UID** (a recreated Deployment, i.e. a
  different installation, invalidates it);
- the live Deployment still references the **same image string** (a changed
  tag fails closed);
- that reference resolves through a fully verified registry graph (manifests
  re-hashed, blobs present, config blob verified, linux/amd64) to the image
  Core already established as running;
- the tag still resolves to the same root digest when resolved by digest;
- **every** live, non-terminating Pod reports a runtime digest inside that
  verified graph;
- the Deployment is settled (replicas = ready = observed generation).

Any exception during this verification means "no evidence".

### 5a. Promotion chain (second and later deployments)

Each successful protected deployment leaves two files for its tag `T`:
`rollback-<T>.json` (written before the first mutation: the verified image that
was running *before*) and `rollback-baseline-candidate-<T>.json` (written after
verification: the image promoted). `Test-FreshInstallPromotionChain` walks:

    fresh-install record (image A, Deployment UID u)
      <- T1: rollback A -> candidate B
      <- T2: rollback B -> candidate C   (= running image)

Trust is established only if **every** link holds:

- each link has both files, a plain tag (no path characters), schemaVersion 1,
  a candidate whose `tag` equals its file name, and digest-pinned images in the
  expected component repository;
- each link's promoted image equals the next link's expected image, and each
  rollback image equals the predecessor's promoted image (a mismatch, a missing
  file or *two* candidates producing the same predecessor image is a failure);
- timestamps never increase going back; no tag is visited twice (cycles fail);
  the walk is bounded (32 links);
- every image in the chain currently re-verifies in the registry;
- the walk ends at a fresh-install record with the live Deployment's UID whose
  image equals the first link's predecessor and which was recorded no later
  than that link.

Any missing, malformed or mismatching intermediate evidence yields "no trust".

**Revocation.** Trust is recomputed on every deployment, so it is revoked by
any of: deleting or moving the fresh-install record or any `rollback-*` /
`rollback-baseline-candidate-*` file in the chain; removing or altering any
chain image in the registry; recreating the Deployment (new UID, i.e. a new
installation); or changing the running image. There is no cached verdict.
To revoke deliberately, move the fresh-install record out of `.tmp`.

**Limits.** The chain proves internal consistency plus that the image running
*now* is exactly what the registry holds and the pods run. It cannot prove
authenticity against someone who can write both `.tmp` and the registry; that
is the same assumption as for the approved baseline files.

### Assumptions (read these)

- The local registry (`localhost:5001`, plain HTTP) and the k3d API server
  (context `k3d-ai-investment-dev`) are trusted to answer truthfully, as they
  are for the existing deployment path. An attacker who controls the registry
  *and* the cluster is out of scope.
- The record proves **"the registry now holds exactly the content this cluster
  is running"**. It does *not* prove how or from which source the image was
  built, and it is not equivalent to a baseline approval.
- The registry does not enforce tag immutability. The tooling never pushes over
  an existing tag (it re-probes immediately before pushing), but a concurrent
  writer could still race it. A moved tag is caught by the re-verification
  above, because the pods' runtime digests must be inside the graph the tag
  resolves to.
- `.tmp` is writable by the operator. Editing or forging a record cannot create
  trust, only a record that re-verifies against live state is used. Deleting
  records only removes evidence.
- Evidence directories hold no secrets; records contain image references,
  UIDs and digests only.

## 6. Publication

`record-fresh-image-provenance` is read-only against the cluster and registry
unless **both** `-PublishFreshImages` and `-AuthorizeFreshImagePublication` are
given (either alone is refused). Publication:

- applies only to images whose tag is **absent** from the registry (HTTP 404);
  an existing tag is verified, never pushed over;
- requires a tag reference (a digest-pinned image has nothing local to push);
- requires `docker image inspect` of `localhost:5001/ai-investment/<c>:<tag>`
  to report an ID. If that ID already equals the digest the running Pod reports,
  the existing tag is pushed directly. Otherwise (the two are different
  encodings: config digest vs manifest vs containerd-synthesised digest, which
  is the normal case for a k3d-imported image) **nothing is assumed**: the image
  is first pushed under an inert staging tag
  `fresh-provenance-staging-<tag>` (a local `docker tag` plus `docker push`; the
  staging tag must not exist and is never reused), the staged content's
  verified registry graph must contain the running Pods' digests, and only then
  is the final existing tag pushed. If the proof fails the final tag is never
  created and the error names the inert staging tag left in the registry
  (registry content is additive; remove it only with your registry tooling).
  If the Pods' digest is not part of what Docker can push at all (for example
  containerd synthesised its own manifest on import), the proof cannot succeed
  and publication stays blocked by design - see the failure table;
- runs only `docker image inspect`, `docker tag` (staging path only) and
  `docker push`; no `rm`, `rmi`, `build`, `prune`, force flag or retag of an
  existing name;
- is followed by full graph verification, a Pod-versus-graph check, and a
  second Deployment/Pod snapshot that must be **identical** to the one taken
  before publication (UID, generation, image strings, Pod UIDs, runtime
  imageIDs, restart counts). Only then is a record written.

If the post-push check fails, nothing is recorded; the pushed tag remains in the
registry (registry content is additive) and the error says so.

Never done by this feature: approving or rewriting the rollback baseline,
writing promotion evidence, reconciling, patching, scaling, restarting or
deleting any workload, touching PostgreSQL, or deleting registry content.

## 7. Recovery runbook (after a fresh `platform.ps1 up`)

Symptom: `deploy` stops with `Manifest unavailable` / HTTP 404 for the running
tag, or with "not in the registry (HTTP 404) ... Provenance is unestablished".

Run from the repository root, local k3d only.

1. **Look first (read-only).**
   ```powershell
   kubectl --context k3d-ai-investment-dev -n ai-investment get deploy,pods -o wide
   kubectl --context k3d-ai-investment-dev -n ai-investment get deploy -o jsonpath="{range .items[*]}{.metadata.name}{' '}{.spec.template.spec.containers[0].image}{'\n'}{end}"
   curl.exe -s -o NUL -w "%{http_code}`n" http://localhost:5001/v2/
   ```
   Confirm: all four Deployments are Ready, the images are the `dev-<timestamp>`
   tags you installed, and the registry API answers 200.
2. **Verify only** (publishes nothing; fails and lists what is missing):
   ```powershell
   .\platform.ps1 record-fresh-image-provenance -NoBrowser
   ```
   If every image is already in the registry this records the provenance file
   and you can go to step 4.
3. **Publish and record**, after reviewing the list printed by step 2:
   ```powershell
   .\platform.ps1 record-fresh-image-provenance -PublishFreshImages -AuthorizeFreshImagePublication -NoBrowser
   ```
   Add `-Component api-gateway,frontend` to limit scope. Expect a path under
   `.tmp\fresh-install-provenance-*.json` and the message that the baseline was
   not changed.
4. **Dry-run the protected deployment** (artifact preflight only; no build,
   push or patch):
   ```powershell
   .\platform.ps1 deploy -Component research-engine -DryRun -NoBrowser
   ```
   A warning stating the approved baseline image is *not an executable
   rollback target* and that the running image is established by
   `fresh-install-provenance` is expected.
5. **Deploy** with the usual explicit acknowledgements (see
   `docs/release/nse-etf-closure-approval.md` for the full invocation).
6. **Baseline (optional, separate, explicit).** The baseline stays at v11.
   Advancing it uses the existing, unchanged workflow against the promotion
   evidence the successful deployment wrote:
   `.\platform.ps1 approve-rollback-baseline -RollbackBaselineCandidatePath .tmp\rollback-baseline-candidate-<tag>.json -AuthorizeRollbackBaselineApproval`.
   A provenance record is rejected by that command.

### Failure modes

| Message / behaviour | Meaning | Action |
| --- | --- | --- |
| `Registry API health check failed` / `returned HTTP n` | Registry down or wrong endpoint. A 404 is never interpreted. | Fix the registry; re-run. |
| `Unexpected registry failure probing ... (HTTP status: 500)` | Non-404 error. | Investigate the registry. Never tolerated. |
| `not in the registry: ... Nothing was changed` | Tags are only in k3d. | Review, then step 3. |
| `could not be shown to be what is running ... final tag ... was NOT created` | The running Pods' digest is not in the registry graph of the local image's pushed content (image rebuilt since `up`, or containerd recorded a digest Docker cannot produce). | Do **not** force it. Capture the read-only diagnostics in section 9 and review; an inert staging tag was left. |
| `Staging tag ... already exists` | A previous staged attempt left its tag. | Remove it with your registry tooling after review, or investigate; it is never reused. |
| `appeared in the registry; refusing to push over it` | Someone pushed the tag meanwhile. | Re-run step 2; it will verify instead of publishing. |
| `Registry graph does not prove ... Nothing was recorded` | Registry content differs from what runs. | Treat as an integrity incident; do not deploy. |
| `Workload ... changed during provenance recording` | Pods/Deployment moved during the run. | Wait until stable; re-run. |
| `... Provenance is unestablished` in `deploy` | No record re-verifies for the running image (record missing, Deployment recreated, tag changed, pods drifted). | Re-run step 2/3. |

### Rollback

Rollback targets are the verified running images in
`.tmp\rollback-<tag>.json`, written before the first mutation. The approved
baseline v11 digests are **not** rollback targets while their manifests return
404; `Get-RollbackBaselineAvailability -ProjectRoot .` shows which ones are.

## 8. Tests (run on Windows)

```powershell
# from the repository root, Pester 5
Invoke-Pester -Path scripts\database\tests\FreshInstallProvenance.Tests.ps1 -Output Detailed
Invoke-Pester -Path scripts\database\tests\VerifiedDeployment.Tests.ps1 -Output Detailed
Invoke-Pester -Path scripts\database\tests\RollbackBaseline.Tests.ps1 -Output Detailed
```

Also run the repository's other database Pester suites. Nothing in these tests
contacts a registry, cluster, Docker daemon or database.

## 9. Read-only diagnostics when publication is blocked

```powershell
$tag = "dev-<timestamp>"   # the running tag
docker image inspect "localhost:5001/ai-investment/api-gateway:$tag" --format '{{.Id}} {{json .RepoDigests}}'
kubectl --context k3d-ai-investment-dev -n ai-investment get pods -o jsonpath="{range .items[*]}{.metadata.name}{' '}{range .status.containerStatuses[*]}{.name}{' '}{.imageID}{'\n'}{end}{end}"
docker info --format '{{.DriverStatus}}'
```
Send the output (no secrets are involved) so the identity rule can be adapted.
