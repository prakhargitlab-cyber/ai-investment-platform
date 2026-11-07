# Pester 5 tests for the post-rollout migration contract (incident review-20261107-211558-...).
#
# Run from the repository root:
#   Invoke-Pester -Path scripts\database\tests\MigrationTransition.Tests.ps1 -Output Detailed
#
# No test reaches Docker, Kubernetes, a registry, PostgreSQL or Maven. All external
# boundaries are stubs that throw unless a test mocks them. Files go to a temp directory.

Describe 'migration manifest and observation contract' {
    BeforeAll {
        $script:RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
        $script:ProjectRoot = $script:RepoRoot
        . (Join-Path $script:RepoRoot 'scripts\database\rollback-baseline.ps1')
        $tokens = $null; $errors = $null
        $script:Ast = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $script:RepoRoot 'platform.ps1'), [ref]$tokens, [ref]$errors)
        if ($errors.Count) { throw ($errors | Out-String) }
        foreach ($name in 'Get-DeploymentMigrationManifest', 'Invoke-DeploymentObservation') {
            $node = $script:Ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name }, $true)
            if (-not $node) { throw "Function not found in platform.ps1: $name" }
            . ([scriptblock]::Create($node.Extent.Text))
        }
        function script:Get-FunctionText($Name) { return ($script:Ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $Name }, $true) | Select-Object -First 1).Extent.Text }
        function Invoke-DeploymentCommand { param($Program, [string[]]$Arguments) throw 'Invoke-DeploymentCommand stub called without a Mock.' }
        function Invoke-DeploymentKubectl { param([string[]]$Arguments) throw 'Invoke-DeploymentKubectl stub called without a Mock.' }
        $script:V22 = 'V22__radar_initialization_state.sql'
    }

    Context 'Get-DeploymentMigrationManifest' {
        BeforeEach {
            $script:Root = Join-Path ([IO.Path]::GetTempPath()) ('mig-' + [guid]::NewGuid().ToString('N'))
            $script:MigDir = Join-Path $script:Root 'services\portfolio-service\src\main\resources\db\migration'
            New-Item -ItemType Directory -Path $script:MigDir -Force | Out-Null
            $script:Calls = @()
        }
        AfterEach { Remove-Item -LiteralPath $script:Root -Recurse -Force -ErrorAction SilentlyContinue }

        It 'anchors the migration directory to the project root, never to the working directory (incident root cause)' {
            Mock Invoke-DeploymentCommand { param($Program, [string[]]$Arguments) $script:Calls += , @{ Program = $Program; Arguments = $Arguments }; return '{"V1__a.sql": 1, "V22__radar_initialization_state.sql": 1024461911}' }
            $elsewhere = Join-Path ([IO.Path]::GetTempPath()) ('cwd-' + [guid]::NewGuid().ToString('N'))
            New-Item -ItemType Directory -Path $elsewhere | Out-Null
            Push-Location $elsewhere
            try { $manifest = Get-DeploymentMigrationManifest -ProjectRoot $script:Root } finally { Pop-Location; Remove-Item -LiteralPath $elsewhere -Recurse -Force }
            $script:Calls.Count | Should -Be 1
            $script:Calls[0].Program | Should -Be 'python'
            $script:Calls[0].Arguments[2] | Should -Be $script:MigDir
            $script:Calls[0].Arguments[1] | Should -Not -Match "pathlib\.Path\('services"
            $script:Calls[0].Arguments[1] | Should -Match 'sys\.argv\[1\]'
            @($manifest.PSObject.Properties).Count | Should -Be 2
        }
        It 'fails closed on a missing directory, an empty manifest, an invalid name or a non-integer checksum' {
            Mock Invoke-DeploymentCommand { return '{}' }
            { Get-DeploymentMigrationManifest -ProjectRoot $script:Root } | Should -Throw '*Missing migration manifest*'
            Mock Invoke-DeploymentCommand { return '{"notamigration.sql": 1}' }
            { Get-DeploymentMigrationManifest -ProjectRoot $script:Root } | Should -Throw '*Invalid migration manifest entry*'
            Mock Invoke-DeploymentCommand { return '{"V1__a.sql": "x"}' }
            { Get-DeploymentMigrationManifest -ProjectRoot $script:Root } | Should -Throw '*Invalid migration manifest entry*'
            { Get-DeploymentMigrationManifest -ProjectRoot (Join-Path $script:Root 'nope') } | Should -Throw '*Missing migration directory*'
        }
    }

    Context 'Invoke-DeploymentObservation sends the explicit transition contract' {
        BeforeEach {
            $script:Sources = @()
            Mock Invoke-DeploymentKubectl {
                param([string[]]$Arguments)
                $b64 = [regex]::Match($Arguments[-1], "b64decode\('([^']+)'\)").Groups[1].Value
                $script:Sources += [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b64))
                return ('{"fingerprint":"' + ('a' * 64) + '","status":"QUIET_SNAPSHOT"}')
            }
            $script:Manifest = [pscustomobject]@{ 'V1__a.sql' = 1; 'V22__radar_initialization_state.sql' = 1024461911 }
        }
        It 'keeps the ordinary invocation byte-for-byte when no migration is checked' {
            $null = Invoke-DeploymentObservation @{ ResearchPod = 'p'; Migrations = $null }
            $script:Sources[0].TrimEnd().EndsWith("raise SystemExit(main(json.loads('null')))") | Should -BeTrue
        }
        It 'sends no pending argument when none is declared (exact equality)' {
            $null = Invoke-DeploymentObservation @{ ResearchPod = 'p'; Migrations = $script:Manifest }
            $script:Sources[0] | Should -Match "main\(json\.loads\('\{[^']*\}'\)\)\)\s*$"
        }
        It 'sends DISCOVER only for the baseline observation' {
            $null = Invoke-DeploymentObservation @{ ResearchPod = 'p'; Migrations = $script:Manifest; MigrationPending = 'DISCOVER' }
            $script:Sources[0] | Should -Match "None, json\.loads\('`"DISCOVER`"'\)\)\)\s*$"
        }
        It 'sends the exact pending list, including a single element and the empty list' {
            $null = Invoke-DeploymentObservation @{ ResearchPod = 'p'; Migrations = $script:Manifest; MigrationPending = @($script:V22) }
            $null = Invoke-DeploymentObservation @{ ResearchPod = 'p'; Migrations = $script:Manifest; MigrationPending = @() }
            $script:Sources[0] | Should -Match "None, json\.loads\('\[`"V22__radar_initialization_state\.sql`"\]'\)\)\)\s*$"
            $script:Sources[1] | Should -Match "None, json\.loads\('\[\]'\)\)\)\s*$"
        }
        It 'rejects a transition without a manifest, an unknown state and an invalid pending name' {
            { Invoke-DeploymentObservation @{ ResearchPod = 'p'; Migrations = $null; MigrationPending = @() } } | Should -Throw '*without a migration manifest*'
            { Invoke-DeploymentObservation @{ ResearchPod = 'p'; Migrations = $script:Manifest; MigrationPending = 'discover' } } | Should -Throw '*Invalid migration transition state*'
            { Invoke-DeploymentObservation @{ ResearchPod = 'p'; Migrations = $script:Manifest; MigrationPending = @("V1__a.sql'); import os #") } } | Should -Throw '*Invalid pending migration name*'
            $script:Sources.Count | Should -Be 0
        }
    }

    Context 'deployment flow guarantees (static, against platform.ps1)' {
        It 'computes the manifest from the project root and records the baseline transition' {
            $init = Get-FunctionText 'Initialize-DeploymentSafety'
            $init | Should -Match 'Get-DeploymentMigrationManifest -ProjectRoot \$ProjectRoot'
            $init | Should -Not -Match "pathlib\.Path\('services"
            $init | Should -Match "MigrationPending='DISCOVER'"
            $init.IndexOf("MigrationPending='DISCOVER'") | Should -BeLessThan $init.IndexOf('$gate.Baseline=Invoke-DeploymentObservation $gate')
            $init.IndexOf('$gate.Baseline=Invoke-DeploymentObservation $gate') | Should -BeLessThan $init.IndexOf('$gate.MigrationPending=@($recordedPending')
        }
        It 'requires every migration applied after rollout, before the isolation policy can be removed' {
            $complete = Get-FunctionText 'Complete-DeploymentSafety'
            $setExact = $complete.IndexOf('$Gate.MigrationPending=@()')
            $observe = $complete.IndexOf('Invoke-DeploymentObservation $Gate')
            $delete = $complete.IndexOf("'delete','networkpolicy'")
            $setExact | Should -BeGreaterThan -1
            $setExact | Should -BeLessThan $observe
            $observe | Should -BeLessThan $delete
        }
        It 'never completes, records evidence, rolls back or removes isolation when post-rollout verification fails' {
            $core = Get-FunctionText 'Deploy-VerifiedRadarComponentsCore'
            $complete = $core.IndexOf('Complete-DeploymentSafety -Gate $gate')
            $complete | Should -BeGreaterThan -1
            $complete | Should -BeLessThan $core.IndexOf("Set-DeploymentPhase 'COMPLETE'")
            $complete | Should -BeLessThan $core.LastIndexOf('Save-RollbackBaselineApprovalCandidate')
            $core | Should -Not -Match '\bcatch\b'
            $core | Should -Not -Match "rollout','undo'|'undo'|networkpolicy"
            (Get-FunctionText 'Complete-DeploymentSafety') | Should -Not -Match "'undo'|\bcatch\b|Approve-RollbackBaseline|Write-AdvancedRollbackBaseline"
        }
        It 'resume neither builds, packages, tags nor pushes' {
            $core = Get-FunctionText 'Deploy-VerifiedRadarComponentsCore'
            $core | Should -Match 'if \(\$java\.Count -and -not \$ResumeAuditTag\)'
        }
    }
}

