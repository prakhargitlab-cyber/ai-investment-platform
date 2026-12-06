# scripts/database/fresh-install-provenance.ps1
#
# Feature: durable, independently re-verifiable image provenance for a FRESH
# `platform.ps1 up` installation, so that the protected component deployment
# path (Deploy-VerifiedRadarComponentsCore) can establish the identity of the
# images that are already running even though `up` imports images directly
# into k3d and never publishes them to the local registry.
#
# Trust model (see docs/fresh-install-image-provenance.md):
#   - Nothing in this file approves, advances or rewrites the approved
#     rollback baseline. Approve-RollbackBaseline remains the only function
#     that can, and it is never called from here.
#   - A fresh-install provenance record is UNTRUSTED INPUT. It is a pointer
#     ("this container was believed to run this registry image"), never
#     evidence on its own and never self-authenticating. Every time it is
#     used, the claim is re-derived from live sources:
#       * the registry manifest graph, via Get-VerifiedRegistryImage;
#       * the repository, via a strict image-reference grammar;
#       * the live Kubernetes Deployment (UID, image reference);
#       * every live Pod's runtime imageID, via Assert-VerifiedPodImage.
#   - A missing (HTTP 404) historical rollback-baseline manifest is treated as
#     "unavailable" -- never as "verified" and never as an executable
#     rollback target -- and deployment may proceed only when such a record
#     re-verifies for the exact running image. Malformed baselines, digest
#     mismatches, any non-404 HTTP failure, missing evidence and changed
#     image tags still fail closed.
#   - Publishing a locally imported image to the registry requires BOTH
#     -PublishFreshImages and -AuthorizeFreshImagePublication, only ever
#     pushes the existing tag when it does not yet exist in the registry, and
#     is followed by a full re-verification and an unchanged-workload check.
#
# Collaborators defined in platform.ps1 and rollback-baseline.ps1:
#   Get-VerifiedRegistryImage, Assert-VerifiedPodImage,
#   Invoke-DeploymentKubectl, Invoke-DeploymentCommand,
#   Assert-ValidRollbackDigest, Get-DeploymentOptionalProperty.

$script:FreshInstallComponents = @('api-gateway', 'research-engine', 'portfolio-service', 'frontend')
$script:FreshInstallInitContainers = @{ 'research-engine' = 'wait-for-research-migrations' }
$script:FreshInstallRegistryApi = 'http://localhost:5001/v2'
$script:FreshInstallKubeContext = 'k3d-ai-investment-dev'
$script:FreshInstallNamespace = 'ai-investment'
$script:FreshInstallKind = 'fresh-install-image-provenance'

# ---------------------------------------------------------------------------
# Registry state classification
# ---------------------------------------------------------------------------

function Get-FreshInstallHttpStatus {
    # Numeric HTTP status carried by a failed Invoke-WebRequest, for both
    # Windows PowerShell 5.1 (WebException.Response) and PowerShell 7
    # (HttpResponseException.Response). $null when no HTTP response exists
    # (DNS failure, refused connection, timeout, ...), which callers must
    # treat as a failure, never as "not found".
    param([Parameter(Mandatory = $true)]$ErrorRecord)
    $response = Get-DeploymentOptionalProperty $ErrorRecord.Exception 'Response'
    if ($null -eq $response) { return $null }
    $code = Get-DeploymentOptionalProperty $response 'StatusCode'
    if ($null -eq $code) { return $null }
    try { return [int]$code } catch { return $null }
}

function Get-RegistryManifestPresence {
    # Returns 'Present' (HTTP 200) or 'NotFound' (HTTP 404) for one manifest
    # reference. EVERY other outcome throws: other HTTP statuses, transport
    # failures, redirects, and a registry whose /v2/ endpoint is not itself
    # healthy (a dead or wrong registry must not make everything "404").
    param(
        [Parameter(Mandatory = $true)][ValidateSet('api-gateway', 'research-engine', 'portfolio-service', 'frontend')][string]$Name,
        [Parameter(Mandatory = $true)][string]$Reference
    )
    if ($Reference -cnotmatch '^(sha256:[a-f0-9]{64}|[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})$') { throw 'Invalid image reference' }
    try {
        $api = Invoke-WebRequest -Uri "$script:FreshInstallRegistryApi/" -Method Get -UseBasicParsing -TimeoutSec 30 -MaximumRedirection 0
    } catch {
        throw "Registry API health check failed; a missing manifest cannot be distinguished from an unhealthy registry: $($_.Exception.Message)"
    }
    if ($api.StatusCode -ne 200) { throw "Registry API health check returned HTTP $($api.StatusCode); refusing to interpret manifest status." }
    $accept = 'application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json'
    $uri = "$script:FreshInstallRegistryApi/ai-investment/$Name/manifests/$Reference"
    try {
        $response = Invoke-WebRequest -Uri $uri -Method Head -Headers @{ Accept = $accept } -UseBasicParsing -TimeoutSec 30 -MaximumRedirection 0
    } catch {
        $status = Get-FreshInstallHttpStatus $_
        if ($status -eq 404) { return 'NotFound' }
        throw "Unexpected registry failure probing $Name@${Reference} (HTTP status: $status): $($_.Exception.Message)"
    }
    if ($response.StatusCode -eq 200) { return 'Present' }
    if ($response.StatusCode -eq 404) { return 'NotFound' }
    throw "Unexpected registry HTTP $($response.StatusCode) probing $Name@$Reference"
}

