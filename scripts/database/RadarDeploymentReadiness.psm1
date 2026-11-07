# LOCAL post-deployment business readiness. No Kubernetes/SQL commands or research submission.
function Assert-LocalRadarUrl {
    param([string]$BaseUrl)
    $uri = $null
    if (-not [Uri]::TryCreate($BaseUrl, [UriKind]::Absolute, [ref]$uri) -or
        $uri.Scheme -notin @('http', 'https') -or -not $uri.IsLoopback -or
        $uri.UserInfo -or $uri.Query -or $uri.Fragment -or $uri.AbsolutePath -ne '/') {
        throw 'Radar deployment initialization requires a loopback gateway URL without credentials or a path.'
    }
}

function Invoke-LocalRadarApi {
    param([string]$BaseUrl, [string]$Path, [string]$AccessToken, [string]$Method = 'GET', $Body)
    Assert-LocalRadarUrl $BaseUrl
    $allowed = @('/api/v1/auth/login', '/api/v1/market-universe/india/radars/readiness',
        '/api/v1/market-universe/india/nse-etf/initialize', '/api/v1/research/radars/readiness')
    if ($Path -notin $allowed) { throw 'Unsupported Radar readiness operation.' }
    $parameters = @{ Uri = ($BaseUrl.TrimEnd('/') + $Path); Method = $Method; TimeoutSec = 180; ErrorAction = 'Stop' }
    if ($AccessToken) { $parameters.Headers = @{ Authorization = "Bearer $AccessToken" } }
    if ($null -ne $Body) {
        $parameters.ContentType = 'application/json'
        $parameters.Body = ($Body | ConvertTo-Json -Compress)
    }
    try { Invoke-RestMethod @parameters }
    catch {
        # Do not echo exception/response bodies, request headers, login credentials or tokens.
        $status = 0
        if ($_.Exception.Response) { $status = [int]$_.Exception.Response.StatusCode }
        if ($status -eq 409 -and $Path -eq '/api/v1/market-universe/india/nse-etf/initialize') {
            return [pscustomobject]@{ status = 'INITIALIZING'; code = 'ETF_BOOTSTRAP_IN_PROGRESS' }
        }
        throw "Radar readiness request failed (HTTP $status). Check gateway availability and ADMIN authorization; retry radar-initialize."
    }
}

function Get-LocalRadarAdminSession {
    param([string]$BaseUrl, [string]$Email, [string]$Password)
    $session = Invoke-LocalRadarApi -BaseUrl $BaseUrl -Path '/api/v1/auth/login' -Method POST -Body @{ email = $Email; password = $Password }
    if (-not $session.accessToken -or @($session.user.roles) -notcontains 'ADMIN') {
        throw 'Radar initialization requires an authenticated ADMIN account.'
    }
    return [string]$session.accessToken
}

function Test-LocalRadarState {
    param($State, [switch]$Execution)
    if ($null -eq $State -or $State.status -notin @('INITIALIZING', 'READY', 'BLOCKED', 'FAILED')) { return $false }
    if ($State.codes -isnot [System.Collections.IList] -or $State.codes.Count -gt 64) { return $false }
    foreach ($diagnostic in $State.codes) {
        if ($diagnostic.code -isnot [string] -or $diagnostic.code -cnotmatch '^[A-Z][A-Z0-9_]{0,95}$' -or
            $diagnostic.message -isnot [string] -or $diagnostic.message.Length -gt 300 -or
            $diagnostic.retryable -isnot [bool]) { return $false }
    }
    if ($State.status -eq 'READY' -and ($State.codes.Count -ne 0 -or $State.active_cycle_id)) { return $false }
    if ($Execution -and ($State.can_submit -isnot [bool] -or $State.can_submit -ne ($State.status -eq 'READY'))) { return $false }
    if ($null -eq $State.canonical_count) { return $State.status -ne 'READY' }
    return ($State.canonical_count -is [ValueType] -and $State.canonical_count -isnot [bool] -and
        $State.canonical_count -ge 0 -and $State.canonical_count -eq [math]::Floor($State.canonical_count) -and
        ($State.status -ne 'READY' -or $State.canonical_count -gt 0))
}

