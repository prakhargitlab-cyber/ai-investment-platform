# Standalone PowerShell 5.1 tests. No Pester, cluster, database, credentials or network required.
$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot '../RadarDeploymentReadiness.psm1') -Force
$script:Passed = 0
function Assert($Condition, [string]$Message) { if (-not $Condition) { throw $Message } }
function Test-Case([string]$Name, [scriptblock]$Body) {
    $script:Calls = @(); $script:Reads = 0; $script:Posts = 0
    & $Body
    $script:Passed++
    Write-Host "PASS $Name"
}
function New-State([string]$Status = 'READY', [int]$Count = 359) {
    [pscustomobject]@{ status = $Status; canonical_count = $Count; can_submit = ($Status -eq 'READY'); codes = @() }
}
function New-Portfolio([string]$Equity = 'READY', [string]$Etf = 'READY') {
    [pscustomobject]@{ equity = (New-State $Equity 2630); etf = (New-State $Etf); etf_initialization_allowed = ($Equity -eq 'READY') }
}
function New-Research([string]$Equity = 'READY', [string]$Etf = 'READY') {
    [pscustomobject]@{ radars = @{ EQUITY = (New-State $Equity 2630); ETF = (New-State $Etf) } }
}
$script:Request = {
    param($url, $path, $token, $method)
    $script:Calls += "$method $path"
    if ($method -eq 'POST') { $script:Posts++; return @{ status = 'COMPLETED' } }
    if ($path -like '*market-universe*') { $script:Reads++; return $script:Portfolio }
    return $script:Research
}
$script:Arguments = @{ BaseUrl = 'http://localhost:18080'; AccessToken = 'SYNTHETIC_TEST_ONLY'; MaxPolls = 3; PollSeconds = 0; Delay = { param($seconds) }; Request = $script:Request }