function Resolve-RollbackBaselineRegistryImage {
    # Resolves ONE approved-baseline digest against the registry.
    #   Available   : the manifest exists and the FULL graph verified
    #                 (Get-VerifiedRegistryImage, unchanged, all-or-nothing).
    #   Unavailable : the registry answered HTTP 404 for the manifest. The
    #                 baseline entry itself stays exactly as approved; it is
    #                 simply not an image that can currently be run.
    # Malformed digests, digest mismatches, any other HTTP status, and any
    # failure while verifying an existing manifest graph all THROW.
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Label,
        $Digest
    )
    Assert-ValidRollbackDigest -Name $Label -Digest $Digest
    # PowerShell's -match is case-insensitive; the contract is LOWERCASE hex.
    if ($Digest -cnotmatch '^sha256:[a-f0-9]{64}$') { throw "Approved rollback baseline is missing a valid sha256 digest for component '$Label' -- digests must be lowercase sha256:<64 hex>; refusing to proceed with a malformed baseline." }
    $presence = Get-RegistryManifestPresence -Name $Name -Reference $Digest
    if ($presence -eq 'NotFound') {
        return [pscustomobject]@{ Name = $Name; Label = $Label; Digest = $Digest; Available = $false; Image = $null; Reason = 'registry manifest returned HTTP 404' }
    }
    $image = Get-VerifiedRegistryImage $Name $Digest
    return [pscustomobject]@{ Name = $Name; Label = $Label; Digest = $Digest; Available = $true; Image = $image; Reason = $null }
}

function Get-RollbackBaselineAvailability {
    # Read-only report of which approved-baseline images are actually present
    # in the registry. An unavailable image is reported as NOT executable.
    param([Parameter(Mandatory = $true)][string]$ProjectRoot)
    $baseline = Get-ApprovedRollbackBaseline -ProjectRoot $ProjectRoot
    $rows = @()
    foreach ($name in $script:FreshInstallComponents) {
        $state = Resolve-RollbackBaselineRegistryImage -Name $name -Label $name -Digest $baseline.Components[$name]
        $rows += [pscustomobject]@{ Component = $name; BaselineVersion = $baseline.BaselineVersion; Digest = $state.Digest; Available = $state.Available; ExecutableRollbackTarget = $state.Available }
    }
    return $rows
}

# ---------------------------------------------------------------------------
# Image-reference grammar and workload snapshots
# ---------------------------------------------------------------------------

function ConvertFrom-FreshInstallImageReference {
    # Strict grammar for a container image. Only the two repositories the
    # platform itself uses are accepted, and only for the SAME component.
    # 'latest' and untagged references are refused (mutable / ambiguous).
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Image)
    $repositories = @("ai-investment-registry:5000/ai-investment/$Name", "localhost:5001/ai-investment/$Name")
    foreach ($repository in $repositories) {
        if ($Image -cmatch ('^' + [regex]::Escape($repository) + '@(sha256:[a-f0-9]{64})$')) {
            return [pscustomobject]@{ Repository = $repository; Kind = 'digest'; Reference = $Matches[1]; Tag = $null }
        }
        if ($Image -cmatch ('^' + [regex]::Escape($repository) + ':([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})$')) {
            $tag = $Matches[1]
            if ($tag -eq 'latest') { throw "Image '$Image' uses the mutable 'latest' tag; no provenance can be attached to it." }
            return [pscustomobject]@{ Repository = $repository; Kind = 'tag'; Reference = $tag; Tag = $tag }
        }
    }
    throw "Image '$Image' is not in an expected repository for component '$Name'."
}

function Get-FreshInstallContainerPlan {
    # The containers whose images matter for a component: the main container
    # and, for research-engine, its migration-wait init container.
    param([Parameter(Mandatory = $true)][string]$Name)
    $plan = @([pscustomobject]@{ ContainerName = $Name; IsInit = $false })
    if ($script:FreshInstallInitContainers.ContainsKey($Name)) {
        $plan += [pscustomobject]@{ ContainerName = $script:FreshInstallInitContainers[$Name]; IsInit = $true }
    }
    return $plan
}

function Get-FreshInstallDigestFromImageId {
    param([string]$ImageId)
    if ($ImageId -cnotmatch '(sha256:[a-f0-9]{64})$') { throw "Pod runtime imageID '$ImageId' carries no sha256 digest." }
    return $Matches[1]
}

function Get-FreshInstallWorkloadSnapshot {
    # Read-only capture of the Deployment and every live Pod identity for one
    # component. Fails closed on an unsettled, inconsistent or unexpected
    # workload, because identity of a moving target cannot be proven.
    param([Parameter(Mandatory = $true)][string]$Name)
    $deployment = Invoke-DeploymentKubectl @('get', 'deployment', $Name, '-o', 'json') | ConvertFrom-Json
    return Get-FreshInstallWorkloadSnapshotFromDeployment -Name $Name -Deployment $deployment
}