function Invoke-LocalRadarPrerequisites {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)][string]$BaseUrl,
        [Parameter(Mandatory)][string]$AccessToken,
        [switch]$Initialize,
        [ValidateRange(1, 120)][int]$MaxPolls = 120,
        [ValidateRange(1, 1800)][int]$TimeoutSeconds = 600,
        [ValidateRange(0, 10)][int]$PollSeconds = 5,
        [scriptblock]$Request = { param($url, $path, $token, $method) Invoke-LocalRadarApi -BaseUrl $url -Path $path -AccessToken $token -Method $method },
        [scriptblock]$Delay = { param($seconds) Start-Sleep -Seconds $seconds }
    )
    Assert-LocalRadarUrl $BaseUrl
    $attempted = $false
    $result = $null
    $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    for ($poll = 0; $poll -lt $MaxPolls -and [DateTime]::UtcNow -lt $deadline; $poll++) {
        $portfolio = & $Request $BaseUrl '/api/v1/market-universe/india/radars/readiness' $AccessToken 'GET'
        if (-not (Test-LocalRadarState $portfolio.equity) -or -not (Test-LocalRadarState $portfolio.etf) -or
            $portfolio.etf_initialization_allowed -isnot [bool]) {
            throw 'Invalid canonical Radar readiness response; refusing to initialize or declare readiness.'
        }
        Write-Verbose "Canonical readiness: Equity=$($portfolio.equity.status), ETF=$($portfolio.etf.status); poll $($poll + 1)/$MaxPolls."
        $research = & $Request $BaseUrl '/api/v1/research/radars/readiness' $AccessToken 'GET'
        $equity = $research.radars.EQUITY
        $etf = $research.radars.ETF
        if (-not (Test-LocalRadarState $equity -Execution) -or -not (Test-LocalRadarState $etf -Execution)) {
            throw 'Invalid Research Engine Radar readiness response; refusing to declare readiness.'
        }
        $active = ($equity.active_cycle_id -or $etf.active_cycle_id)
        if ($Initialize -and $active) {
            return [pscustomobject]@{ Ready = $false; Equity = $equity; Etf = $etf; InitializationAttempted = $attempted }
        }
        # Wait for the scheduled canonical reference import, not provider quote/mapping acquisition.
        if ($Initialize -and -not $attempted -and $portfolio.etf_initialization_allowed -and
            $portfolio.etf.status -in @('BLOCKED', 'FAILED')) {
            $initialization = & $Request $BaseUrl '/api/v1/market-universe/india/nse-etf/initialize' $AccessToken 'POST'
            # A busy lease has not fetched a source or attempted initialization. Only admission
            # conflicts may be retried inside this bounded loop; never retry a failed source pass.
            if ($initialization.status -eq 'INITIALIZING') {
                if ($poll + 1 -lt $MaxPolls) { & $Delay $PollSeconds }
            } else { $attempted = $true }
            # A response is never proof of readiness. Re-read durable canonical state.
            continue
        }
        $ready = ($portfolio.equity.status -eq 'READY' -and $portfolio.etf.status -eq 'READY' -and
            $equity.status -eq 'READY' -and $etf.status -eq 'READY' -and $equity.can_submit -and $etf.can_submit)
        $result = [pscustomobject]@{ Ready = $ready; Equity = $equity; Etf = $etf; InitializationAttempted = $attempted }
        if ($ready -or -not $Initialize) { return $result }
        $initializing = ($portfolio.equity.status -eq 'INITIALIZING' -or $portfolio.etf.status -eq 'INITIALIZING')
        if (-not $initializing) { return $result }
        if ($poll + 1 -lt $MaxPolls) { & $Delay $PollSeconds }
    }
    if ($result) { return $result }
    throw 'Canonical initialization exceeded the bounded readiness check. Retry radar-readiness; never resubmit a research cycle to initialize instruments.'
}

Export-ModuleMember -Function Invoke-LocalRadarPrerequisites, Get-LocalRadarAdminSession
