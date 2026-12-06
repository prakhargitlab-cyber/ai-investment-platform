# Pester 5 tests for scripts/database/fresh-install-provenance.ps1.
#
# Run from the repository root:
#   Invoke-Pester -Path scripts\database\tests\FreshInstallProvenance.Tests.ps1 -Output Detailed
#
# No test reaches a real registry, Kubernetes cluster, Docker daemon or
# database. Every external boundary (Invoke-WebRequest,
# Invoke-DeploymentKubectl, Invoke-DeploymentCommand, Get-VerifiedRegistryImage,
# Get-RegistryManifestPresence) is stubbed to throw if unmocked, then mocked per
# test. Evidence files are written to a per-test temp directory only.

Describe 'fresh-install-provenance' {
    BeforeAll {
        $script:RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
        . (Join-Path $script:RepoRoot 'scripts\database\rollback-baseline.ps1')
        . (Join-Path $script:RepoRoot 'scripts\database\fresh-install-provenance.ps1')

        function Get-VerifiedRegistryImage { param($Name, $Reference) throw 'Get-VerifiedRegistryImage stub called without a Mock.' }
        function Invoke-DeploymentKubectl { param([string[]]$Arguments) throw 'Invoke-DeploymentKubectl stub called without a Mock.' }
        function Invoke-DeploymentCommand { param($Program, [string[]]$Arguments) throw 'Invoke-DeploymentCommand stub called without a Mock.' }
        # Real algorithm (pure validation, no I/O), identical to platform.ps1.
        function Assert-VerifiedPodImage {
            param([string]$Expected, [string]$Actual)
            if ($Actual -notmatch '(sha256:[a-f0-9]{64})$' -or -not $script:VerifiedDeploymentDigests -or $Matches[1] -notin $script:VerifiedDeploymentDigests[$Expected]) { throw 'Pod digest not in verified OCI image graph' }
        }

        $script:Tag = 'dev-20261107-181600'
        $script:Root = 'sha256:' + ('1' * 64)
        $script:Config = 'sha256:' + ('2' * 64)
        $script:Other = 'sha256:' + ('9' * 64)
        $script:Names = @('api-gateway', 'research-engine', 'portfolio-service', 'frontend')

        function Get-FipImage { param($Name, $Root = $script:Root) return "ai-investment-registry:5000/ai-investment/$Name@$Root" }
        function Get-FipLocalTagImage { param($Name) return "localhost:5001/ai-investment/${Name}:$script:Tag" }

        function New-FipDeployment {
            param($Name, $Image, $Uid = $null, $Generation = 2, $Ready = 1)
            if (-not $Uid) { $Uid = "dep-uid-$Name" }
            $containerSpec = @(@{ name = $Name; image = $Image })
            $spec = [ordered]@{ replicas = 1; selector = @{ matchLabels = @{ app = $Name } }; template = @{ spec = [ordered]@{ containers = $containerSpec } } }
            if ($Name -eq 'research-engine') { $spec.template.spec.initContainers = @(@{ name = 'wait-for-research-migrations'; image = $Image }) }
            return [ordered]@{
                metadata = [ordered]@{ name = $Name; namespace = 'ai-investment'; uid = $Uid; generation = $Generation }
                spec     = $spec
                status   = [ordered]@{ readyReplicas = $Ready; observedGeneration = $Generation }
            }
        }
        function New-FipPod {
            param($Name, $Image, $ImageId, $PodUid = $null, $Phase = 'Running', [switch]$Terminating, $RestartCount = 0)
            if (-not $PodUid) { $PodUid = "pod-uid-$Name" }
            $meta = [ordered]@{ name = "$Name-abc"; uid = $PodUid }
            if ($Terminating) { $meta.deletionTimestamp = '2026-11-07T19:00:00Z' }
            $status = [ordered]@{ phase = $Phase; containerStatuses = @([ordered]@{ name = $Name; image = $Image; imageID = $ImageId; restartCount = $RestartCount }) }
            if ($Name -eq 'research-engine') { $status.initContainerStatuses = @([ordered]@{ name = 'wait-for-research-migrations'; image = $Image; imageID = $ImageId; restartCount = 0 }) }
            return [ordered]@{ metadata = $meta; status = $status }
        }
        function Initialize-FipWorld {
            # A freshly `up`-installed cluster: Deployments reference the
            # imported TAG; Pods report the containerd runtime digest.
            $script:Deployments = @{}; $script:Pods = @{}; $script:AltPods = @{}; $script:PodQueries = @{}
            $script:TagMap = @{}
            foreach ($n in $script:Names) {
                $tagImage = Get-FipLocalTagImage $n
                $script:Deployments[$n] = New-FipDeployment -Name $n -Image $tagImage
                $script:Pods[$n] = @(New-FipPod -Name $n -Image $tagImage -ImageId "docker.io/library/$n@$script:Root")
                $script:TagMap["${n}:$script:Tag"] = $script:Root
            }
            $script:Ready = 'ok'; $script:RegistryFailure = $null; $script:RegistryCalls = @(); $script:GraphExtra = @($script:Config)
            $script:Presence = @{}; $script:PresenceSeq = @{}; $script:PresenceProbes = @()
            $script:LocalImages = @{}; $script:Pushed = @(); $script:Cmds = @(); $script:OnPush = $null
            $script:VerifiedDeploymentDigests = @{}
            $script:UnknownRoots = @()
        }
        function Get-FipRecords { param($Dir) return @(Get-ChildItem -LiteralPath $Dir -Filter 'fresh-install-provenance-*.json' -File -ErrorAction SilentlyContinue) }
        function Set-FipFault {
            param($Case)
            switch ($Case) {
                'not ready' { $script:Deployments['api-gateway'].status.readyReplicas = 0 }
                'generation not observed' { $script:Deployments['api-gateway'].status.observedGeneration = 1 }
                'no uid' { $script:Deployments['api-gateway'].metadata.uid = '' }
                'wrong namespace' { $script:Deployments['api-gateway'].metadata.namespace = 'other' }
                'no selector' { $script:Deployments['api-gateway'].spec.selector.matchLabels = $null }
                'pod count mismatch' { $script:Pods['api-gateway'] = @() }
                'pod not running' { $script:Pods['api-gateway'][0].status.phase = 'Pending' }
                'pod has no imageID digest' { $script:Pods['api-gateway'][0].status.containerStatuses[0].imageID = '' }
                'unexpected repository' { $script:Deployments['api-gateway'].spec.template.spec.containers[0].image = 'evil.example/ai-investment/api-gateway:dev-1' }
                'mutable latest tag' { $script:Deployments['api-gateway'].spec.template.spec.containers[0].image = 'localhost:5001/ai-investment/api-gateway:latest' }
                'deployment recreated (UID)' { $script:Deployments['api-gateway'].metadata.uid = 'new-uid' }
                'deployment spec changed (generation)' { $script:Deployments['api-gateway'].metadata.generation = 3; $script:Deployments['api-gateway'].status.observedGeneration = 3 }
                'image tag changed' { $script:Deployments['api-gateway'].spec.template.spec.containers[0].image = 'localhost:5001/ai-investment/api-gateway:dev-20261107-999999' }
                'pod replaced' { $script:Pods['api-gateway'][0].metadata.uid = 'replaced' }
                'runtime image changed' { $script:Pods['api-gateway'][0].status.containerStatuses[0].imageID = "x@$script:Other" }
                'container restarted' { $script:Pods['api-gateway'][0].status.containerStatuses[0].restartCount = 1 }
                default { throw "Unknown fault case: $Case" }
            }
        }
        function Set-FipRecordFault {
            param($Record, $Case)
            switch ($Case) {
                'wrong kind' { $Record.kind = 'rollback-baseline-candidate' }
                'wrong schemaVersion' { $Record.schemaVersion = 2 }
                'wrong kube context' { $Record.kubeContext = 'k3d-other' }
                'wrong namespace' { $Record.namespace = 'default' }
                'bad timestamp' { $Record.recordedAtUtc = 'yesterday' }
                'no components' { $Record.components = $null }
                'foreign repository' { $Record.components['api-gateway'].containers['api-gateway'].image = 'evil.example:5000/ai-investment/api-gateway@sha256:' + ('1' * 64) }
                'tag instead of digest' { $Record.components['api-gateway'].containers['api-gateway'].image = 'ai-investment-registry:5000/ai-investment/api-gateway:dev-1' }
                'other component repository' { $Record.components['api-gateway'].containers['api-gateway'].image = 'ai-investment-registry:5000/ai-investment/frontend@sha256:' + ('1' * 64) }
                default { throw "Unknown record fault: $Case" }
            }
        }
        function Write-FipRecord {
            # Writes a record exactly as the recorder would, but from fixture
            # values, so use-time tests can tamper with any field.
            param($Dir, $Name, $DeploymentImage, $Image, $Uid = $null, $Fault = $null, $RecordedAt = $null, $FileName = $null)
            if (-not $Uid) { $Uid = "dep-uid-$Name" }
            if (-not $RecordedAt) { $RecordedAt = [DateTime]::UtcNow.ToString('o') }
            $containers = [ordered]@{}
            $containers[$Name] = [ordered]@{ deploymentImage = $DeploymentImage; referenceKind = 'tag'; tag = $script:Tag; image = $Image }
            if ($Name -eq 'research-engine') { $containers['wait-for-research-migrations'] = [ordered]@{ deploymentImage = $DeploymentImage; referenceKind = 'tag'; tag = $script:Tag; image = $Image } }
            $record = [ordered]@{
                schemaVersion = 1; kind = 'fresh-install-image-provenance'; recordedAtUtc = $RecordedAt
                kubeContext = 'k3d-ai-investment-dev'; namespace = 'ai-investment'; published = @()
                components = [ordered]@{ $Name = [ordered]@{ deploymentUid = $Uid; deploymentGeneration = 2; containers = $containers } }
            }
            if ($Fault) { Set-FipRecordFault -Record $record -Case $Fault }
            if (-not $FileName) { $FileName = 'fresh-install-provenance-' + [guid]::NewGuid().ToString('N') + '.json' }
            $path = Join-Path $Dir $FileName
            $record | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $path -Encoding ASCII
            return $path
        }
    }

    BeforeEach {
        $script:TestRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('fiptest-' + [guid]::NewGuid().ToString('N'))
        $script:RuntimeDir = Join-Path $script:TestRoot '.tmp'
        New-Item -ItemType Directory -Path $script:RuntimeDir -Force | Out-Null
        Initialize-FipWorld
        Mock Get-VerifiedRegistryImage {
            param($Name, $Reference)
            $script:RegistryCalls += "${Name}@$Reference"
            if ($script:RegistryFailure) { throw $script:RegistryFailure }
            $root = if ($Reference -like 'sha256:*') { $Reference } elseif ($script:TagMap.ContainsKey("${Name}:$Reference")) { $script:TagMap["${Name}:$Reference"] } else { throw 'Manifest unavailable' }
            if ($root -in @($script:UnknownRoots)) { throw 'Manifest unavailable' }
            $image = "ai-investment-registry:5000/ai-investment/$Name@$root"
            $script:VerifiedDeploymentDigests[$image] = @($root) + @($script:GraphExtra)
            return $image
        }
        Mock Invoke-DeploymentKubectl {
            param([string[]]$Arguments)
            if ($Arguments -contains '--raw=/readyz') { return $script:Ready }
            if ($Arguments[0] -eq 'get' -and $Arguments[1] -eq 'deployment') { return ($script:Deployments[$Arguments[2]] | ConvertTo-Json -Depth 20) }
            if ($Arguments[0] -eq 'get' -and $Arguments[1] -eq 'pods') {
                $n = $Arguments[3].Split('=')[1]
                $script:PodQueries[$n] = 1 + [int]$script:PodQueries[$n]
                $list = if ($script:PodQueries[$n] -ge 2 -and $script:AltPods.ContainsKey($n)) { $script:AltPods[$n] } else { $script:Pods[$n] }
                return ([ordered]@{ items = @($list) } | ConvertTo-Json -Depth 20)
            }
            throw "Unexpected kubectl call: $($Arguments -join ' ')"
        }
        Mock Invoke-DeploymentCommand {
            param($Program, [string[]]$Arguments)
            $script:Cmds += , (@($Program) + $Arguments)
            if ($Program -eq 'docker' -and $Arguments[0] -eq 'image' -and $Arguments[1] -eq 'inspect') {
                if ($script:LocalImages.ContainsKey($Arguments[-1])) { return $script:LocalImages[$Arguments[-1]] }
                throw 'docker failed: No such image'
            }
            if ($Program -eq 'docker' -and $Arguments[0] -eq 'tag') { return }
            if ($Program -eq 'docker' -and $Arguments[0] -eq 'push') { $script:Pushed += $Arguments[1]; if ($script:OnPush) { & $script:OnPush $Arguments[1] }; return }
            throw "Unexpected command: $Program $($Arguments -join ' ')"
        }
    }

    AfterEach {
        if (Test-Path -LiteralPath $script:TestRoot) { Remove-Item -LiteralPath $script:TestRoot -Recurse -Force -ErrorAction SilentlyContinue }
    }

    Context 'Get-RegistryManifestPresence (only HTTP 404 means "unavailable")' {
        BeforeEach {
            $script:ApiStatus = 200; $script:ApiFailure = $null; $script:ManifestStatus = 200; $script:ManifestThrowStatus = $null; $script:ManifestThrowPlain = $null; $script:WebCalls = @()
            Mock Invoke-WebRequest {
                param($Uri, $Method)
                $script:WebCalls += "$Method $Uri"
                if ("$Uri" -like '*/v2/') {
                    if ($script:ApiFailure) { throw $script:ApiFailure }
                    return [pscustomobject]@{ StatusCode = $script:ApiStatus }
                }
                if ($script:ManifestThrowStatus) {
                    $ex = [System.Exception]::new("HTTP $($script:ManifestThrowStatus)")
                    Add-Member -InputObject $ex -NotePropertyName Response -NotePropertyValue ([pscustomobject]@{ StatusCode = $script:ManifestThrowStatus })
                    throw $ex
                }
                if ($script:ManifestThrowPlain) { throw $script:ManifestThrowPlain }
                return [pscustomobject]@{ StatusCode = $script:ManifestStatus }
            }
        }
        It 'returns Present for HTTP 200' {
            Get-RegistryManifestPresence -Name 'api-gateway' -Reference $script:Root | Should -Be 'Present'
        }
        It 'returns NotFound for an HTTP 404 manifest response' {
            $script:ManifestThrowStatus = 404
            Get-RegistryManifestPresence -Name 'api-gateway' -Reference $script:Root | Should -Be 'NotFound'
        }
        It 'throws for every other HTTP failure: <_>' -ForEach @(400, 401, 403, 405, 429, 500, 502, 503) {
            $script:ManifestThrowStatus = $_
            { Get-RegistryManifestPresence -Name 'api-gateway' -Reference $script:Root } | Should -Throw '*Unexpected registry failure*'
        }
        It 'throws when there is no HTTP response at all (timeout, refused connection)' {
            $script:ManifestThrowPlain = 'The operation has timed out'
            { Get-RegistryManifestPresence -Name 'api-gateway' -Reference $script:Root } | Should -Throw '*Unexpected registry failure*'
        }
        It 'throws for a non-200 and non-404 success-style status' {
            $script:ManifestStatus = 204
            { Get-RegistryManifestPresence -Name 'api-gateway' -Reference $script:Root } | Should -Throw '*Unexpected registry HTTP 204*'
        }
        It 'never interprets a 404 when the registry API itself is unhealthy' {
            $script:ApiFailure = 'connection refused'; $script:ManifestThrowStatus = 404
            { Get-RegistryManifestPresence -Name 'api-gateway' -Reference $script:Root } | Should -Throw '*health check failed*'
            @($script:WebCalls | Where-Object { $_ -like '*manifests*' }).Count | Should -Be 0
        }
        It 'refuses a registry API that answers anything but HTTP 200' {
            $script:ApiStatus = 503
            { Get-RegistryManifestPresence -Name 'api-gateway' -Reference $script:Root } | Should -Throw '*health check returned HTTP 503*'
        }
        It 'rejects a malformed reference and an unknown component before any request' {
            { Get-RegistryManifestPresence -Name 'api-gateway' -Reference 'bad ref;x' } | Should -Throw '*Invalid image reference*'
            { Get-RegistryManifestPresence -Name 'other' -Reference $script:Root } | Should -Throw
            $script:WebCalls.Count | Should -Be 0
        }
        It 'only ever issues read-only requests (GET /v2/, HEAD manifest)' {
            Get-RegistryManifestPresence -Name 'frontend' -Reference $script:Tag | Out-Null
            @($script:WebCalls | Where-Object { $_ -notmatch '^(Get|Head) ' }).Count | Should -Be 0
        }
    }

    Context 'Resolve-RollbackBaselineRegistryImage' {
        It 'resolves an available baseline through the unchanged full graph verification' {
            Mock Get-RegistryManifestPresence { 'Present' }
            $r = Resolve-RollbackBaselineRegistryImage -Name 'api-gateway' -Label 'api-gateway' -Digest $script:Root
            $r.Available | Should -BeTrue
            $r.Image | Should -Be (Get-FipImage 'api-gateway')
            Should -Invoke Get-VerifiedRegistryImage -Times 1 -Exactly
        }
        It 'reports an HTTP 404 baseline as unavailable without calling graph verification or inventing an image' {
            Mock Get-RegistryManifestPresence { 'NotFound' }
            $r = Resolve-RollbackBaselineRegistryImage -Name 'api-gateway' -Label 'api-gateway' -Digest $script:Root
            $r.Available | Should -BeFalse
            $r.Image | Should -BeNullOrEmpty
            $r.Digest | Should -Be $script:Root
            Should -Invoke Get-VerifiedRegistryImage -Times 0 -Exactly
        }
        It 'throws for a malformed baseline digest before any registry request: <Case>' -ForEach @(
            @{ Case = 'null'; Digest = $null }, @{ Case = 'empty'; Digest = '' }, @{ Case = 'no prefix'; Digest = ('a' * 64) },
            @{ Case = 'short'; Digest = 'sha256:abc' }, @{ Case = 'uppercase'; Digest = ('sha256:' + ('A' * 64)) }, @{ Case = 'tag'; Digest = 'latest' }
        ) {
            Mock Get-RegistryManifestPresence { throw 'must not be reached' }
            { Resolve-RollbackBaselineRegistryImage -Name 'api-gateway' -Label 'api-gateway' -Digest $Digest } | Should -Throw '*valid sha256 digest*'
            Should -Invoke Get-RegistryManifestPresence -Times 0 -Exactly
        }
        It 'propagates a non-404 probe failure' {
            Mock Get-RegistryManifestPresence { throw 'Unexpected registry failure probing x (HTTP status: 500)' }
            { Resolve-RollbackBaselineRegistryImage -Name 'api-gateway' -Label 'api-gateway' -Digest $script:Root } | Should -Throw '*HTTP status: 500*'
        }
        It 'propagates a digest mismatch / graph failure for a manifest that EXISTS' {
            Mock Get-RegistryManifestPresence { 'Present' }
            $script:RegistryFailure = 'Manifest digest mismatch'
            { Resolve-RollbackBaselineRegistryImage -Name 'api-gateway' -Label 'api-gateway' -Digest $script:Root } | Should -Throw '*digest mismatch*'
        }
        It 'labels an init-container failure with the label, not the component' {
            Mock Get-RegistryManifestPresence { 'Present' }
            { Resolve-RollbackBaselineRegistryImage -Name 'research-engine' -Label "init container 'wait-for-research-migrations'" -Digest 'nope' } | Should -Throw "*init container 'wait-for-research-migrations'*"
        }
    }

    Context 'Get-RollbackBaselineAvailability (an unavailable image is never an executable rollback target)' {
        It 'reports unavailable components as NOT executable and available ones as executable, without modifying the baseline' {
            Mock Get-ApprovedRollbackBaseline {
                [pscustomobject]@{ BaselineVersion = 11; Components = @{ 'api-gateway' = ('sha256:' + ('a' * 64)); 'research-engine' = ('sha256:' + ('b' * 64)); 'portfolio-service' = ('sha256:' + ('c' * 64)); 'frontend' = ('sha256:' + ('d' * 64)) } }
            }
            Mock Get-RegistryManifestPresence { if ($Name -eq 'frontend') { 'Present' } else { 'NotFound' } }
            $rows = Get-RollbackBaselineAvailability -ProjectRoot $script:TestRoot
            ($rows | Where-Object Component -eq 'api-gateway').ExecutableRollbackTarget | Should -BeFalse
            ($rows | Where-Object Component -eq 'frontend').ExecutableRollbackTarget | Should -BeTrue
            @($rows | Where-Object { $_.BaselineVersion -ne 11 }).Count | Should -Be 0
            @(Get-ChildItem -LiteralPath $script:TestRoot -Recurse -File).Count | Should -Be 0
        }
    }

    Context 'ConvertFrom-FreshInstallImageReference' {
        It 'parses an imported tag' {
            $r = ConvertFrom-FreshInstallImageReference -Name 'frontend' -Image (Get-FipLocalTagImage 'frontend')
            $r.Kind | Should -Be 'tag'; $r.Tag | Should -Be $script:Tag
        }
        It 'parses a registry digest' {
            $r = ConvertFrom-FreshInstallImageReference -Name 'frontend' -Image (Get-FipImage 'frontend')
            $r.Kind | Should -Be 'digest'; $r.Reference | Should -Be $script:Root
        }
        It 'rejects: <_>' -ForEach @(
            'localhost:5001/ai-investment/frontend:latest', 'localhost:5001/ai-investment/frontend', 'docker.io/library/frontend:dev-1',
            'localhost:5001/ai-investment/api-gateway:dev-1', 'evil.example:5000/ai-investment/frontend:dev-1',
            'localhost:5001/ai-investment/frontend:dev-1@sha256:1111111111111111111111111111111111111111111111111111111111111111',
            'localhost:5001/ai-investment/frontend@sha256:abc', 'localhost:5001/ai-investment/frontend@sha256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA', ''
        ) {
            { ConvertFrom-FreshInstallImageReference -Name 'frontend' -Image $_ } | Should -Throw
        }
    }

    Context 'workload snapshots and the before/after comparison' {
        It 'captures Deployment UID and every Pod identity for a settled workload' {
            $s = Get-FreshInstallWorkloadSnapshot -Name 'api-gateway'
            $s.Uid | Should -Be 'dep-uid-api-gateway'
            $s.Containers['api-gateway'].Kind | Should -Be 'tag'
            $s.Containers['api-gateway'].Pods[0].digest | Should -Be $script:Root
            $s.Containers['api-gateway'].Pods[0].uid | Should -Be 'pod-uid-api-gateway'
        }
        It 'captures the research-engine migration-wait init container as its own entry' {
            $s = Get-FreshInstallWorkloadSnapshot -Name 'research-engine'
            ($s.Containers.Keys | Sort-Object) -join ',' | Should -Be 'research-engine,wait-for-research-migrations'
            $s.Containers['wait-for-research-migrations'].IsInit | Should -BeTrue
        }
        It 'ignores terminating pods, as the rest of the deployment path does' {
            $tag = Get-FipLocalTagImage 'api-gateway'
            $script:Pods['api-gateway'] = @(
                (New-FipPod -Name 'api-gateway' -Image $tag -ImageId "x@$script:Root"),
                (New-FipPod -Name 'api-gateway' -Image $tag -ImageId "x@$script:Other" -PodUid 'old' -Terminating))
            (Get-FreshInstallWorkloadSnapshot -Name 'api-gateway').Containers['api-gateway'].Pods.Count | Should -Be 1
        }
        It 'fails closed for an unsettled or inconsistent workload: <Case>' -ForEach @(
            @{ Case = 'not ready' },
            @{ Case = 'generation not observed' },
            @{ Case = 'no uid' },
            @{ Case = 'wrong namespace' },
            @{ Case = 'no selector' },
            @{ Case = 'pod count mismatch' },
            @{ Case = 'pod not running' },
            @{ Case = 'pod has no imageID digest' },
            @{ Case = 'unexpected repository' },
            @{ Case = 'mutable latest tag' }
        ) {
            Set-FipFault -Case $Case
            { Get-FreshInstallWorkloadSnapshot -Name 'api-gateway' } | Should -Throw
        }
        It 'accepts an identical before/after pair' {
            $a = Get-FreshInstallWorkloadSnapshot -Name 'research-engine'
            $b = Get-FreshInstallWorkloadSnapshot -Name 'research-engine'
            { Compare-FreshInstallWorkloadSnapshot -Before $a -After $b } | Should -Not -Throw
        }
        It 'detects any change in the workload: <Case>' -ForEach @(
            @{ Case = 'deployment recreated (UID)' },
            @{ Case = 'deployment spec changed (generation)' },
            @{ Case = 'image tag changed' },
            @{ Case = 'pod replaced' },
            @{ Case = 'runtime image changed' },
            @{ Case = 'container restarted' }
        ) {
            $a = Get-FreshInstallWorkloadSnapshot -Name 'api-gateway'
            Set-FipFault -Case $Case
            $b = Get-FreshInstallWorkloadSnapshot -Name 'api-gateway'
            { Compare-FreshInstallWorkloadSnapshot -Before $a -After $b } | Should -Throw '*changed during provenance recording*'
        }
    }

    Context 'Assert-FreshInstallContainerVerified' {
        It 'returns the verified image when the tag, its root digest and every pod agree' {
            $c = (Get-FreshInstallWorkloadSnapshot -Name 'api-gateway').Containers['api-gateway']
            Assert-FreshInstallContainerVerified -Name 'api-gateway' -Container $c | Should -Be (Get-FipImage 'api-gateway')
        }
        It 'accepts a pod that reports the image CONFIG digest (classic Docker store), as Assert-VerifiedPodImage does' {
            $script:Pods['api-gateway'][0].status.containerStatuses[0].imageID = "sha256:$('2' * 64)"
            $c = (Get-FreshInstallWorkloadSnapshot -Name 'api-gateway').Containers['api-gateway']
            { Assert-FreshInstallContainerVerified -Name 'api-gateway' -Container $c } | Should -Not -Throw
        }
        It 'rejects a pod whose runtime digest is not in the verified graph' {
            $script:Pods['api-gateway'][0].status.containerStatuses[0].imageID = "x@$script:Other"
            $c = (Get-FreshInstallWorkloadSnapshot -Name 'api-gateway').Containers['api-gateway']
            { Assert-FreshInstallContainerVerified -Name 'api-gateway' -Container $c } | Should -Throw '*Pod digest not in verified OCI image graph*'
        }
        It 'rejects a layer digest posing as a pod image ID (layers are not part of the identity set)' {
            $script:GraphExtra = @($script:Config)
            $script:Pods['api-gateway'][0].status.containerStatuses[0].imageID = "x@sha256:$('3' * 64)"
            $c = (Get-FreshInstallWorkloadSnapshot -Name 'api-gateway').Containers['api-gateway']
            { Assert-FreshInstallContainerVerified -Name 'api-gateway' -Container $c } | Should -Throw '*Pod digest*'
        }
        It 'rejects an image that resolves to something other than the expected image' {
            $c = (Get-FreshInstallWorkloadSnapshot -Name 'api-gateway').Containers['api-gateway']
            { Assert-FreshInstallContainerVerified -Name 'api-gateway' -Container $c -ExpectedImage (Get-FipImage 'api-gateway' $script:Other) } | Should -Throw "*not the expected*"
        }
        It 'rejects a tag that does not resolve in the registry' {
            $script:TagMap.Remove("api-gateway:$script:Tag")
            $c = (Get-FreshInstallWorkloadSnapshot -Name 'api-gateway').Containers['api-gateway']
            { Assert-FreshInstallContainerVerified -Name 'api-gateway' -Container $c } | Should -Throw '*Manifest unavailable*'
        }
        It 'propagates any registry verification failure' {
            $c = (Get-FreshInstallWorkloadSnapshot -Name 'api-gateway').Containers['api-gateway']
            $script:RegistryFailure = 'Config digest mismatch'
            { Assert-FreshInstallContainerVerified -Name 'api-gateway' -Container $c } | Should -Throw '*Config digest mismatch*'
        }
    }

    Context 'Get-VerifiedFreshInstallProvenance (a record is only a pointer; everything is re-verified)' {
        BeforeEach {
            $script:Name = 'api-gateway'
            $script:Dep = New-FipDeployment -Name $script:Name -Image (Get-FipLocalTagImage $script:Name) | ConvertTo-Json -Depth 20 | ConvertFrom-Json
            $script:Good = Get-FipImage $script:Name
            function Invoke-Verify { return Get-VerifiedFreshInstallProvenance -RuntimeDir $script:RuntimeDir -Name $script:Name -ContainerName $script:Name -VerifiedImage $script:Good -Deployment $script:Dep }
        }
        It 'returns a summary when the record re-verifies against registry, deployment and pods' {
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $script:Good | Out-Null
            $r = Invoke-Verify
            $r | Should -Not -BeNullOrEmpty
            $r.Image | Should -Be $script:Good
        }
        It 'returns nothing when no record exists, or the runtime directory is missing' {
            Invoke-Verify | Should -BeNullOrEmpty
            Remove-Item -LiteralPath $script:RuntimeDir -Recurse -Force
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'does not trust a record that claims a different image than the one verified as running' {
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image (Get-FipImage $script:Name $script:Other) | Out-Null
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'does not trust a record for a recreated Deployment (different UID, i.e. a different install)' {
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $script:Good -Uid 'some-older-install' | Out-Null
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'fails closed when the Deployment image tag changed since recording' {
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage 'localhost:5001/ai-investment/api-gateway:dev-20261101-000000' -Image $script:Good | Out-Null
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'fails closed when the tag now resolves to a different root digest than recorded' {
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $script:Good | Out-Null
            $script:TagMap["api-gateway:$script:Tag"] = $script:Other
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'fails closed when a live pod runs a digest outside the verified graph' {
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $script:Good | Out-Null
            $script:Pods[$script:Name][0].status.containerStatuses[0].imageID = "x@$script:Other"
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'fails closed when the Deployment is not settled' {
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $script:Good | Out-Null
            $script:Dep.status.readyReplicas = 0
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'fails closed on any registry error' {
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $script:Good | Out-Null
            $script:RegistryFailure = 'Missing or incomplete image blob'
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'a self-consistent but unverified record is worthless: an unknown root digest is rejected by the registry' {
            $script:UnknownRoots = @($script:Root)
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $script:Good | Out-Null
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'ignores malformed or foreign records: <Case>' -ForEach @(
            @{ Case = 'not JSON'; Raw = '{ nope' },
            @{ Case = 'wrong kind' },
            @{ Case = 'wrong schemaVersion' },
            @{ Case = 'wrong kube context' },
            @{ Case = 'wrong namespace' },
            @{ Case = 'bad timestamp' },
            @{ Case = 'no components' },
            @{ Case = 'foreign repository' },
            @{ Case = 'tag instead of digest' },
            @{ Case = 'other component repository' }
        ) {
            if ($Raw) {
                Set-Content -LiteralPath (Join-Path $script:RuntimeDir 'fresh-install-provenance-bad.json') -Value $Raw -Encoding ASCII
            } else {
                Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $script:Good -Fault $Case | Out-Null
            }
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'ignores a record that only covers a different component' {
            Write-FipRecord -Dir $script:RuntimeDir -Name 'frontend' -DeploymentImage (Get-FipLocalTagImage 'frontend') -Image (Get-FipImage 'frontend') | Out-Null
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'one bad record cannot block or grant trust: a later good record still verifies' {
            Set-Content -LiteralPath (Join-Path $script:RuntimeDir 'fresh-install-provenance-aaa.json') -Value '{ nope' -Encoding ASCII
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $script:Good | Out-Null
            Invoke-Verify | Should -Not -BeNullOrEmpty
        }
        It 'does not read promotion-evidence files as provenance' {
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $script:Good -FileName 'rollback-baseline-candidate-x.json' | Out-Null
            Invoke-Verify | Should -BeNullOrEmpty
        }
        It 'verifies the init container independently of the main container' {
            $script:Name = 'research-engine'
            $dep = New-FipDeployment -Name 'research-engine' -Image (Get-FipLocalTagImage 'research-engine') | ConvertTo-Json -Depth 20 | ConvertFrom-Json
            Write-FipRecord -Dir $script:RuntimeDir -Name 'research-engine' -DeploymentImage (Get-FipLocalTagImage 'research-engine') -Image (Get-FipImage 'research-engine') | Out-Null
            Get-VerifiedFreshInstallProvenance -RuntimeDir $script:RuntimeDir -Name 'research-engine' -ContainerName 'wait-for-research-migrations' -VerifiedImage (Get-FipImage 'research-engine') -Deployment $dep | Should -Not -BeNullOrEmpty
            $script:Pods['research-engine'][0].status.initContainerStatuses[0].imageID = "x@$script:Other"
            Get-VerifiedFreshInstallProvenance -RuntimeDir $script:RuntimeDir -Name 'research-engine' -ContainerName 'wait-for-research-migrations' -VerifiedImage (Get-FipImage 'research-engine') -Deployment $dep | Should -BeNullOrEmpty
            Get-VerifiedFreshInstallProvenance -RuntimeDir $script:RuntimeDir -Name 'research-engine' -ContainerName 'research-engine' -VerifiedImage (Get-FipImage 'research-engine') -Deployment $dep | Should -Not -BeNullOrEmpty
        }
    }

    Context 'Test-FreshInstallPromotionChain and Resolve-UnavailableBaselineTrust' {
        BeforeEach {
            $script:Name = 'api-gateway'
            $script:Uid = 'dep-uid-api-gateway'
            $script:A = Get-FipImage $script:Name ('sha256:' + ('a' * 64))
            $script:B = Get-FipImage $script:Name ('sha256:' + ('b' * 64))
            $script:C = Get-FipImage $script:Name ('sha256:' + ('c' * 64))
            $script:T0 = [DateTime]::UtcNow.AddHours(-10)
            function Write-FipAnchor { param($Image = $script:A, $Uid = $script:Uid, $At = $script:T0)
                Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image $Image -Uid $Uid -RecordedAt $At.ToString('o') | Out-Null }
            function Write-FipPromotion { param($Tag, $Promoted, $Previous, $Hours, [switch]$NoCandidate, [switch]$NoRollback)
                if (-not $NoCandidate) {
                    ([ordered]@{ schemaVersion = 1; tag = $Tag; recordedAtUtc = $script:T0.AddHours($Hours).ToString('o'); names = @($script:Name); images = [ordered]@{ $script:Name = $Promoted }; initImages = [ordered]@{} } |
                        ConvertTo-Json -Depth 6) | Set-Content -LiteralPath (Join-Path $script:RuntimeDir "rollback-baseline-candidate-$Tag.json") -Encoding ASCII
                }
                if (-not $NoRollback) {
                    ([ordered]@{ $script:Name = $Previous } | ConvertTo-Json) | Set-Content -LiteralPath (Join-Path $script:RuntimeDir "rollback-$Tag.json") -Encoding ASCII
                }
            }
            function Test-Chain { param($Tag, $Running, $Uid = $script:Uid)
                return Test-FreshInstallPromotionChain -RuntimeDir $script:RuntimeDir -Name $script:Name -ContainerName $script:Name -LiveDeploymentUid $Uid -PromotionTag $Tag -RunningImage $Running }
        }
        It 'accepts a one-link chain: fresh-install image A -> promotion p1 (B), running B' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1
            Test-Chain 'p1' $script:B | Should -BeTrue
        }
        It 'accepts a two-link chain A -> B -> C' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1; Write-FipPromotion -Tag 'p2' -Promoted $script:C -Previous $script:B -Hours 2
            Test-Chain 'p2' $script:C | Should -BeTrue
        }
        It 'rejects when the candidate promotes a different image than the one running' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1
            Test-Chain 'p1' $script:C | Should -BeFalse
        }
        It 'rejects when the rollback file (the link to the predecessor) is missing' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1 -NoRollback
            Test-Chain 'p1' $script:B | Should -BeFalse
        }
        It 'rejects when the candidate file is missing' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1 -NoCandidate
            Test-Chain 'p1' $script:B | Should -BeFalse
        }
        It 'rejects when an INTERMEDIATE promotion (p1) is missing from a two-link chain' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p2' -Promoted $script:C -Previous $script:B -Hours 2
            Test-Chain 'p2' $script:C | Should -BeFalse
        }
        It 'rejects when the intermediate promotion has no rollback file' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1 -NoRollback; Write-FipPromotion -Tag 'p2' -Promoted $script:C -Previous $script:B -Hours 2
            Test-Chain 'p2' $script:C | Should -BeFalse
        }
        It 'rejects when the predecessor recorded by a link does not match the anchor image' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:C -Hours 1
            Test-Chain 'p1' $script:B | Should -BeFalse
        }
        It 'rejects when the candidate tag field does not match its file name' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1
            Copy-Item (Join-Path $script:RuntimeDir 'rollback-baseline-candidate-p1.json') (Join-Path $script:RuntimeDir 'rollback-baseline-candidate-p9.json')
            Copy-Item (Join-Path $script:RuntimeDir 'rollback-p1.json') (Join-Path $script:RuntimeDir 'rollback-p9.json')
            Test-Chain 'p9' $script:B | Should -BeFalse
        }
        It 'revocation: removing an image from the registry breaks the chain at that link' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1; Write-FipPromotion -Tag 'p2' -Promoted $script:C -Previous $script:B -Hours 2
            $script:UnknownRoots = @('sha256:' + ('b' * 64))
            Test-Chain 'p2' $script:C | Should -BeFalse
        }
        It 'revocation: removing the anchor image from the registry breaks the chain' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1
            $script:UnknownRoots = @('sha256:' + ('a' * 64))
            Test-Chain 'p1' $script:B | Should -BeFalse
        }
        It 'revocation: deleting or moving the fresh-install record breaks the chain' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1
            Test-Chain 'p1' $script:B | Should -BeTrue
            Get-ChildItem -LiteralPath $script:RuntimeDir -Filter 'fresh-install-provenance-*.json' | Remove-Item
            Test-Chain 'p1' $script:B | Should -BeFalse
        }
        It 'revocation: a recreated Deployment (new UID, i.e. a new installation) breaks the chain' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1
            Test-Chain 'p1' $script:B 'new-installation-uid' | Should -BeFalse
        }
        It 'rejects an anchor recorded AFTER the promotion it would vouch for' {
            Write-FipAnchor -At $script:T0.AddHours(5); Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1
            Test-Chain 'p1' $script:B | Should -BeFalse
        }
        It 'rejects a predecessor promotion that is NEWER than its successor' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 3; Write-FipPromotion -Tag 'p2' -Promoted $script:C -Previous $script:B -Hours 2
            Test-Chain 'p2' $script:C | Should -BeFalse
        }
        It 'rejects an ambiguous chain (two different promotions produced the same predecessor image)' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1; Write-FipPromotion -Tag 'p1b' -Promoted $script:B -Previous $script:A -Hours 1.5
            Write-FipPromotion -Tag 'p2' -Promoted $script:C -Previous $script:B -Hours 2
            Test-Chain 'p2' $script:C | Should -BeFalse
        }
        It 'rejects a cycle without an anchor' {
            Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:C -Hours 1; Write-FipPromotion -Tag 'p2' -Promoted $script:C -Previous $script:B -Hours 1
            Test-Chain 'p2' $script:C | Should -BeFalse
        }
        It 'rejects foreign-repository, tag-form and malformed references in a link: <Case>' -ForEach @(
            @{ Case = 'foreign repo'; Prev = 'evil.example:5000/ai-investment/api-gateway@sha256:' + ('a' * 64) },
            @{ Case = 'tag form'; Prev = 'ai-investment-registry:5000/ai-investment/api-gateway:dev-1' },
            @{ Case = 'other component'; Prev = 'ai-investment-registry:5000/ai-investment/frontend@sha256:' + ('a' * 64) },
            @{ Case = 'empty'; Prev = '' }
        ) {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $Prev -Hours 1
            Test-Chain 'p1' $script:B | Should -BeFalse
        }
        It 'rejects promotion tags that are not plain tags (no path traversal)' {
            Write-FipAnchor
            Test-Chain '..\evil' $script:B | Should -BeFalse
            Test-Chain 'a/b' $script:B | Should -BeFalse
        }
        It 'rejects a registry error anywhere in the chain' {
            Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:B -Previous $script:A -Hours 1
            $script:RegistryFailure = 'Missing or incomplete image blob'
            Test-Chain 'p1' $script:B | Should -BeFalse
        }

        It 'Resolve: reports fresh-install-provenance when the exact running image is proven directly' {
            $dep = New-FipDeployment -Name $script:Name -Image (Get-FipLocalTagImage $script:Name) | ConvertTo-Json -Depth 20 | ConvertFrom-Json
            Write-FipRecord -Dir $script:RuntimeDir -Name $script:Name -DeploymentImage (Get-FipLocalTagImage $script:Name) -Image (Get-FipImage $script:Name) | Out-Null
            (Resolve-UnavailableBaselineTrust -RuntimeDir $script:RuntimeDir -Name $script:Name -ContainerName $script:Name -VerifiedImage (Get-FipImage $script:Name) -Deployment $dep -BaselineDigest $script:Other).Basis | Should -Be 'fresh-install-provenance'
        }
        Context 'promotion route' {
            BeforeEach {
                # Post-promotion state: Deployment digest-pinned to C, pods running C.
                $script:Croot = 'sha256:' + ('c' * 64)
                $script:Deployments[$script:Name].spec.template.spec.containers[0].image = $script:C
                $script:Pods[$script:Name][0].status.containerStatuses[0].image = $script:C
                $script:Pods[$script:Name][0].status.containerStatuses[0].imageID = "x@$script:Croot"
                $script:Dep = $script:Deployments[$script:Name] | ConvertTo-Json -Depth 20 | ConvertFrom-Json
                Write-FipAnchor; Write-FipPromotion -Tag 'p1' -Promoted $script:C -Previous $script:A -Hours 1
                function Invoke-Resolve { param($Image = $script:C, $Tag = 'p1', $PromotionImage = $script:C, $Main = $null)
                    return Resolve-UnavailableBaselineTrust -RuntimeDir $script:RuntimeDir -Name $script:Name -ContainerName $script:Name -VerifiedImage $Image -Deployment $script:Dep -PromotionImage $PromotionImage -PromotionTag $Tag -MainVerifiedImage $Main -BaselineDigest $script:Other }
            }
            It 'accepts promotion evidence with a complete chain, a digest-pinned live container and matching pods' {
                (Invoke-Resolve).Basis | Should -Be 'promotion-evidence-chained-to-fresh-install-provenance'
            }
            It 'rejects when the chain is broken' {
                Remove-Item (Join-Path $script:RuntimeDir 'rollback-p1.json')
                { Invoke-Resolve } | Should -Throw '*unestablished*NOT a rollback target*'
            }
            It 'rejects when no promotion tag is available' {
                { Invoke-Resolve -Tag $null } | Should -Throw '*unestablished*'
            }
            It 'rejects when the promotion image differs from the running image' {
                { Invoke-Resolve -PromotionImage $script:B } | Should -Throw '*unestablished*'
            }
            It 'rejects when the live container is referenced by a mutable tag, even if the registry resolves it' {
                $script:Deployments[$script:Name].spec.template.spec.containers[0].image = Get-FipLocalTagImage $script:Name
                $script:Dep = $script:Deployments[$script:Name] | ConvertTo-Json -Depth 20 | ConvertFrom-Json
                { Invoke-Resolve } | Should -Throw '*unestablished*'
            }
            It 'rejects when a live pod runs something outside the verified graph' {
                $script:Pods[$script:Name][0].status.containerStatuses[0].imageID = "x@$script:Other"
                { Invoke-Resolve } | Should -Throw '*unestablished*'
            }
            It 'rejects when the Deployment is not settled' {
                $script:Dep.status.readyReplicas = 0
                { Invoke-Resolve } | Should -Throw '*unestablished*'
            }
            It 'throws with the unavailable baseline named as NOT a rollback target when nothing at all exists' {
                Get-ChildItem -LiteralPath $script:RuntimeDir | Remove-Item
                { Invoke-Resolve } | Should -Throw '*HTTP 404*unestablished*NOT a rollback target*'
            }
        }
        It 'Resolve: the init container may use the promotion route only with the SAME image as the main container' {
            $n = 'research-engine'
            $script:Name = $n
            $c = Get-FipImage $n ('sha256:' + ('c' * 64))
            $a = Get-FipImage $n ('sha256:' + ('a' * 64))
            $script:Deployments[$n].spec.template.spec.containers[0].image = $c
            $script:Deployments[$n].spec.template.spec.initContainers[0].image = $c
            foreach ($st in @($script:Pods[$n][0].status.containerStatuses[0], $script:Pods[$n][0].status.initContainerStatuses[0])) { $st.image = $c; $st.imageID = "x@sha256:$('c' * 64)" }
            $dep = $script:Deployments[$n] | ConvertTo-Json -Depth 20 | ConvertFrom-Json
            foreach ($cn in @('research-engine', 'wait-for-research-migrations')) {
                Write-FipRecord -Dir $script:RuntimeDir -Name $n -DeploymentImage (Get-FipLocalTagImage $n) -Image $a -RecordedAt $script:T0.ToString('o') | Out-Null
            }
            ([ordered]@{ schemaVersion = 1; tag = 'p1'; recordedAtUtc = $script:T0.AddHours(1).ToString('o'); names = @($n); images = [ordered]@{ $n = $c } } | ConvertTo-Json -Depth 5) | Set-Content -LiteralPath (Join-Path $script:RuntimeDir 'rollback-baseline-candidate-p1.json') -Encoding ASCII
            ([ordered]@{ $n = $a } | ConvertTo-Json) | Set-Content -LiteralPath (Join-Path $script:RuntimeDir 'rollback-p1.json') -Encoding ASCII
            $init = 'wait-for-research-migrations'
            (Resolve-UnavailableBaselineTrust -RuntimeDir $script:RuntimeDir -Name $n -ContainerName $init -VerifiedImage $c -Deployment $dep -PromotionImage $c -PromotionTag 'p1' -MainVerifiedImage $c -BaselineDigest $script:Other).Basis | Should -Be 'promotion-evidence-chained-to-fresh-install-provenance'
            { Resolve-UnavailableBaselineTrust -RuntimeDir $script:RuntimeDir -Name $n -ContainerName $init -VerifiedImage $c -Deployment $dep -PromotionImage $c -PromotionTag 'p1' -MainVerifiedImage $a -BaselineDigest $script:Other } | Should -Throw '*unestablished*'
            { Resolve-UnavailableBaselineTrust -RuntimeDir $script:RuntimeDir -Name $n -ContainerName $init -VerifiedImage $c -Deployment $dep -PromotionImage $c -PromotionTag 'p1' -BaselineDigest $script:Other } | Should -Throw '*unestablished*'
        }
    }

    Context 'Invoke-PlatformRecordFreshImageProvenance' {
        BeforeEach {
            Mock Get-RegistryManifestPresence {
                param($Name, $Reference)
                $key = "${Name}:$Reference"
                $script:PresenceProbes += $key
                if ($script:PresenceSeq.ContainsKey($key) -and $script:PresenceSeq[$key].Count -gt 0) { return $script:PresenceSeq[$key].Dequeue() }
                if ($script:Presence.ContainsKey($key)) { return $script:Presence[$key] }
                return 'Present'
            }
            # Fail loudly if anything ever tries to move the approved baseline.
            Mock Approve-RollbackBaseline { throw 'Approve-RollbackBaseline must never be called by provenance recording' }
            Mock Write-AdvancedRollbackBaseline { throw 'Write-AdvancedRollbackBaseline must never be called by provenance recording' }
            Mock Approve-RollbackBaselineReconciliation { throw 'Reconciliation must never be called by provenance recording' }
            Mock Save-RollbackBaselineApprovalCandidate { throw 'Promotion evidence must not be written by provenance recording' }
            $script:ApiTag = Get-FipLocalTagImage 'api-gateway'
            function Invoke-Record { param($Names = @('api-gateway'), [switch]$Publish, [switch]$Authorize) return Invoke-PlatformRecordFreshImageProvenance -RuntimeDir $script:RuntimeDir -Component $Names -PublishFreshImages:$Publish -AuthorizeFreshImagePublication:$Authorize 6>$null }
            function Set-Missing { param($Name = 'api-gateway') $script:Presence["${Name}:$script:Tag"] = 'NotFound' }
        }

        It 'verifies images already present in the registry, records evidence, and pushes nothing' {
            $path = Invoke-Record
            Test-Path -LiteralPath $path | Should -BeTrue
            $script:Pushed.Count | Should -Be 0
            $rec = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
            $rec.kind | Should -Be 'fresh-install-image-provenance'
            $rec.components.'api-gateway'.deploymentUid | Should -Be 'dep-uid-api-gateway'
            $rec.components.'api-gateway'.containers.'api-gateway'.image | Should -Be (Get-FipImage 'api-gateway')
            $rec.components.'api-gateway'.containers.'api-gateway'.pods[0].uid | Should -Be 'pod-uid-api-gateway'
            @($rec.published).Count | Should -Be 0
        }
        It 'writes evidence that is not usable as a rollback-baseline candidate or as promotion evidence' {
            $path = Invoke-Record
            (Split-Path -Leaf $path) | Should -BeLike 'fresh-install-provenance-*.json'
            (Split-Path -Leaf $path) | Should -Not -BeLike 'rollback-baseline-candidate-*'
            $rec = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
            $rec.PSObject.Properties.Name | Should -Not -Contain 'names'
            $rec.PSObject.Properties.Name | Should -Not -Contain 'images'
        }
        It 'never writes the approved rollback baseline, its history, or any promotion-evidence candidate' {
            Invoke-Record | Out-Null
            $files = @(Get-ChildItem -LiteralPath $script:TestRoot -Recurse -File)
            @($files | Where-Object { $_.Name -notlike 'fresh-install-provenance-*.json' }).Count | Should -Be 0
        }
        It 'records both containers of research-engine' {
            $path = Invoke-Record -Names @('research-engine')
            $rec = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
            ($rec.components.'research-engine'.containers.PSObject.Properties.Name | Sort-Object) -join ',' | Should -Be 'research-engine,wait-for-research-migrations'
        }
        It 'defaults to all four components' {
            $path = Invoke-PlatformRecordFreshImageProvenance -RuntimeDir $script:RuntimeDir 6>$null
            $rec = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
            ($rec.components.PSObject.Properties.Name | Sort-Object) -join ',' | Should -Be 'api-gateway,frontend,portfolio-service,research-engine'
        }

        It 'stops with nothing changed when an image is missing and publication was not requested' {
            Set-Missing
            { Invoke-Record } | Should -Throw '*not in the registry*Nothing was changed*-PublishFreshImages -AuthorizeFreshImagePublication*'
            $script:Pushed.Count | Should -Be 0
            @(Get-FipRecords $script:RuntimeDir).Count | Should -Be 0
            @($script:Cmds | Where-Object { $_[0] -eq 'docker' }).Count | Should -Be 0
        }
        It 'refuses -PublishFreshImages without -AuthorizeFreshImagePublication, before touching the cluster' {
            Set-Missing
            { Invoke-Record -Publish } | Should -Throw '*without -AuthorizeFreshImagePublication*'
            $script:Pushed.Count | Should -Be 0
            Should -Invoke Invoke-DeploymentKubectl -Times 0 -Exactly
        }
        It 'refuses -AuthorizeFreshImagePublication on its own (ambiguous request)' {
            { Invoke-Record -Authorize } | Should -Throw '*no effect without -PublishFreshImages*'
            Should -Invoke Invoke-DeploymentKubectl -Times 0 -Exactly
        }
        It 'publishes the EXISTING tag exactly once when explicitly authorized, then verifies and records it' {
            Set-Missing
            $script:LocalImages[(Get-FipLocalTagImage 'api-gateway')] = $script:Root
            $path = Invoke-Record -Publish -Authorize
            ($script:Pushed -join ',') | Should -Be "localhost:5001/ai-investment/api-gateway:$script:Tag"
            @($script:Cmds | Where-Object { $_[0] -eq 'docker' -and $_[1] -eq 'push' }).Count | Should -Be 1
            $rec = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
            (@($rec.published) -join ',') | Should -Be "localhost:5001/ai-investment/api-gateway:$script:Tag"
            $rec.components.'api-gateway'.containers.'api-gateway'.image | Should -Be (Get-FipImage 'api-gateway')
        }
        It 'only runs docker image inspect and docker push -- no tag, rm, rmi, build or prune' {
            Set-Missing
            $script:LocalImages[(Get-FipLocalTagImage 'api-gateway')] = $script:Root
            Invoke-Record -Publish -Authorize | Out-Null
            $verbs = @($script:Cmds | Where-Object { $_[0] -eq 'docker' } | ForEach-Object { $_[1] })
            @($verbs | Where-Object { $_ -notin @('image', 'push') }).Count | Should -Be 0   # direct path: no docker tag at all
            @($script:Cmds | Where-Object { $_[0] -notin @('docker') }).Count | Should -Be 0
            @($script:Cmds | ForEach-Object { $_ -join ' ' } | Where-Object { $_ -match '--force|-f ' }).Count | Should -Be 0
        }
        It 'publishes only what is missing and never pushes over an existing tag' {
            Set-Missing 'frontend'
            $script:LocalImages[(Get-FipLocalTagImage 'frontend')] = $script:Root
            Invoke-Record -Names @('api-gateway', 'frontend') -Publish -Authorize | Out-Null
            ($script:Pushed -join ',') | Should -Be "localhost:5001/ai-investment/frontend:$script:Tag"
        }
        It 'direct path: pushes straight to the final tag only when the local ID already equals the pod digest (no staging tag, no docker tag)' {
            Set-Missing
            $script:LocalImages[(Get-FipLocalTagImage 'api-gateway')] = $script:Root
            Invoke-Record -Publish -Authorize | Out-Null
            @($script:Cmds | Where-Object { $_[0] -eq 'docker' -and $_[1] -eq 'tag' }).Count | Should -Be 0
            $script:Pushed.Count | Should -Be 1
        }
        It 'staged path: a local ID that differs from the pod digest is proven by the verified graph of a staging tag BEFORE the final tag is created' {
            Set-Missing
            $stage = "fresh-provenance-staging-$script:Tag"
            $script:Presence["api-gateway:$stage"] = 'NotFound'
            $script:TagMap["api-gateway:$stage"] = $script:Root
            $script:LocalImages[(Get-FipLocalTagImage 'api-gateway')] = $script:Other
            $path = Invoke-Record -Publish -Authorize
            $script:Pushed.Count | Should -Be 2
            $script:Pushed[0] | Should -Be "localhost:5001/ai-investment/api-gateway:$stage"
            $script:Pushed[1] | Should -Be "localhost:5001/ai-investment/api-gateway:$script:Tag"
            $tagCmd = @($script:Cmds | Where-Object { $_[0] -eq 'docker' -and $_[1] -eq 'tag' })
            $tagCmd.Count | Should -Be 1
            $tagCmd[0][2] | Should -Be (Get-FipLocalTagImage 'api-gateway')
            $rec = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
            (@($rec.stagingTags) -join ',') | Should -Be "localhost:5001/ai-investment/api-gateway:$stage"
        }
        It 'staged path: when the pod digest is NOT in the staged content, the final tag is never created and nothing is recorded' {
            Set-Missing
            $stage = "fresh-provenance-staging-$script:Tag"
            $script:Presence["api-gateway:$stage"] = 'NotFound'
            $script:TagMap["api-gateway:$stage"] = $script:Other
            $script:LocalImages[(Get-FipLocalTagImage 'api-gateway')] = $script:Other
            { Invoke-Record -Publish -Authorize } | Should -Throw '*could not be shown to be what is running*final tag*was NOT created*staging tag*'
            $script:Pushed | Should -Not -Contain "localhost:5001/ai-investment/api-gateway:$script:Tag"
            @(Get-FipRecords $script:RuntimeDir).Count | Should -Be 0
        }
        It 'staged path: a staging tag that already exists is never reused or overwritten' {
            Set-Missing
            $script:LocalImages[(Get-FipLocalTagImage 'api-gateway')] = $script:Other
            { Invoke-Record -Publish -Authorize } | Should -Throw '*Staging tag*already exists*'
            $script:Pushed.Count | Should -Be 0
        }
        It 'staged path: an over-long tag cannot be staged' {
            Set-Missing
            $long = 'dev-' + ('x' * 120)
            $script:Presence["api-gateway:$long"] = 'NotFound'
            $script:Deployments['api-gateway'].spec.template.spec.containers[0].image = "localhost:5001/ai-investment/api-gateway:$long"
            $script:LocalImages["localhost:5001/ai-investment/api-gateway:$long"] = $script:Other
            { Invoke-Record -Publish -Authorize } | Should -Throw '*Cannot derive a staging tag*'
            $script:Pushed.Count | Should -Be 0
        }
        It 'does not push when the local image does not exist' {
            Set-Missing
            { Invoke-Record -Publish -Authorize } | Should -Throw '*No such image*'
            $script:Pushed.Count | Should -Be 0
        }
        It 'does not push when the docker ID output is not a digest' {
            Set-Missing
            $script:LocalImages[(Get-FipLocalTagImage 'api-gateway')] = 'garbage'
            { Invoke-Record -Publish -Authorize } | Should -Throw '*no usable ID*'
            $script:Pushed.Count | Should -Be 0
        }
        It 'does not push over a tag that appears between planning and pushing' {
            $script:PresenceSeq["api-gateway:$script:Tag"] = New-Object 'System.Collections.Generic.Queue[string]'
            $script:PresenceSeq["api-gateway:$script:Tag"].Enqueue('NotFound')
            $script:PresenceSeq["api-gateway:$script:Tag"].Enqueue('Present')
            $script:LocalImages[(Get-FipLocalTagImage 'api-gateway')] = $script:Root
            { Invoke-Record -Publish -Authorize } | Should -Throw '*appeared in the registry*'
            $script:Pushed.Count | Should -Be 0
        }
        It 'refuses to publish a digest-pinned image (there is no local tag to push)' {
            $pinned = Get-FipImage 'api-gateway'
            $script:Deployments['api-gateway'].spec.template.spec.containers[0].image = $pinned
            $script:Pods['api-gateway'][0].status.containerStatuses[0].image = $pinned
            $script:Presence["api-gateway:$script:Root"] = 'NotFound'
            { Invoke-Record -Publish -Authorize } | Should -Throw '*digest-pinned*'
            $script:Pushed.Count | Should -Be 0
        }
        It 'records nothing when, after publication, the registry graph does not contain the running pod digest' {
            Set-Missing
            $stage = "fresh-provenance-staging-$script:Tag"
            $script:Presence["api-gateway:$stage"] = 'NotFound'
            $script:TagMap["api-gateway:$stage"] = $script:Other   # staged content matches the pod, so the final tag is pushed...
            $script:LocalImages[(Get-FipLocalTagImage 'api-gateway')] = $script:Other
            $script:Pods['api-gateway'][0].status.containerStatuses[0].imageID = "x@$script:Other"
            # ...but the FINAL tag in the registry resolves to different content (race / moved tag): nothing may be recorded.
            { Invoke-Record -Publish -Authorize } | Should -Throw '*does not prove*Nothing was recorded*already pushed*'
            @(Get-FipRecords $script:RuntimeDir).Count | Should -Be 0
        }
        It 'records nothing when the tag in the registry is not the pushed/running image (changed tag)' {
            $script:UnknownRoots = @($script:Root)
            { Invoke-Record } | Should -Throw '*does not prove*Nothing was recorded*'
            @(Get-FipRecords $script:RuntimeDir).Count | Should -Be 0
        }
        It 'records nothing when the workload changes while recording: <Case>' -ForEach @(
            @{ Case = 'pod replaced' }, @{ Case = 'runtime image changed' }, @{ Case = 'container restarted' }
        ) {
            $tagImage = Get-FipLocalTagImage 'api-gateway'
            $alt = New-FipPod -Name 'api-gateway' -Image $tagImage -ImageId "docker.io/library/api-gateway@$script:Root"
            if ($Case -eq 'pod replaced') { $alt.metadata.uid = 'replaced' }
            if ($Case -eq 'runtime image changed') { $alt.status.containerStatuses[0].imageID = "docker.io/library/api-gateway@sha256:$('2' * 64)" }
            if ($Case -eq 'container restarted') { $alt.status.containerStatuses[0].restartCount = 3 }
            $script:AltPods['api-gateway'] = @($alt)
            { Invoke-Record } | Should -Throw '*changed during provenance recording*'
            @(Get-FipRecords $script:RuntimeDir).Count | Should -Be 0
        }
        It 'records nothing when the Deployment is replaced while recording' {
            Mock Invoke-DeploymentKubectl {
                param([string[]]$Arguments)
                if ($Arguments -contains '--raw=/readyz') { return 'ok' }
                if ($Arguments[1] -eq 'deployment') {
                    $script:DepQueries = 1 + [int]$script:DepQueries
                    $d = New-FipDeployment -Name 'api-gateway' -Image (Get-FipLocalTagImage 'api-gateway') -Uid $(if ($script:DepQueries -ge 2) { 'recreated' } else { 'dep-uid-api-gateway' })
                    return ($d | ConvertTo-Json -Depth 20)
                }
                return ([ordered]@{ items = @($script:Pods['api-gateway']) } | ConvertTo-Json -Depth 20)
            }
            $script:DepQueries = 0
            { Invoke-Record } | Should -Throw '*deployment UID*'
            @(Get-FipRecords $script:RuntimeDir).Count | Should -Be 0
        }
        It 'refuses to run against a cluster that is not ready' {
            $script:Ready = 'not ok'
            { Invoke-Record } | Should -Throw '*not ready*'
        }
        It 'rejects an unknown component' {
            { Invoke-Record -Names @('postgres') } | Should -Throw '*Unknown component*'
        }
        It 'pins every kubectl call through Invoke-DeploymentKubectl and uses only read verbs' {
            Invoke-Record | Out-Null
            Should -Invoke Invoke-DeploymentKubectl -Times 1 -ParameterFilter { $Arguments -contains '--raw=/readyz' }
            Should -Invoke Invoke-DeploymentKubectl -Times 0 -ParameterFilter { $Arguments[0] -in @('patch', 'apply', 'delete', 'scale', 'rollout', 'exec', 'create', 'edit', 'replace') }
        }
        It 'consecutive recordings create separate files and never modify an earlier one' {
            $first = Invoke-Record
            $hash = (Get-FileHash -LiteralPath $first -Algorithm SHA256).Hash
            Start-Sleep -Milliseconds 25
            $second = Invoke-Record
            $second | Should -Not -Be $first
            (Get-FileHash -LiteralPath $first -Algorithm SHA256).Hash | Should -Be $hash
            @(Get-FipRecords $script:RuntimeDir).Count | Should -Be 2
        }
    }

    Context 'interaction with the explicitly-authorized approval workflow (no mocks)' {
        It 'a provenance record is rejected as a rollback-baseline approval candidate and creates no approved baseline' {
            $path = Write-FipRecord -Dir $script:RuntimeDir -Name 'api-gateway' -DeploymentImage (Get-FipLocalTagImage 'api-gateway') -Image (Get-FipImage 'api-gateway')
            { Approve-RollbackBaseline -ProjectRoot $script:TestRoot -CandidatePath $path -AuthorizeRollbackBaselineApproval } | Should -Throw "*missing*names*images*"
            Test-Path -LiteralPath (Join-Path $script:TestRoot 'scripts\database\rollback-baseline') | Should -BeFalse
        }
        It 'approval still requires its own explicit authorization switch' {
            $path = Write-FipRecord -Dir $script:RuntimeDir -Name 'api-gateway' -DeploymentImage (Get-FipLocalTagImage 'api-gateway') -Image (Get-FipImage 'api-gateway')
            { Approve-RollbackBaseline -ProjectRoot $script:TestRoot -CandidatePath $path } | Should -Throw '*without -AuthorizeRollbackBaselineApproval*'
        }
        It 'a provenance record is never discovered as promotion evidence' {
            Write-FipRecord -Dir $script:RuntimeDir -Name 'api-gateway' -DeploymentImage (Get-FipLocalTagImage 'api-gateway') -Image (Get-FipImage 'api-gateway') | Out-Null
            Get-LatestVerifiedPromotionEvidence -RuntimeDir $script:RuntimeDir -Name 'api-gateway' | Should -BeNullOrEmpty
        }
    }

    Context 'static guarantees about the implementation' {
        BeforeAll {
            $script:ModulePath = Join-Path $script:RepoRoot 'scripts\database\fresh-install-provenance.ps1'
            $script:PlatformPath = Join-Path $script:RepoRoot 'platform.ps1'
            function Get-Ast($Path) {
                $tokens = $null; $errors = $null
                $ast = [System.Management.Automation.Language.Parser]::ParseFile($Path, [ref]$tokens, [ref]$errors)
                if ($errors.Count) { throw ($errors | Out-String) }
                return $ast
            }
            $script:ModuleAst = Get-Ast $script:ModulePath
            $script:PlatformAst = Get-Ast $script:PlatformPath
            function Get-CalledCommands($Ast) { return @($Ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.CommandAst] }, $true) | ForEach-Object { $_.GetCommandName() } | Where-Object { $_ }) }
        }
        It 'the provenance module never calls any baseline-approving or baseline-writing function' {
            $called = Get-CalledCommands $script:ModuleAst
            foreach ($forbidden in @('Approve-RollbackBaseline', 'Write-AdvancedRollbackBaseline', 'Approve-RollbackBaselineReconciliation', 'Save-RollbackBaselineApprovalCandidate', 'Save-VerifiedRollbackSnapshot', 'Invoke-InterruptedPromotionRecovery', 'Invoke-PlatformApproveRollbackBaseline', 'Invoke-PlatformReconcileRollbackBaseline')) {
                $called | Should -Not -Contain $forbidden
            }
        }
        It 'the provenance module performs exactly two kinds of local write (the record and the runtime directory) and never deletes or moves anything' {
            $writes = @($script:ModuleAst.FindAll({ param($n) $n -is [System.Management.Automation.Language.CommandAst] -and $n.GetCommandName() -in @('Set-Content', 'Out-File', 'Add-Content', 'New-Item', 'Remove-Item', 'Move-Item', 'Copy-Item') }, $true))
            $writes.Count | Should -Be 2   # Set-Content (record) and New-Item (runtime directory)
            ($script:ModuleAst.Extent.Text -split "`n" | Where-Object { $_ -match 'Remove-Item|Move-Item|Copy-Item|Out-File|Add-Content' -and $_ -notmatch '^\s*#' }).Count | Should -Be 0
        }
        It 'platform.ps1 exposes the command, both switches, and dispatches to the recorder' {
            $set = $script:PlatformAst.ParamBlock.Parameters | Where-Object { $_.Name.VariablePath.UserPath -eq 'Command' }
            $set.Extent.Text | Should -Match 'record-fresh-image-provenance'
            $names = @($script:PlatformAst.ParamBlock.Parameters | ForEach-Object { $_.Name.VariablePath.UserPath })
            $names | Should -Contain 'PublishFreshImages'
            $names | Should -Contain 'AuthorizeFreshImagePublication'
            $script:PlatformAst.Extent.Text | Should -Match 'Invoke-PlatformRecordFreshImageProvenance -RuntimeDir \$RuntimeDir'
            $script:PlatformAst.Extent.Text | Should -Match 'fresh-install-provenance\.ps1'
        }
        It 'the protected deployment path never approves or writes the baseline, and handles 404 only through the baseline resolver' {
            $core = $script:PlatformAst.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Deploy-VerifiedRadarComponentsCore' }, $true)
            $called = Get-CalledCommands $core
            $called | Should -Not -Contain 'Approve-RollbackBaseline'
            $called | Should -Not -Contain 'Write-AdvancedRollbackBaseline'
            $called | Should -Contain 'Resolve-RollbackBaselineRegistryImage'
            $called | Should -Contain 'Resolve-UnavailableBaselineTrust'
            $core.Extent.Text | Should -Not -Match 'StatusCode'
            $called | Should -Not -Contain 'Invoke-WebRequest'
        }
        It 'record-fresh-image-provenance is the only new command and is not reachable from up, deploy or clean' {
            foreach ($fn in @('Start-Platform', 'Deploy-SelectedComponents', 'Deploy-VerifiedRadarComponents', 'Remove-OldApplicationImages')) {
                $node = $script:PlatformAst.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $fn }, $true)
                if ($node) { (Get-CalledCommands $node) | Should -Not -Contain 'Invoke-PlatformRecordFreshImageProvenance' }
            }
        }
    }
}