function Get-FreshInstallWorkloadSnapshotFromDeployment {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)]$Deployment)
    if ($Deployment.metadata.name -ne $Name -or $Deployment.metadata.namespace -ne $script:FreshInstallNamespace) { throw "Unexpected deployment identity for '$Name'." }
    $uid = [string](Get-DeploymentOptionalProperty $Deployment.metadata 'uid')
    if ([string]::IsNullOrWhiteSpace($uid)) { throw "Deployment '$Name' has no metadata.uid." }
    $replicas = $Deployment.spec.replicas
    $readyReplicas = Get-DeploymentOptionalProperty $Deployment.status 'readyReplicas'
    $observedGeneration = Get-DeploymentOptionalProperty $Deployment.status 'observedGeneration'
    if (-not $replicas -or $replicas -lt 1 -or $readyReplicas -ne $replicas -or $Deployment.metadata.generation -ne $observedGeneration) {
        throw "Deployment '$Name' is not fully ready and settled (replicas/readyReplicas/generation must agree); its image identity cannot be proven while it is moving."
    }
    $selectorLabels = $Deployment.spec.selector.matchLabels
    if (-not $selectorLabels) { throw "Deployment '$Name' has no matchLabels selector." }
    $selectorArg = (@($selectorLabels.PSObject.Properties | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join ',')
    $pods = @((Invoke-DeploymentKubectl @('get', 'pods', '-l', $selectorArg, '-o', 'json') | ConvertFrom-Json).items |
        Where-Object { -not (Get-DeploymentOptionalProperty $_.metadata 'deletionTimestamp') })
    if ($pods.Count -ne $replicas) { throw "Deployment '$Name' has $($pods.Count) live pod(s) under its exact selector but $replicas replica(s)." }

    $containers = @{}
    foreach ($item in (Get-FreshInstallContainerPlan -Name $Name)) {
        $specList = if ($item.IsInit) { @($Deployment.spec.template.spec.initContainers) } else { @($Deployment.spec.template.spec.containers) }
        $spec = @($specList | Where-Object { $_ -and $_.name -eq $item.ContainerName })
        if ($spec.Count -ne 1) { throw "Deployment '$Name' does not define exactly one container named '$($item.ContainerName)'." }
        $parsed = ConvertFrom-FreshInstallImageReference -Name $Name -Image ([string]$spec[0].image)
        $podRows = @()
        foreach ($pod in $pods) {
            if ($pod.status.phase -ne 'Running') { throw "Pod '$($pod.metadata.name)' is not Running." }
            $statusList = if ($item.IsInit) { @($pod.status.initContainerStatuses) } else { @($pod.status.containerStatuses) }
            $status = @($statusList | Where-Object { $_ -and $_.name -eq $item.ContainerName })
            if ($status.Count -ne 1) { throw "Pod '$($pod.metadata.name)' has no unique status for container '$($item.ContainerName)'." }
            $podUid = [string](Get-DeploymentOptionalProperty $pod.metadata 'uid')
            if ([string]::IsNullOrWhiteSpace($podUid)) { throw "Pod '$($pod.metadata.name)' has no metadata.uid." }
            $podRows += [pscustomobject]@{
                pod          = [string]$pod.metadata.name
                uid          = $podUid
                image        = [string]$status[0].image
                imageID      = [string]$status[0].imageID
                digest       = Get-FreshInstallDigestFromImageId -ImageId ([string]$status[0].imageID)
                restartCount = [int](Get-DeploymentOptionalProperty $status[0] 'restartCount')
            }
        }
        $containers[$item.ContainerName] = [pscustomobject]@{
            ContainerName = $item.ContainerName
            IsInit        = $item.IsInit
            Image         = [string]$spec[0].image
            Kind          = $parsed.Kind
            Reference     = $parsed.Reference
            Tag           = $parsed.Tag
            Pods          = @($podRows)
        }
    }
    return [pscustomobject]@{
        Name       = $Name
        Uid        = $uid
        Generation = [long]$Deployment.metadata.generation
        Replicas   = [int]$replicas
        Containers = $containers
    }
}

function Compare-FreshInstallWorkloadSnapshot {
    # The workload must be IDENTICAL before and after image publication:
    # same Deployment object and generation, same image strings, same Pod
    # objects, same runtime image IDs, no restarts.
    param([Parameter(Mandatory = $true)]$Before, [Parameter(Mandatory = $true)]$After)
    $fail = { param($what) throw "Workload '$($Before.Name)' changed during provenance recording ($what); nothing was recorded." }
    if ($Before.Uid -ne $After.Uid) { & $fail 'deployment UID' }
    if ($Before.Generation -ne $After.Generation) { & $fail 'deployment generation' }
    if ($Before.Replicas -ne $After.Replicas) { & $fail 'replica count' }
    if ((($Before.Containers.Keys | Sort-Object) -join ',') -ne (($After.Containers.Keys | Sort-Object) -join ',')) { & $fail 'container set' }
    foreach ($key in $Before.Containers.Keys) {
        $b = $Before.Containers[$key]; $a = $After.Containers[$key]
        if ($b.Image -ne $a.Image) { & $fail "image reference of $key" }
        $bp = @($b.Pods | Sort-Object uid); $ap = @($a.Pods | Sort-Object uid)
        if ($bp.Count -ne $ap.Count) { & $fail "pod count of $key" }
        for ($i = 0; $i -lt $bp.Count; $i++) {
            if ($bp[$i].uid -ne $ap[$i].uid) { & $fail "pod set of $key" }
            if ($bp[$i].imageID -ne $ap[$i].imageID) { & $fail "runtime imageID of pod $($bp[$i].pod)" }
            if ($bp[$i].image -ne $ap[$i].image) { & $fail "pod image of pod $($bp[$i].pod)" }
            if ($bp[$i].restartCount -ne $ap[$i].restartCount) { & $fail "restart count of pod $($bp[$i].pod)" }
        }
    }
}