Describe 'interrupted-promotion recovery with portfolio-service (migration contract)' {
    BeforeAll {
        $script:RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path
        . (Join-Path $script:RepoRoot 'scripts\database\rollback-baseline.ps1')
        function Get-VerifiedRegistryImage { param($Name, $Reference) throw 'Get-VerifiedRegistryImage stub called without a Mock.' }
        function Invoke-DeploymentKubectl { param([string[]]$Arguments) throw 'Invoke-DeploymentKubectl stub called without a Mock.' }
        function Invoke-DeploymentCommand { param($Program, [string[]]$Arguments) throw 'Invoke-DeploymentCommand stub called without a Mock.' }
        function Invoke-DeploymentObservation { param($Gate) throw 'Invoke-DeploymentObservation stub called without a Mock.' }
        function Get-DeploymentMigrationManifest { param([string]$ProjectRoot) throw 'Get-DeploymentMigrationManifest stub called without a Mock.' }
        function Assert-VerifiedPodImage {
            param([string]$Expected, [string]$Actual)
            if ($Actual -notmatch '(sha256:[a-f0-9]{64})$' -or -not $script:VerifiedDeploymentDigests -or $Matches[1] -notin $script:VerifiedDeploymentDigests[$Expected]) { throw 'Pod digest not in verified registry graph' }
        }
        $script:Tag = 'review-20261107-211558-30f5022be3a14f05b01ba510ff2ba104'
        $script:Names = @('research-engine', 'portfolio-service', 'frontend')
        $script:Digest = @{ 'research-engine' = ('1' * 64); 'portfolio-service' = ('2' * 64); 'frontend' = ('3' * 64) }
        $script:InitDigest = ('4' * 64)
        $script:Fingerprint = ('f' * 64)
        function script:Get-TestImage($name, $digest) { return "ai-investment-registry:5000/ai-investment/$name@sha256:$digest" }
        function script:New-TestDeployment($name) {
            $container = @{ name = $name; image = (Get-TestImage $name $script:Digest[$name]) }
            $spec = @{ containers = @($container) }
            if ($name -eq 'research-engine') {
                $container.env = @(@{ name = 'AIP_RESEARCH_OPPORTUNITY_SCHEDULER_ENABLED'; value = 'false' }, @{ name = 'AIP_RESEARCH_OPPORTUNITY_RECOVERY_PAUSED'; value = 'true' })
                $spec.initContainers = @(@{ name = 'wait-for-research-migrations'; image = (Get-TestImage 'research-engine' $script:InitDigest) })
            }
            return (@{ metadata = @{ name = $name; uid = "uid-$name"; generation = 3 }; spec = @{ replicas = 1; template = @{ spec = $spec } }
                    status = @{ observedGeneration = 3; readyReplicas = 1; updatedReplicas = 1; availableReplicas = 1 } } | ConvertTo-Json -Depth 20 -Compress)
        }
        function script:New-TestPods {
            $items = foreach ($name in $script:Names) {
                $status = @{ containerStatuses = @(@{ name = $name; ready = $true; imageID = "registry/$name@sha256:$($script:Digest[$name])" }) }
                if ($name -eq 'research-engine') { $status.initContainerStatuses = @(@{ name = 'wait-for-research-migrations'; imageID = "registry/research-engine@sha256:$($script:InitDigest)"; state = @{ terminated = @{ exitCode = 0 } } }) }
                @{ metadata = @{ name = "$name-pod"; labels = @{ 'app.kubernetes.io/component' = $name } }; status = $status }
            }
            return (@{ items = @($items) } | ConvertTo-Json -Depth 20 -Compress)
        }
        function script:New-TestWorkloads {
            return (@{ items = @(@{ kind = 'Deployment'; metadata = @{ name = 'api-gateway' }; spec = @{ replicas = 1 } }, @{ kind = 'Deployment'; metadata = @{ name = 'research-engine' }; spec = @{ replicas = 1 } }) } | ConvertTo-Json -Depth 20 -Compress)
        }
    }

    BeforeEach {
        $script:Root = Join-Path ([IO.Path]::GetTempPath()) ('rec-' + [guid]::NewGuid().ToString('N'))
        $script:RuntimeDir = Join-Path $script:Root '.tmp'
        $script:Audit = Join-Path $script:RuntimeDir $script:Tag
        New-Item -ItemType Directory -Path $script:Audit -Force | Out-Null
        $record = @{}; foreach ($n in $script:Names) { $record[$n] = @{ metadata = @{ uid = "uid-$n" } } }
        $record | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $script:Audit 'original-deployments.json') -Encoding UTF8
        (New-TestWorkloads) | Set-Content -LiteralPath (Join-Path $script:Audit 'original-workloads.json') -Encoding UTF8
        (@{ metadata = @{ name = 'research-bootstrap-isolation' } } | ConvertTo-Json -Depth 10) | Set-Content -LiteralPath (Join-Path $script:Audit 'isolation.json') -Encoding UTF8
        (@{ fingerprint = $script:Fingerprint; status = 'QUIET_SNAPSHOT' } | ConvertTo-Json -Compress) | Set-Content -LiteralPath (Join-Path $script:Audit 'observations.jsonl') -Encoding UTF8
        $record2 = @{}; foreach ($n in $script:Names) { $record2[$n] = 'sha256:' + ('9' * 64) }
        $record2 | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $script:RuntimeDir "rollback-$script:Tag.json") -Encoding UTF8
        $script:Patch = Join-Path $script:RuntimeDir "portfolio-service-$script:Tag.patch.json"
        '{"original":"patch"}' | Set-Content -LiteralPath $script:Patch -Encoding ASCII
        $script:Before = @{}
        Get-ChildItem -LiteralPath $script:RuntimeDir -File -Recurse | ForEach-Object { $script:Before[$_.FullName] = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash }

        $script:KubectlCalls = @(); $script:CommandCalls = @(); $script:ObserverGate = $null; $script:VerifiedDeploymentDigests = @{}
        $script:ManifestArgs = @()
        Mock Invoke-DeploymentKubectl {
            param([string[]]$Arguments)
            $script:KubectlCalls += , ($Arguments -join ' ')
            if ($Arguments[0] -eq 'get' -and $Arguments[1] -eq 'networkpolicies') { return (@{ items = @() } | ConvertTo-Json -Compress) }
            if ($Arguments[0] -eq 'get' -and $Arguments[1] -eq 'deployments,statefulsets') { return (New-TestWorkloads) }
            if ($Arguments[0] -eq 'get' -and $Arguments[1] -eq 'deployment') { return (New-TestDeployment $Arguments[2]) }
            if ($Arguments[0] -eq 'get' -and $Arguments[1] -eq 'pods') { return (New-TestPods) }
            throw "Unexpected kubectl call: $($Arguments -join ' ')"
        }
        Mock Invoke-DeploymentCommand { param($Program, [string[]]$Arguments) $script:CommandCalls += , $Program; throw "Unexpected command: $Program" }
        Mock Get-VerifiedRegistryImage {
            param($Name, $Reference)
            $image = Get-TestImage $Name ($Reference -replace '^sha256:', '')
            $script:VerifiedDeploymentDigests[$image] = @($Reference)
            return $image
        }
        Mock Get-DeploymentMigrationManifest {
            param([string]$ProjectRoot)
            $script:ManifestArgs += $ProjectRoot
            return [pscustomobject]@{ 'V21__canonical_identity_bootstrap.sql' = 1; 'V22__radar_initialization_state.sql' = 1024461911 }
        }
        Mock Invoke-DeploymentObservation { param($Gate) $script:ObserverGate = $Gate; return @{ fingerprint = $script:Fingerprint; status = 'QUIET_SNAPSHOT'; migration_pending = @() } }
    }
    AfterEach { Remove-Item -LiteralPath $script:Root -Recurse -Force -ErrorAction SilentlyContinue }

    It 'previews the incident (research-engine + portfolio-service + frontend) and requires the exact V1..V22 history with nothing pending' {
        $result = Invoke-InterruptedPromotionRecovery -ProjectRoot $script:Root -RuntimeDir $script:RuntimeDir -Tag $script:Tag -Names $script:Names
        $result.EvidenceRecorded | Should -BeFalse
        @($result.VerifiedImages.Keys).Count | Should -Be 3
        $script:ManifestArgs | Should -Be @($script:Root)
        $script:ObserverGate.Migrations.'V22__radar_initialization_state.sql' | Should -Be 1024461911
        @($script:ObserverGate.MigrationPending).Count | Should -Be 0
        $script:ObserverGate.ContainsKey('MigrationPending') | Should -BeTrue
        (Test-Path -LiteralPath (Join-Path $script:RuntimeDir "rollback-baseline-candidate-$script:Tag.json")) | Should -BeFalse
    }
    It 'a migration mismatch (observer UNKNOWN) blocks recovery even when authorized; nothing is written, deleted or patched' {
        Mock Invoke-DeploymentObservation { throw 'Database observation UNKNOWN' }
        { Invoke-InterruptedPromotionRecovery -ProjectRoot $script:Root -RuntimeDir $script:RuntimeDir -Tag $script:Tag -Names $script:Names -AuthorizeRecovery } | Should -Throw '*UNKNOWN*'
        (Test-Path -LiteralPath (Join-Path $script:RuntimeDir "rollback-baseline-candidate-$script:Tag.json")) | Should -BeFalse
        @($script:KubectlCalls | Where-Object { $_ -match '^(delete|patch|apply|rollout|scale|replace|create)\b' }).Count | Should -Be 0
        $script:CommandCalls.Count | Should -Be 0
    }
    It 'an unbuildable manifest blocks recovery before any database observation' {
        Mock Get-DeploymentMigrationManifest { throw 'Missing migration manifest' }
        { Invoke-InterruptedPromotionRecovery -ProjectRoot $script:Root -RuntimeDir $script:RuntimeDir -Tag $script:Tag -Names $script:Names -AuthorizeRecovery } | Should -Throw '*Missing migration manifest*'
        Assert-MockCalled Invoke-DeploymentObservation -Times 0
    }
    It 'research-only recovery does not require or build a migration manifest' {
        $null = Invoke-InterruptedPromotionRecovery -ProjectRoot $script:Root -RuntimeDir $script:RuntimeDir -Tag $script:Tag -Names @('research-engine')
        Assert-MockCalled Get-DeploymentMigrationManifest -Times 0
        $script:ObserverGate.Migrations | Should -BeNullOrEmpty
    }
    It 'still requires research-engine in the recovered set' {
        { Invoke-InterruptedPromotionRecovery -ProjectRoot $script:Root -RuntimeDir $script:RuntimeDir -Tag $script:Tag -Names @('portfolio-service') } | Should -Throw '*only ''research-engine''*'
    }
    It 'a changed durable-state fingerprint still blocks recovery' {
        Mock Invoke-DeploymentObservation { return @{ fingerprint = ('9' * 64); status = 'QUIET_SNAPSHOT'; migration_pending = @() } }
        { Invoke-InterruptedPromotionRecovery -ProjectRoot $script:Root -RuntimeDir $script:RuntimeDir -Tag $script:Tag -Names $script:Names -AuthorizeRecovery } | Should -Throw '*durable-state fingerprint*'
    }
    It 'an image digest mismatch for portfolio-service still blocks recovery' {
        Mock Invoke-DeploymentKubectl {
            param([string[]]$Arguments)
            if ($Arguments[0] -eq 'get' -and $Arguments[1] -eq 'networkpolicies') { return (@{ items = @() } | ConvertTo-Json -Compress) }
            if ($Arguments[0] -eq 'get' -and $Arguments[1] -eq 'deployments,statefulsets') { return (New-TestWorkloads) }
            if ($Arguments[0] -eq 'get' -and $Arguments[1] -eq 'deployment') { return (New-TestDeployment $Arguments[2]) }
            if ($Arguments[0] -eq 'get' -and $Arguments[1] -eq 'pods') { return ((New-TestPods) -replace [regex]::Escape('registry/portfolio-service@sha256:' + ('2' * 64)), ('registry/portfolio-service@sha256:' + ('8' * 64))) }
            throw 'Unexpected kubectl call'
        }
        { Invoke-InterruptedPromotionRecovery -ProjectRoot $script:Root -RuntimeDir $script:RuntimeDir -Tag $script:Tag -Names $script:Names -AuthorizeRecovery } | Should -Throw '*verified*'
    }
    It 'authorized success records evidence for all three images; every pre-existing audit artifact and patch stays byte-for-byte unchanged; no build, Docker, Maven or rollback' {
        $result = Invoke-InterruptedPromotionRecovery -ProjectRoot $script:Root -RuntimeDir $script:RuntimeDir -Tag $script:Tag -Names $script:Names -AuthorizeRecovery
        $result.EvidenceRecorded | Should -BeTrue
        $written = Get-Content -LiteralPath $result.EvidencePath -Raw | ConvertFrom-Json
        @($written.names).Count | Should -Be 3
        foreach ($path in $script:Before.Keys) { (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash | Should -Be $script:Before[$path] }
        $script:CommandCalls.Count | Should -Be 0
        @($script:KubectlCalls | Where-Object { $_ -match '^(patch|apply|rollout|scale|replace|create)\b' }).Count | Should -Be 0
    }
}