Test-Case 'Read-only check does not initialize an empty ETF universe' {
    $script:Portfolio = New-Portfolio -Etf BLOCKED; $script:Portfolio.etf.canonical_count = 0
    $script:Research = New-Research -Etf BLOCKED
    $result = Invoke-LocalRadarPrerequisites @script:Arguments
    Assert (-not $result.Ready) 'Empty universe cannot be ready'
    Assert ($script:Posts -eq 0) 'Read-only check must not POST'
}
Test-Case 'Populated repeated deployment is a provider-free no-op' {
    $script:Portfolio = New-Portfolio; $script:Research = New-Research
    $result = Invoke-LocalRadarPrerequisites @script:Arguments -Initialize
    Assert $result.Ready 'Both canonical and research prerequisites should pass'
    Assert ($script:Posts -eq 0) 'No reinitialization when canonical state remains valid'
}
Test-Case 'Initialization requires a fresh durable readiness read' {
    $script:Research = New-Research
    $arguments = $script:Arguments.Clone()
    $arguments.Request = {
        param($url, $path, $token, $method)
        $script:Calls += "$method $path"
        if ($method -eq 'POST') { $script:Posts++; return @{ status = 'COMPLETED' } }
        if ($path -like '*market-universe*') {
            $script:Reads++
            if ($script:Reads -eq 1) { return (New-Portfolio -Etf BLOCKED) }
            return (New-Portfolio)
        }
        return $script:Research
    }
    $result = Invoke-LocalRadarPrerequisites @arguments -Initialize
    Assert $result.Ready 'Expected successful initialization then readiness'
    Assert ($script:Posts -eq 1 -and $script:Reads -eq 2) 'Exactly one mutation and a subsequent verification'
}
Test-Case 'ETF classification can initialize before Equity becomes executable' {
    $arguments = $script:Arguments.Clone()
    $arguments.Request = {
        param($url, $path, $token, $method)
        if ($method -eq 'POST') { $script:Posts++; return @{ status = 'COMPLETED' } }
        if ($path -like '*market-universe*') {
            if ($script:Posts) { return (New-Portfolio) }
            $state = New-Portfolio -Equity BLOCKED -Etf BLOCKED
            $state.etf_initialization_allowed = $true
            return $state
        }
        if ($script:Posts) { return (New-Research) }
        return (New-Research -Equity BLOCKED -Etf BLOCKED)
    }
    $result = Invoke-LocalRadarPrerequisites @arguments -Initialize
    Assert ($result.Ready -and $script:Posts -eq 1) 'Do not deadlock the classification prerequisite with Equity execution readiness'
}
Test-Case 'Waits for concurrent Equity reference import without initializing ETF' {
    $script:Portfolio = New-Portfolio -Equity INITIALIZING -Etf BLOCKED
    $script:Research = New-Research -Equity INITIALIZING -Etf BLOCKED
    $result = Invoke-LocalRadarPrerequisites @script:Arguments -Initialize
    Assert (-not $result.Ready -and $script:Reads -eq 3 -and $script:Posts -eq 0) 'Bounded wait must not race the Equity import'
}
Test-Case 'Official source failure is not automatically retried' {
    $script:Portfolio = New-Portfolio -Etf FAILED; $script:Research = New-Research -Etf FAILED
    $result = Invoke-LocalRadarPrerequisites @script:Arguments -Initialize
    Assert (-not $result.Ready -and $script:Posts -eq 1) 'Failed initialization must remain blocked with one bounded attempt'
}
Test-Case 'A busy shared lease retries admission within the bound' {
    $arguments = $script:Arguments.Clone()
    $arguments.Request = {
        param($url, $path, $token, $method)
        if ($method -eq 'POST') {
            $script:Posts++
            if ($script:Posts -eq 1) { return @{ status = 'INITIALIZING' } }
            return @{ status = 'COMPLETED' }
        }
        if ($path -like '*market-universe*') {
            if ($script:Posts -lt 2) { return (New-Portfolio -Etf BLOCKED) }
            return (New-Portfolio)
        }
        return (New-Research)
    }
    $result = Invoke-LocalRadarPrerequisites @arguments -Initialize
    Assert ($result.Ready -and $script:Posts -eq 2) 'Only busy admission may be retried; no extra source pass'
}
Test-Case 'Unknown canonical count remains blocked instead of becoming zero' {
    $script:Portfolio = New-Portfolio; $script:Research = New-Research -Etf BLOCKED
    $script:Research.radars.ETF.canonical_count = $null
    $result = Invoke-LocalRadarPrerequisites @script:Arguments
    Assert (-not $result.Ready -and $null -eq $result.Etf.canonical_count) 'Preserve unavailable count'
}
Test-Case 'Kubernetes and canonical readiness cannot mask research dependency failure' {
    $script:Portfolio = New-Portfolio; $script:Research = New-Research -Etf BLOCKED
    $result = Invoke-LocalRadarPrerequisites @script:Arguments -Initialize
    Assert (-not $result.Ready -and $script:Posts -eq 0) 'Dependencies must independently pass'
}
Test-Case 'Reference initialization is deferred while either Radar has an active cycle' {
    $script:Portfolio = New-Portfolio -Etf BLOCKED; $script:Research = New-Research -Equity BLOCKED -Etf BLOCKED
    $script:Research.radars.EQUITY | Add-Member -NotePropertyName active_cycle_id -NotePropertyValue 'synthetic-active-cycle'
    $result = Invoke-LocalRadarPrerequisites @script:Arguments -Initialize
    Assert (-not $result.Ready -and $script:Posts -eq 0) 'Do not initialize during active research'
}
Test-Case 'Malformed contract fails closed without initialization' {
    $script:Portfolio = @{ equity = @{ status = 'READY'; canonical_count = '2630' }; etf = (New-State) }
    try { $null = Invoke-LocalRadarPrerequisites @script:Arguments -Initialize; throw 'Expected refusal' }
    catch { Assert ($_.Exception.Message -like 'Invalid canonical*') 'Unexpected refusal' }
    Assert ($script:Posts -eq 0) 'No mutation for malformed input'
}
Test-Case 'Execution flag must be a true boolean' {
    $script:Portfolio = New-Portfolio; $script:Research = New-Research
    $script:Research.radars.ETF.can_submit = 'false'
    try { $null = Invoke-LocalRadarPrerequisites @script:Arguments; throw 'Expected refusal' }
    catch { Assert ($_.Exception.Message -like 'Invalid Research*') 'Unexpected refusal' }
}
Test-Case 'READY cannot contradict blocking diagnostics or an active cycle' {
    foreach ($variant in @('codes','active_cycle_id','blocked_can_submit')) {
        $script:Portfolio = New-Portfolio; $script:Research = New-Research
        switch ($variant) {
            codes { $script:Research.radars.ETF.codes = @(@{ code = 'SYNTHETIC_BLOCK'; message = 'Blocked'; retryable = $true }) }
            active_cycle_id { $script:Research.radars.ETF | Add-Member -NotePropertyName active_cycle_id -NotePropertyValue 'synthetic-cycle' }
            blocked_can_submit { $script:Research.radars.ETF.status = 'BLOCKED' }
        }
        try { $null = Invoke-LocalRadarPrerequisites @script:Arguments; throw 'Expected refusal' }
        catch { Assert ($_.Exception.Message -like 'Invalid Research*') 'Contradictory readiness must fail closed' }
    }
}
Test-Case 'Remote initialization URL refused before requests' {
    $arguments = $script:Arguments.Clone(); $arguments.BaseUrl = 'https://example.invalid'
    try { $null = Invoke-LocalRadarPrerequisites @arguments -Initialize; throw 'Expected refusal' }
    catch { Assert ($_.Exception.Message -like '*loopback*') 'Unexpected refusal' }
    Assert ($script:Calls.Count -eq 0) 'Remote URL should never receive a request'
}
Test-Case 'Invalid route, password and token never appear in generated error' {
    $module = Get-Module RadarDeploymentReadiness
    & $module {
        function Invoke-RestMethod { throw 'SYNTHETIC_PRIVATE_PAYLOAD' }
        try {
            $null = Get-LocalRadarAdminSession -BaseUrl 'http://localhost:18080' -Email 'synthetic@example.invalid' -Password 'SYNTHETIC_PRIVATE_PASSWORD'
            throw 'Expected refusal'
        } catch {
            if ($_.Exception.Message -match 'SYNTHETIC_PRIVATE') { throw 'Unsafe error text' }
            if ($_.Exception.Message -notlike 'Radar readiness request failed*') { throw 'Unexpected refusal' }
        }
    }
}
Test-Case 'Fresh startup never submits research and gates its ready message' {
    $tokens = $null; $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot '../../../platform.ps1'), [ref]$tokens, [ref]$errors)
    Assert ($errors.Count -eq 0) 'Platform must parse'
    $node = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Start-Platform' }, $true)
    $text = $node.Extent.Text
    Assert ($text -notmatch 'Invoke-InitialOpportunityCycleAfterCleanDeploy') 'No legacy initial cycle path on startup'
    Assert ($text.IndexOf('Invoke-RadarDeploymentReadiness -Initialize') -lt $text.IndexOf('Platform and manual Radars are ready')) 'Business gate must precede the success banner'
    Assert ($text.IndexOf('Resolve-ApplicationUrl') -lt $text.IndexOf('Invoke-FirstAdminBootstrapIfNeeded')) 'Gateway must be reachable before authenticated initialization'
    Assert (-not (($script:Calls -join ' ') -match '/cycles|/run')) 'No research submission route'
}
Test-Case 'Blocked fresh startup does not save success or clean images' {
    $tokens = $null; $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot '../../../platform.ps1'), [ref]$tokens, [ref]$errors)
    $node = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Start-Platform' }, $true)
    . ([scriptblock]::Create($node.Extent.Text))
    $Component = $null; $Profile = $null; $SkipBuild = $true; $NoBrowser = $true
    foreach ($name in @('Assert-LocalPrerequisites','Ensure-RuntimeDirectory','Initialize-ImageTag','Ensure-Cluster',
        'Ensure-DevSecrets','Validate-Helm','Write-Step','Import-ImagesIntoK3d','Deploy-Helm',
        'Set-ImmutableDeploymentImages','Apply-LocalRuntimeNormalization','Wait-ForDeployments',
        'Assert-ImmutableDeploymentImages','Invoke-FirstAdminBootstrapIfNeeded')) {
        Set-Item -Path "function:$name" -Value { }
    }
    function Get-ImageDefinitions { [pscustomobject]@{ Name = 'synthetic-component' } }
    function Resolve-ApplicationUrl { 'http://localhost:18080' }
    function Invoke-RadarDeploymentReadiness { throw 'SYNTHETIC_RADAR_BLOCKED' }
    function Save-SuccessfulFullImageTag { throw 'Success must not be recorded' }
    function Remove-OldApplicationImages { throw 'Images must not be cleaned' }
    function Start-Process { throw 'Browser must not open' }
    try { Start-Platform; throw 'Expected blocked startup' }
    catch { Assert ($_.Exception.Message -eq 'SYNTHETIC_RADAR_BLOCKED') 'Readiness failure must stop startup success flow' }
}
Write-Host "RESULT: $script:Passed passed; 0 failed; 0 skipped"