# ---------------------------------------------------------------------------
# Re-verification of a container against the registry graph
# ---------------------------------------------------------------------------

function Assert-FreshInstallContainerVerified {
    # Proves that ONE running container is the verified registry image:
    #   1. the Deployment image reference (tag or digest) resolves, through a
    #      fully verified registry manifest graph, to $ExpectedImage;
    #   2. a tag reference still resolves to the same root digest when it is
    #      resolved again by digest (a moved tag cannot slip through);
    #   3. EVERY live Pod's runtime imageID digest is in that verified graph.
    # Returns the verified image reference.
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)]$Container,
        [string]$ExpectedImage
    )
    $viaReference = Get-VerifiedRegistryImage $Name $Container.Reference
    if ($ExpectedImage -and $viaReference -ne $ExpectedImage) { throw "Image reference '$($Container.Image)' resolves to '$viaReference', not the expected '$ExpectedImage'." }
    if ($viaReference -cnotmatch '@(sha256:[a-f0-9]{64})$') { throw "Verified image '$viaReference' has no root digest." }
    $rootDigest = $Matches[1]
    $viaDigest = Get-VerifiedRegistryImage $Name $rootDigest
    if ($viaDigest -ne $viaReference) { throw "Image reference '$($Container.Image)' is not stable: it resolves to '$viaReference' but its root digest resolves to '$viaDigest'." }
    foreach ($pod in $Container.Pods) {
        Assert-VerifiedPodImage -Expected $viaDigest -Actual $pod.imageID
    }
    return $viaDigest
}

# ---------------------------------------------------------------------------
# Evidence files
# ---------------------------------------------------------------------------

function Get-FreshInstallProvenanceFiles {
    param([Parameter(Mandatory = $true)][string]$RuntimeDir)
    if (-not (Test-Path -LiteralPath $RuntimeDir)) { return @() }
    return @(Get-ChildItem -LiteralPath $RuntimeDir -Filter 'fresh-install-provenance-*.json' -File -ErrorAction SilentlyContinue)
}

function Read-FreshInstallProvenanceRecord {
    # Parses one record and structurally validates it. Returns $null for any
    # malformed record (callers then simply have no evidence from that file).
    param([Parameter(Mandatory = $true)][string]$Path)
    try {
        $record = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
        if ($record.schemaVersion -ne 1 -or $record.kind -ne $script:FreshInstallKind) { return $null }
        if ($record.kubeContext -ne $script:FreshInstallKubeContext -or $record.namespace -ne $script:FreshInstallNamespace) { return $null }
        $recordedAt = [DateTime]::Parse([string]$record.recordedAtUtc, $null, [Globalization.DateTimeStyles]::RoundtripKind)
        if (-not $record.components) { return $null }
        return [pscustomobject]@{ Path = $Path; Record = $record; RecordedAtUtc = $recordedAt }
    } catch { return $null }
}

function Get-FreshInstallRecordedContainer {
    param($Parsed, [string]$Name, [string]$ContainerName)
    $component = Get-DeploymentOptionalProperty $Parsed.Record.components $Name
    if ($null -eq $component) { return $null }
    $container = Get-DeploymentOptionalProperty (Get-DeploymentOptionalProperty $component 'containers') $ContainerName
    if ($null -eq $container) { return $null }
    return [pscustomobject]@{ DeploymentUid = [string](Get-DeploymentOptionalProperty $component 'deploymentUid'); Container = $container }
}

function Get-VerifiedFreshInstallProvenance {
    # USE-TIME re-verification. Returns a summary when, and only when, a
    # recorded fresh-install provenance record for this exact container is
    # re-proven against live state RIGHT NOW; otherwise returns $null.
    #
    # The record is only a pointer. Everything is re-derived:
    #   - recorded repository/digest grammar (expected component repository);
    #   - the live Deployment's UID equals the recorded UID (same install);
    #   - the live Deployment image reference equals the recorded one
    #     (an image/tag that changed since recording fails closed);
    #   - the registry graph for that reference verifies and equals
    #     $VerifiedImage (the image Core already established as running);
    #   - the root digest recorded equals the one the registry resolves now;
    #   - every live Pod's runtime imageID is in the verified graph.
    param(
        [Parameter(Mandatory = $true)][string]$RuntimeDir,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$ContainerName,
        [Parameter(Mandatory = $true)][string]$VerifiedImage,
        [Parameter(Mandatory = $true)]$Deployment
    )
    $best = $null
    foreach ($file in (Get-FreshInstallProvenanceFiles -RuntimeDir $RuntimeDir)) {
        try {
            $parsed = Read-FreshInstallProvenanceRecord -Path $file.FullName
            if (-not $parsed) { continue }
            $recorded = Get-FreshInstallRecordedContainer -Parsed $parsed -Name $Name -ContainerName $ContainerName
            if (-not $recorded) { continue }
            $entry = $recorded.Container
            $recordedImage = [string]$entry.image
            if ($recordedImage -cnotmatch ('^ai-investment-registry:5000/ai-investment/' + [regex]::Escape($Name) + '@(sha256:[a-f0-9]{64})$')) { continue }
            $recordedDigest = $Matches[1]
            if ($recordedImage -ne $VerifiedImage) { continue }

            $snapshot = Get-FreshInstallWorkloadSnapshotFromDeployment -Name $Name -Deployment $Deployment
            if ($recorded.DeploymentUid -ne $snapshot.Uid) { continue }
            $live = $snapshot.Containers[$ContainerName]
            if ($null -eq $live) { continue }
            if ([string]$entry.deploymentImage -ne $live.Image) { continue }

            $reverified = Assert-FreshInstallContainerVerified -Name $Name -Container $live -ExpectedImage $VerifiedImage
            if ($reverified -ne $recordedImage) { continue }
            if ($live.Kind -eq 'digest' -and $live.Reference -ne $recordedDigest) { continue }
            if ($best -and $parsed.RecordedAtUtc -le $best.RecordedAtUtc) { continue }
            $best = [pscustomobject]@{ Path = $file.FullName; RecordedAtUtc = $parsed.RecordedAtUtc; Image = $reverified; Tag = [string](Get-DeploymentOptionalProperty $entry 'tag') }
        } catch { continue }
    }
    return $best
}

function Get-FreshInstallJsonFile {
    # Untrusted evidence file -> object, or $null when absent/unreadable.
    param([string]$Path)
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
        return (Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json)
    } catch { return $null }
}

function Get-FreshInstallDigestImage {
    # Expected-repository, digest-pinned registry image of a component, or $null.
    param([string]$Name, $Image)
    if ($Image -is [string] -and $Image -cmatch ('^ai-investment-registry:5000/ai-investment/' + [regex]::Escape($Name) + '@(sha256:[a-f0-9]{64})$')) { return [pscustomobject]@{ Image = $Image; Digest = $Matches[1] } }
    return $null
}

function Test-FreshInstallAnchorMatches {
    # A fresh-install record of THIS Deployment object (same UID) whose
    # recorded image for the container equals $Image, recorded no later than
    # $NotAfterUtc, and which still verifies in the registry right now.
    param([string]$RuntimeDir, [string]$Name, [string]$ContainerName, [string]$LiveDeploymentUid, [string]$Image, [datetime]$NotAfterUtc)
    $parsedImage = Get-FreshInstallDigestImage -Name $Name -Image $Image
    if (-not $parsedImage) { return $false }
    foreach ($file in (Get-FreshInstallProvenanceFiles -RuntimeDir $RuntimeDir)) {
        try {
            $parsed = Read-FreshInstallProvenanceRecord -Path $file.FullName
            if (-not $parsed -or $parsed.RecordedAtUtc -gt $NotAfterUtc) { continue }
            $recorded = Get-FreshInstallRecordedContainer -Parsed $parsed -Name $Name -ContainerName $ContainerName
            if (-not $recorded -or $recorded.DeploymentUid -ne $LiveDeploymentUid) { continue }
            if ([string]$recorded.Container.image -ne $Image) { continue }
            if ((Get-VerifiedRegistryImage $Name $parsedImage.Digest) -eq $Image) { return $true }
        } catch { continue }
    }
    return $false
}

function Read-FreshInstallPromotionLink {
    # One promotion step: candidate file (what was promoted) + the rollback
    # file written by the same run BEFORE its first mutation (what was running
    # immediately before). Both are untrusted; each image is re-verified in the
    # registry. Returns $null unless the pair is complete and consistent.
    param([string]$RuntimeDir, [string]$Name, [string]$Tag)
    if ($Tag -notmatch '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$') { return $null }
    $candidate = Get-FreshInstallJsonFile (Join-Path $RuntimeDir "rollback-baseline-candidate-$Tag.json")
    $rollback = Get-FreshInstallJsonFile (Join-Path $RuntimeDir "rollback-$Tag.json")
    if (-not $candidate -or -not $rollback) { return $null }
    if ($candidate.schemaVersion -ne 1 -or [string]$candidate.tag -ne $Tag -or $Name -notin @($candidate.names)) { return $null }
    $promoted = Get-FreshInstallDigestImage -Name $Name -Image ([string](Get-DeploymentOptionalProperty (Get-DeploymentOptionalProperty $candidate 'images') $Name))
    $previous = Get-FreshInstallDigestImage -Name $Name -Image ([string](Get-DeploymentOptionalProperty $rollback $Name))
    if (-not $promoted -or -not $previous) { return $null }
    $at = [DateTime]::Parse([string]$candidate.recordedAtUtc, $null, [Globalization.DateTimeStyles]::RoundtripKind)
    if ((Get-VerifiedRegistryImage $Name $promoted.Digest) -ne $promoted.Image) { return $null }
    if ((Get-VerifiedRegistryImage $Name $previous.Digest) -ne $previous.Image) { return $null }
    return [pscustomobject]@{ Tag = $Tag; Promoted = $promoted.Image; Previous = $previous.Image; RecordedAtUtc = $at }
}

function Test-FreshInstallPromotionChain {
    # Trust-chain walk from the promotion evidence that names the running image
    # back to a fresh-install record of the SAME Deployment object:
    #
    #   fresh-install record (image A, UID u) <- promotion P1 (rollback-P1: A -> candidate-P1: B)
    #                                          <- promotion P2 (rollback-P2: B -> candidate-P2: C = running)
    #
    # EVERY link must be present, consistent and still verifiable now:
    #   - candidate-<tag>.json promotes exactly the next image, rollback-<tag>.json
    #     names exactly the previous one (a missing file, malformed field, wrong
    #     repository, non-digest reference or tag mismatch breaks the chain);
    #   - every image in the chain re-verifies in the registry (a deleted or
    #     altered image breaks the chain: that is how trust is revoked);
    #   - timestamps never increase going back, and a tag is never visited twice;
    #   - the walk is bounded and must terminate at an anchor record whose UID
    #     equals the live Deployment UID (a recreated Deployment revokes it).
    # Missing, mismatched or ambiguous intermediate evidence returns $false.
    param(
        [Parameter(Mandatory = $true)][string]$RuntimeDir,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$ContainerName,
        [Parameter(Mandatory = $true)][string]$LiveDeploymentUid,
        [Parameter(Mandatory = $true)][string]$PromotionTag,
        [Parameter(Mandatory = $true)][string]$RunningImage
    )
    try {
        $seen = @{}
        $tag = $PromotionTag
        $expectedPromoted = $RunningImage
        $notAfter = [DateTime]::MaxValue
        for ($depth = 0; $depth -lt 32; $depth++) {
            if ($seen.ContainsKey($tag)) { return $false }
            $seen[$tag] = $true
            $link = Read-FreshInstallPromotionLink -RuntimeDir $RuntimeDir -Name $Name -Tag $tag
            if (-not $link -or $link.Promoted -ne $expectedPromoted -or $link.RecordedAtUtc -gt $notAfter) { return $false }
            if (Test-FreshInstallAnchorMatches -RuntimeDir $RuntimeDir -Name $Name -ContainerName $ContainerName -LiveDeploymentUid $LiveDeploymentUid -Image $link.Previous -NotAfterUtc $link.RecordedAtUtc) { return $true }
            # Not the anchor: the previous image must itself have been promoted by exactly ONE earlier, complete link.
            $predecessors = @()
            foreach ($file in @(Get-ChildItem -LiteralPath $RuntimeDir -Filter 'rollback-baseline-candidate-*.json' -File -ErrorAction SilentlyContinue)) {
                $t = $file.Name.Substring('rollback-baseline-candidate-'.Length)
                $t = $t.Substring(0, $t.Length - '.json'.Length)
                if ($seen.ContainsKey($t)) { continue }
                $candidateLink = Read-FreshInstallPromotionLink -RuntimeDir $RuntimeDir -Name $Name -Tag $t
                if ($candidateLink -and $candidateLink.Promoted -eq $link.Previous -and $candidateLink.RecordedAtUtc -le $link.RecordedAtUtc) { $predecessors += $candidateLink }
            }
            if ($predecessors.Count -ne 1) { return $false }
            $tag = $predecessors[0].Tag
            $expectedPromoted = $link.Previous
            $notAfter = $link.RecordedAtUtc
        }
        return $false
    } catch { return $false }
}

function Resolve-UnavailableBaselineTrust {
    # Called by Deploy-VerifiedRadarComponentsCore ONLY for a container whose
    # approved-baseline manifest is unavailable (HTTP 404). Establishes the
    # running image by (1) a fresh-install provenance record that re-verifies
    # for the exact running image, or (2) durable promotion evidence naming the
    # running image whose complete chain (Test-FreshInstallPromotionChain) leads
    # back to a fresh-install record of the SAME Deployment object, AND whose
    # image is currently run, digest-pinned, by every live Pod. For the init
    # container, route (2) additionally requires the very same image as the
    # main container. Throws, before any mutation, when neither holds.
    param(
        [Parameter(Mandatory = $true)][string]$RuntimeDir,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$ContainerName,
        [Parameter(Mandatory = $true)][string]$VerifiedImage,
        [Parameter(Mandatory = $true)]$Deployment,
        [string]$PromotionImage,
        [string]$PromotionTag,
        [string]$MainVerifiedImage,
        [string]$BaselineDigest
    )
    $fresh = Get-VerifiedFreshInstallProvenance -RuntimeDir $RuntimeDir -Name $Name -ContainerName $ContainerName -VerifiedImage $VerifiedImage -Deployment $Deployment
    if ($fresh) {
        return [pscustomobject]@{ Basis = 'fresh-install-provenance'; Detail = "record=$($fresh.Path) recorded=$($fresh.RecordedAtUtc.ToString('o'))" }
    }
    if ($PromotionImage -and $PromotionTag -and $PromotionImage -eq $VerifiedImage) {
        $chained = $false
        try {
            $isInit = $ContainerName -ne $Name
            if ($isInit -and $MainVerifiedImage -ne $VerifiedImage) { throw 'init image differs from the main image' }
            $snapshot = Get-FreshInstallWorkloadSnapshotFromDeployment -Name $Name -Deployment $Deployment
            $live = $snapshot.Containers[$ContainerName]
            # Immutable identity: the live container must reference the verified image by digest, not by a mutable tag.
            if ($null -eq $live -or $live.Kind -ne 'digest' -or $live.Image -ne $VerifiedImage) { throw 'running container is not digest-pinned to the verified image' }
            $null = Assert-FreshInstallContainerVerified -Name $Name -Container $live -ExpectedImage $VerifiedImage
            $chained = Test-FreshInstallPromotionChain -RuntimeDir $RuntimeDir -Name $Name -ContainerName $ContainerName -LiveDeploymentUid $snapshot.Uid -PromotionTag $PromotionTag -RunningImage $VerifiedImage
        } catch { $chained = $false }
        if ($chained) {
            return [pscustomobject]@{ Basis = 'promotion-evidence-chained-to-fresh-install-provenance'; Detail = "promotion tag=$PromotionTag" }
        }
    }
    throw "The approved rollback-baseline image $BaselineDigest for $Name/$ContainerName is not in the registry (HTTP 404) and the running image ($VerifiedImage) is not proven by a re-verifiable fresh-install provenance record or by a complete, unbroken promotion chain back to one. Provenance is unestablished -- deployment stopped before any mutation. The missing baseline image is NOT a rollback target. Run 'platform.ps1 record-fresh-image-provenance' (see docs/fresh-install-image-provenance.md) after reviewing the running images."
}

# ---------------------------------------------------------------------------
# record-fresh-image-provenance
# ---------------------------------------------------------------------------

function Write-FreshInstallProvenanceRecord {
    param([Parameter(Mandatory = $true)][string]$RuntimeDir, [Parameter(Mandatory = $true)]$Record)
    if (-not (Test-Path -LiteralPath $RuntimeDir)) { New-Item -ItemType Directory -Path $RuntimeDir -Force | Out-Null }
    $stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ')
    $path = Join-Path $RuntimeDir "fresh-install-provenance-$stamp.json"
    if (Test-Path -LiteralPath $path) { throw "Refusing to overwrite existing provenance record '$path'." }
    $Record | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $path -Encoding ASCII
    return $path
}

function Invoke-PlatformRecordFreshImageProvenance {
    # Verifies -- and, only with explicit authorization, first publishes -- the
    # images a fresh `up` imported into k3d, then records a provenance record.
    #
    # Order of operations (no step is skipped on the way to the next):
    #   1. Read-only: capture Deployment + Pod identities (BEFORE).
    #   2. Per container: if the tag is absent from the registry, publishing
    #      is required. Without BOTH -PublishFreshImages and
    #      -AuthorizeFreshImagePublication nothing is pushed and the command
    #      stops. With them, the local image's ID must equal the running
    #      pod's runtime digest, and the EXISTING tag is pushed once. A tag
    #      that already exists is NEVER pushed over.
    #   3. Re-verify the registry graph and every Pod's imageID against it.
    #   4. Capture identities again (AFTER) and require them to be identical.
    #   5. Write the record. The approved rollback baseline is not read for
    #      writing, not modified, and not approved here.
    param(
        [Parameter(Mandatory = $true)][string]$RuntimeDir,
        [string[]]$Component,
        [switch]$PublishFreshImages,
        [switch]$AuthorizeFreshImagePublication
    )
    $names = if ($Component) { @($Component) } else { @($script:FreshInstallComponents) }
    $bad = @($names | Where-Object { $_ -notin $script:FreshInstallComponents })
    if ($bad.Count -gt 0) { throw "Unknown component(s): $($bad -join ', ')." }
    if ($PublishFreshImages -and -not $AuthorizeFreshImagePublication) {
        throw 'Refusing to publish images without -AuthorizeFreshImagePublication. Publication writes to the local registry and is a separately-authorized action.'
    }
    if ($AuthorizeFreshImagePublication -and -not $PublishFreshImages) {
        throw '-AuthorizeFreshImagePublication has no effect without -PublishFreshImages; refusing an ambiguous request.'
    }
    $ready = Invoke-DeploymentKubectl @('get', '--raw=/readyz', '--request-timeout=10s')
    if (($ready | Out-String).Trim() -ne 'ok') { throw 'Cluster is not ready' }

    # 1. BEFORE
    $before = @{}
    foreach ($name in $names) { $before[$name] = Get-FreshInstallWorkloadSnapshot -Name $name }

    # 2. Publication planning (read-only until every decision is made)
    $plan = @()
    foreach ($name in $names) {
        foreach ($key in $before[$name].Containers.Keys) {
            $c = $before[$name].Containers[$key]
            $presence = Get-RegistryManifestPresence -Name $name -Reference $c.Reference
            $plan += [pscustomobject]@{ Name = $name; Container = $c; Presence = $presence }
        }
    }
    $missing = @($plan | Where-Object { $_.Presence -eq 'NotFound' })
    if ($missing.Count -gt 0 -and -not ($PublishFreshImages -and $AuthorizeFreshImagePublication)) {
        $list = ($missing | ForEach-Object { "$($_.Name)/$($_.Container.ContainerName) -> $($_.Container.Image)" }) -join '; '
        throw "These running images are not in the registry: $list. Nothing was changed. Re-run with -PublishFreshImages -AuthorizeFreshImagePublication to push the EXISTING tags (never overwritten), after reviewing them."
    }
    $pushed = @()
    $staged = @()
    foreach ($item in $missing) {
        $c = $item.Container
        if ($c.Kind -ne 'tag') { throw "Cannot publish $($item.Name)/$($c.ContainerName): it is digest-pinned, so there is no local tag to push." }
        $podDigests = @($c.Pods | ForEach-Object { $_.digest } | Select-Object -Unique)
        $localRef = "localhost:5001/ai-investment/$($item.Name):$($c.Tag)"
        if ($pushed -contains $localRef) { continue }
        $localId = (Invoke-DeploymentCommand 'docker' @('image', 'inspect', '--format', '{{.Id}}', $localRef) | Out-String).Trim()
        if ($localId -cnotmatch '^sha256:[a-f0-9]{64}$') { throw "Local image $localRef was not found or has no usable ID; refusing to publish anything." }
        if ($localId -notin $podDigests) {
            # The local Docker ID and the runtime digest are different encodings
            # (config vs manifest vs containerd-synthesised digests) and are not
            # comparable. Do NOT guess: push the image ONLY under an inert staging
            # tag first, and require the running pods' digests to be inside the
            # verified graph of what the registry now holds. The final (existing)
            # tag is created only after that proof; a failure leaves no final tag.
            $stagingTag = "fresh-provenance-staging-$($c.Tag)"
            if ($stagingTag -cnotmatch '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$') { throw "Cannot derive a staging tag for $($item.Name):$($c.Tag)." }
            if ((Get-RegistryManifestPresence -Name $item.Name -Reference $stagingTag) -ne 'NotFound') { throw "Staging tag $($item.Name):$stagingTag already exists; refusing to reuse or overwrite it." }
            $stagingRef = "localhost:5001/ai-investment/$($item.Name):$stagingTag"
            Invoke-DeploymentCommand 'docker' @('tag', $localRef, $stagingRef) | Out-Host
            Invoke-DeploymentCommand 'docker' @('push', $stagingRef) | Out-Host
            $staged += $stagingRef
            try {
                $stagedImage = Get-VerifiedRegistryImage $item.Name $stagingTag
                foreach ($digest in $podDigests) { Assert-VerifiedPodImage -Expected $stagedImage -Actual $digest }
            } catch {
                throw "Local image $localRef (ID $localId) could not be shown to be what is running: the running pod(s) report $($podDigests -join ', ') which is not in the verified registry graph of the pushed content ($($_.Exception.Message)). The final tag $($item.Name):$($c.Tag) was NOT created. Inert staging tag left in the registry: $stagingRef. Nothing was recorded."
            }
        }
        # Re-probe immediately before the push: an existing tag is never overwritten.
        if ((Get-RegistryManifestPresence -Name $item.Name -Reference $c.Tag) -ne 'NotFound') { throw "Tag $($item.Name):$($c.Tag) appeared in the registry; refusing to push over it." }
        Invoke-DeploymentCommand 'docker' @('push', $localRef) | Out-Host
        $pushed += $localRef
    }

    # 3. Re-verify everything against the registry graph and the live pods
    $components = [ordered]@{}
    foreach ($name in $names) {
        $containers = [ordered]@{}
        foreach ($key in ($before[$name].Containers.Keys | Sort-Object)) {
            $c = $before[$name].Containers[$key]
            try { $image = Assert-FreshInstallContainerVerified -Name $name -Container $c }
            catch {
                $note = if ($pushed.Count -gt 0) { " Image(s) already pushed by this run: $($pushed -join ', ') (registry content is additive and was not removed; review it manually)." } else { '' }
                throw "Registry graph does not prove that $name/$key is the running image: $($_.Exception.Message) Nothing was recorded.$note"
            }
            $graph = @($script:VerifiedDeploymentDigests[$image])
            $containers[$key] = [ordered]@{
                deploymentImage = $c.Image
                referenceKind   = $c.Kind
                tag             = $c.Tag
                image           = $image
                graphDigests    = $graph
                pods            = @($c.Pods | ForEach-Object { [ordered]@{ pod = $_.pod; uid = $_.uid; image = $_.image; imageID = $_.imageID } })
            }
        }
        $components[$name] = [ordered]@{ deploymentUid = $before[$name].Uid; deploymentGeneration = $before[$name].Generation; containers = $containers }
    }

    # 4. AFTER must equal BEFORE
    foreach ($name in $names) { Compare-FreshInstallWorkloadSnapshot -Before $before[$name] -After (Get-FreshInstallWorkloadSnapshot -Name $name) }

    # 5. Record (evidence only)
    $record = [ordered]@{
        schemaVersion = 1
        kind          = $script:FreshInstallKind
        recordedAtUtc = [DateTime]::UtcNow.ToString('o')
        kubeContext   = $script:FreshInstallKubeContext
        namespace     = $script:FreshInstallNamespace
        published     = @($pushed)
        stagingTags   = @($staged)
        components    = $components
    }
    $path = Write-FreshInstallProvenanceRecord -RuntimeDir $RuntimeDir -Record $record
    Write-Host "Fresh-install image provenance recorded: $path"
    Write-Host 'The approved rollback baseline was NOT changed. The record is untrusted evidence that is fully re-verified on every use.'
    return $path
}
