# Real compatibility loader and the real enforcement-proof functions; all native I/O is mocked.
# Deterministic: no kubectl, docker, iptables, registry, sleep or cluster access.
$ErrorActionPreference='Stop'
$root=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../..'))
. (Join-Path $root 'scripts/database/DeploymentSafety.ps1')
$script:Passed=0
function Assert($Value,$Message) { if (-not $Value) { throw $Message } }
function Test($Name,[scriptblock]$Body) { & $Body; $script:Passed++; Write-Output "PASS $Name" }
function Throws([scriptblock]$Body,$Pattern) { try { & $Body } catch { Assert ($_.Exception.Message -like $Pattern) "Unexpected error: $($_.Exception.Message)"; return }; throw 'Expected rejection' }

# --- fixtures -------------------------------------------------------------
function New-Snapshot {
    param([string]$PodChain='KUBE-POD-FW-ABC',[string]$PolicyChain='KUBE-NWPLCY-DEF',[long]$Packets=7,[string]$Extra='')
    $lines=@(
        '*filter'
        ':KUBE-ROUTER-FORWARD - [0:0]'
        ":$PodChain - [0:0]"
        ":$PolicyChain - [0:0]"
        "[0:0] -A KUBE-ROUTER-FORWARD -d 10.42.2.51/32 -m comment --comment `"reviewed pod`" -j $PodChain"
        "[0:0] -A $PodChain -d 10.42.2.51/32 -m comment --comment `"research-bootstrap-isolation`" -j $PolicyChain"
    )
    if ($Extra) { $lines+=("[0:0] -A $PodChain "+$Extra) }
    $lines+="[$Packets`:420] -A $PodChain -m comment --comment `"deny ingress`" -j REJECT --reject-with icmp-port-unreachable"
    $lines+='COMMIT'
    return ($lines -join "`n")
}
function Set-Snapshots([string[]]$Items) { $script:Snapshots=[Collections.Generic.Queue[string]]::new(); foreach($i in $Items) { $script:Snapshots.Enqueue($i) } }
function Reset-Proof {
    $selector=@{matchLabels=@{component='research-engine'}}
    $script:Gate=@{ResearchPod='research-engine-reviewed';ResearchUID='reviewed-uid';PodIP='10.42.2.51';ServiceIP='10.43.139.131';Callers=@('reviewed-caller');Selector=$selector}
    $script:ActiveIsolationGate=$script:Gate
    $script:Pod=@{metadata=@{uid='reviewed-uid'};spec=@{nodeName='k3d-ai-investment-dev-server-0'};status=@{podIP='10.42.2.51';phase='Running'}}
    $script:PolicyItem=@{metadata=@{name='research-bootstrap-isolation';uid='policy-uid'};spec=@{podSelector=$selector;policyTypes=@('Ingress')}}
    $script:PolicyRV=[Collections.Generic.Queue[string]]::new(); $script:LastRV='10'
    Set-Snapshots @((New-Snapshot -Packets 7),(New-Snapshot -Packets 9))
    $script:NativeCalls=@(); $script:Retries=0; $script:SnapshotExit=0
    $script:Probe=@{ExitCode=1;StdOut='';StdErr='bash: /dev/tcp/10.42.2.51/8000: Connection refused; command terminated with exit code 1'}
}
function Wait-DeploymentIsolationProofRetry { $script:Retries++ }
function Invoke-DeploymentKubectl {
    param($Arguments)
    if ($Arguments[1] -ceq 'networkpolicies') {
        if ($script:PolicyRV.Count -gt 0) { $script:LastRV=$script:PolicyRV.Dequeue() }
        $item=@{metadata=@{name=$script:PolicyItem.metadata.name;uid=$script:PolicyItem.metadata.uid;resourceVersion=$script:LastRV};spec=$script:PolicyItem.spec}
        return (@{items=@($item)} | ConvertTo-Json -Depth 10 -Compress)
    }
    if ($Arguments[1] -ceq 'pod') { return ($script:Pod | ConvertTo-Json -Depth 8 -Compress) }
    throw 'Unmocked Kubernetes boundary'
}
function Invoke-DeploymentNativeCommand {
    param($Program,$Arguments)
    $script:NativeCalls+=,@{program=$Program;arguments=$Arguments}
    if ($Program -eq 'kubectl') { return $script:Probe }
    Assert ($Program -ceq 'docker' -and $Arguments[1] -ceq 'k3d-ai-investment-dev-server-0') 'Wrong runtime/node'
    if ($Arguments[2] -ceq 'iptables-save') {
        Assert ($Arguments[3] -ceq '-c') 'Counters must come from the same atomic iptables-save snapshot'
        if ($script:SnapshotExit -ne 0) { return @{ExitCode=$script:SnapshotExit;StdOut='';StdErr='unavailable'} }
        if ($script:Snapshots.Count -eq 0) { throw 'Unexpected extra firewall read' }
        return @{ExitCode=0;StdOut=$script:Snapshots.Dequeue();StdErr=''}
    }
    throw 'Unmocked native boundary (a separate iptables -L counter read is forbidden)'
}
function Probe-Denied { Invoke-IsolationProbe reviewed-caller 10.42.2.51 8000 -Denied }
function Probe-Count { return @($script:NativeCalls | Where-Object program -eq 'kubectl').Count }

# --- loader and state reader ---------------------------------------------
Test 'compatibility loader includes every enforcement-proof dependency' {
    foreach ($n in 'Get-VerifiedResearchRejectCounter','Get-DeploymentResearchEnforcementState','Compare-DeploymentRejectEnforcement','Get-DeploymentIsolationPolicyIdentity','Wait-DeploymentIsolationProofRetry') {
        Assert ([bool](Get-Command $n -CommandType Function)) "$n missing"
    }
}
Test 'state binds counter to pod chain, policy chain, node and one atomic snapshot' {
    Reset-Proof; $s=Get-DeploymentResearchEnforcementState $script:Gate
    Assert ($s.Packets -eq 7 -and $s.PodChain -ceq 'KUBE-POD-FW-ABC' -and $s.PolicyChain -ceq 'KUBE-NWPLCY-DEF' -and $s.Node -ceq 'k3d-ai-investment-dev-server-0') 'State mismatch'
    Assert ($s.Fingerprint -cmatch '^[0-9a-f]{64}$') 'Fingerprint must be SHA-256 hex'
    Assert ($script:NativeCalls.Count -eq 1) 'Exactly one firewall read per state'
}
Test 'compatibility counter helper still returns the reject packet count' { Reset-Proof; Assert ((Get-VerifiedResearchRejectCounter $script:Gate) -eq 7) 'Counter mismatch' }
Test 'fingerprint changes when rule text changes under the same chain names' {
    Reset-Proof; Set-Snapshots @((New-Snapshot),(New-Snapshot -Extra '-m comment --comment "extra" -j RETURN'))
    $a=Get-DeploymentResearchEnforcementState $script:Gate; $b=Get-DeploymentResearchEnforcementState $script:Gate
    Assert ($a.PodChain -ceq $b.PodChain -and $a.Fingerprint -cne $b.Fingerprint) 'Rule-instance fingerprint must cover rule text'
}
Test 'fingerprint ignores packet counters' {
    Reset-Proof; Set-Snapshots @((New-Snapshot -Packets 1),(New-Snapshot -Packets 99))
    $a=Get-DeploymentResearchEnforcementState $script:Gate; $b=Get-DeploymentResearchEnforcementState $script:Gate
    Assert ($a.Fingerprint -ceq $b.Fingerprint) 'Counters must not alter rule identity'
}
Test 'pod recreation rejected before firewall I/O' { Reset-Proof; $script:Pod.metadata.uid='other'; Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*identity drift*'; Assert ($script:NativeCalls.Count -eq 0) 'Unexpected runtime read' }
Test 'changed pod IP rejected' { Reset-Proof; $script:Pod.status.podIP='10.42.2.99'; Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*identity drift*' }
Test 'unknown node rejected' { Reset-Proof; $script:Pod.spec.nodeName='unknown'; Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*Unexpected research node*' }
Test 'missing pod routing chain rejected' { Reset-Proof; Set-Snapshots @('*filter'); Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*routing chain absent*' }
Test 'ambiguous pod routing chains rejected' {
    Reset-Proof; Set-Snapshots @(((New-Snapshot) -replace 'COMMIT',"[0:0] -A KUBE-ROUTER-FORWARD -d 10.42.2.51/32 -j KUBE-POD-FW-OTHER`nCOMMIT"))
    Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*routing chain ambiguous*'
}
Test 'missing policy chain jump rejected' { Reset-Proof; Set-Snapshots @((New-Snapshot).Replace('research-bootstrap-isolation','other-policy')); Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*policy firewall jump missing*' }
Test 'undeclared firewall chain rejected' {
    Reset-Proof; Set-Snapshots @((((New-Snapshot) -split "`n") | Where-Object { $_ -notlike ':KUBE-NWPLCY-DEF *' }) -join "`n")
    Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*chain declaration missing*'
}
Test 'missing terminal REJECT rule rejected' { Reset-Proof; Set-Snapshots @((New-Snapshot).Replace('-j REJECT --reject-with icmp-port-unreachable','-j DROP')); Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*reject rule absent*' }
Test 'unavailable firewall snapshot rejected' { Reset-Proof; $script:SnapshotExit=1; Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*Cannot verify node firewall*' }
Test 'ambiguous reject counter rejected' {
    Reset-Proof; $dup='[1:60] -A KUBE-POD-FW-ABC -j REJECT --reject-with icmp-port-unreachable'
    Set-Snapshots @(((New-Snapshot) -replace 'COMMIT',"$dup`nCOMMIT")); Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*Ambiguous reject counter*'
}
Test 'snapshot without packet counters rejected' { Reset-Proof; Set-Snapshots @(((New-Snapshot) -replace '\[\d+:\d+\] ','')); Throws { Get-DeploymentResearchEnforcementState $script:Gate } '*lacks packet counters*' }

# --- pure comparison ------------------------------------------------------
Test 'comparison decides only inside one rule instance' {
    $base=@{Node='n';PodChain='P1';PolicyChain='N1';Fingerprint='f1';Packets=[long]4}
    $same=@{Node='n';PodChain='P1';PolicyChain='N1';Fingerprint='f1'}
    Assert ((Compare-DeploymentRejectEnforcement $base ($same+@{Packets=[long]5})) -ceq 'CounterIncreased') 'increase'
    Assert ((Compare-DeploymentRejectEnforcement $base ($same+@{Packets=[long]4})) -ceq 'CounterUnchanged') 'stable'
    Assert ((Compare-DeploymentRejectEnforcement $base ($same+@{Packets=[long]0})) -ceq 'CounterDecreased') 'decrease'
    foreach ($change in @(@{PodChain='P2'},@{PolicyChain='N2'},@{Fingerprint='f2'},@{Node='m'})) {
        $other=@{Node='n';PodChain='P1';PolicyChain='N1';Fingerprint='f1';Packets=[long]100}
        foreach ($k in $change.Keys) { $other[$k]=$change[$k] }
        Assert ((Compare-DeploymentRejectEnforcement $base $other) -ceq 'IdentityChanged') "A higher counter from a different rule instance must not count: $($change.Keys)"
    }
}

# --- end-to-end denial proof ---------------------------------------------
foreach ($target in @(@{host='10.43.139.131';port=80},@{host='10.42.2.51';port=8000})) {
    Test "verified refusal and increasing counter in a stable rule instance accepted: $($target.host)" {
        Reset-Proof; Invoke-IsolationProbe reviewed-caller $target.host $target.port -Denied
        $call=@($script:NativeCalls | Where-Object program -eq 'kubectl')[0]
        Assert (($call.arguments[0..8] -join '|') -ceq '--context|k3d-ai-investment-dev|-n|ai-investment|exec|pod/reviewed-caller|--|bash|-c') 'Probe remote argument boundary lost'
        Assert ((Probe-Count) -eq 1 -and $script:Retries -eq 0) 'A stable proof needs exactly one attempt'
    }
}
Test 'timeout cannot establish isolation even with a counter increase' { Reset-Proof; $script:Probe.ExitCode=124; Throws { Probe-Denied } '*exit=124*counter=7->9*' }
Test 'generic exit one cannot establish isolation' { Reset-Proof; $script:Probe.StdErr='command terminated with exit code 1'; Throws { Probe-Denied } '*refused=False*' }
Test 'stable counter cannot establish isolation' { Reset-Proof; Set-Snapshots @((New-Snapshot -Packets 7),(New-Snapshot -Packets 7)); Throws { Probe-Denied } '*counter=7->7*verdict=CounterUnchanged*' }
Test 'decreasing counter in the same rule instance cannot establish isolation' { Reset-Proof; Set-Snapshots @((New-Snapshot -Packets 7),(New-Snapshot -Packets 0)); Throws { Probe-Denied } '*counter=7->0*verdict=CounterDecreased*'; Assert ($script:Retries -eq 0) 'A reset inside one rule instance is not retried' }
Test 'chain replacement during the probe is never compared (4->1 case) and is retried from a fresh start' {
    Reset-Proof
    Set-Snapshots @((New-Snapshot -PodChain 'KUBE-POD-FW-OLD' -PolicyChain 'KUBE-NWPLCY-OLD' -Packets 4),(New-Snapshot -PodChain 'KUBE-POD-FW-NEW' -PolicyChain 'KUBE-NWPLCY-NEW' -Packets 1),
                   (New-Snapshot -PodChain 'KUBE-POD-FW-NEW' -PolicyChain 'KUBE-NWPLCY-NEW' -Packets 1),(New-Snapshot -PodChain 'KUBE-POD-FW-NEW' -PolicyChain 'KUBE-NWPLCY-NEW' -Packets 2))
    Probe-Denied
    Assert ((Probe-Count) -eq 2 -and $script:Retries -eq 1) 'Replaced chains require exactly one fresh independent attempt'
}
Test 'evidence from different attempts is never combined' {
    Reset-Proof
    Set-Snapshots @((New-Snapshot -PodChain 'KUBE-POD-FW-OLD' -Packets 4),(New-Snapshot -PodChain 'KUBE-POD-FW-NEW' -Packets 9),
                   (New-Snapshot -PodChain 'KUBE-POD-FW-NEW' -Packets 9),(New-Snapshot -PodChain 'KUBE-POD-FW-NEW' -Packets 9))
    Throws { Probe-Denied } '*verdict=CounterUnchanged*attempt=2/3*'
}
Test 'same chain names with different rule text count as a replaced rule instance' {
    Reset-Proof
    $x='-m comment --comment "extra" -j RETURN'
    Set-Snapshots @((New-Snapshot -Packets 4),(New-Snapshot -Packets 1 -Extra $x),(New-Snapshot -Packets 1 -Extra $x),(New-Snapshot -Packets 2 -Extra $x))
    Probe-Denied
    Assert ($script:Retries -eq 1) 'Changed rule text must trigger a fresh attempt'
}
Test 'continuous chain replacement fails closed after the bounded attempts' {
    Reset-Proof
    Set-Snapshots @((New-Snapshot -PodChain 'KUBE-POD-FW-A' -Packets 4),(New-Snapshot -PodChain 'KUBE-POD-FW-B' -Packets 1),
                   (New-Snapshot -PodChain 'KUBE-POD-FW-B' -Packets 1),(New-Snapshot -PodChain 'KUBE-POD-FW-C' -Packets 1),
                   (New-Snapshot -PodChain 'KUBE-POD-FW-C' -Packets 1),(New-Snapshot -PodChain 'KUBE-POD-FW-D' -Packets 1))
    Throws { Probe-Denied } '*verdict=IdentityChanged*attempt=3/3*'
    Assert ((Probe-Count) -eq 3 -and $script:Retries -eq 2) 'Retries must be bounded at three attempts'
}
Test 'a probe that was not refused is never retried or rescued by a chain change' {
    Reset-Proof; $script:Probe.ExitCode=124
    Set-Snapshots @((New-Snapshot -PodChain 'KUBE-POD-FW-A' -Packets 4),(New-Snapshot -PodChain 'KUBE-POD-FW-B' -Packets 1))
    Throws { Probe-Denied } '*exit=124*verdict=IdentityChanged*attempt=1/3*'
    Assert ((Probe-Count) -eq 1 -and $script:Retries -eq 0) 'No retry without a refusal'
}
Test 'REJECT rule disappearing after the probe fails closed without retry' {
    Reset-Proof; Set-Snapshots @((New-Snapshot -Packets 7),(New-Snapshot -Packets 9).Replace('-j REJECT --reject-with icmp-port-unreachable','-j DROP'))
    Throws { Probe-Denied } '*reject rule absent*'; Assert ($script:Retries -eq 0) 'Disappearance must not be retried'
}
Test 'policy firewall jump disappearing after the probe fails closed without retry' {
    Reset-Proof; Set-Snapshots @((New-Snapshot -Packets 7),(New-Snapshot -Packets 9).Replace('research-bootstrap-isolation','other-policy'))
    Throws { Probe-Denied } '*policy firewall jump missing*'; Assert ($script:Retries -eq 0) 'Disappearance must not be retried'
}
Test 'pod recreation during the probe fails closed' {
    Reset-Proof; $script:Pod.metadata.uid='other'; Throws { Probe-Denied } '*identity drift*'; Assert ((Probe-Count) -eq 0) 'No probe before identity is proven'
}
Test 'stale policy identity is rejected before any probe' {
    Reset-Proof; $script:Gate.PolicyUid='previously-reviewed-uid'
    Throws { Probe-Denied } '*policy replaced*'; Assert ($script:NativeCalls.Count -eq 0) 'No firewall read or probe against a replaced policy'
}
Test 'policy first seen is pinned for the rest of the run' { Reset-Proof; Probe-Denied; Assert ($script:Gate.PolicyUid -ceq 'policy-uid') 'Policy UID not pinned' }
Test 'policy modified during the probe is rejected' { Reset-Proof; $script:PolicyRV.Enqueue('10'); $script:PolicyRV.Enqueue('11'); Throws { Probe-Denied } '*policy changed during REJECT proof*' }
Test 'policy configuration drift is rejected' { Reset-Proof; $script:PolicyItem.spec.ingress=@(@{from=@(@{podSelector=@{}})}); Throws { Probe-Denied } '*Isolation policy drift*' }
Test 'unexpected caller rejected before probing' { Reset-Proof; Throws { Invoke-IsolationProbe other-caller 10.42.2.51 8000 -Denied } '*reviewed research service/pod*'; Assert ($script:NativeCalls.Count -eq 0) 'Unexpected probe' }
Test 'unexpected target rejected before probing' { Reset-Proof; Throws { Invoke-IsolationProbe reviewed-caller 10.42.2.99 8000 -Denied } '*reviewed research service/pod*'; Assert ($script:NativeCalls.Count -eq 0) 'Unexpected probe' }

# --- static guarantees ----------------------------------------------------
$tokens=$null; $errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $root 'platform.ps1'),[ref]$tokens,[ref]$errors)
function Get-FunctionText($Name) { return ($ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $Name},$true) | Select-Object -First 1).Extent.Text }
Test 'denial proof never trusts a bare counter helper or a separate counter read' {
    $probe=Get-FunctionText 'Invoke-IsolationProbe'; $state=Get-FunctionText 'Get-DeploymentResearchEnforcementState'
    Assert ($probe -notmatch 'Get-VerifiedResearchRejectCounter') 'Probe must use the identity-bound state'
    Assert ($probe -match 'Compare-DeploymentRejectEnforcement' -and $probe -match 'Get-DeploymentIsolationPolicyIdentity') 'Probe must compare rule instances and policy identity'
    Assert ($state -match "'iptables-save','-c'" -and $state -notmatch "'-L'") 'Counters must come from the same atomic snapshot'
}
Test 'artifact-only resume reuses published images: no Maven, Docker build, tag or push' {
    $core=Get-FunctionText 'Deploy-VerifiedRadarComponentsCore'
    Assert ($core -match '(?s)if \(\$ResumeAuditTag\) \{\s+Set-DeploymentPhase "VERIFY_EXISTING_IMAGE/\$name"\s+\$images\[\$name\]=Get-VerifiedRegistryImage \$name \$tag.*?continue') 'Resume must reuse the verified registry image'
    Assert ($core -match 'if \(\$java\.Count -and -not \$ResumeAuditTag\) \{\s+Set-DeploymentPhase .JAVA_PACKAGE.') 'Maven packaging must be skipped on resume'
    Assert ($core -match 'ResumeAuditTag -and \$NoCache') 'NoCache must stay invalid for resume'
    $resumeAt=$core.IndexOf('VERIFY_EXISTING_IMAGE')
    foreach ($needle in @("'docker' (`$buildArgs","'docker' @('push'","Set-DeploymentPhase `"BUILD/","Set-DeploymentPhase `"PUSH/")) {
        $at=$core.IndexOf($needle)
        Assert ($at -lt 0 -or $at -gt $resumeAt) "Build/push statement before the resume branch: $needle"
    }
    $mvnAt=$core.IndexOf("'mvn'")
    Assert ($mvnAt -gt $core.IndexOf('if ($java.Count -and -not $ResumeAuditTag)')) 'Maven must sit inside the non-resume guard'
    Assert ($core -notmatch "docker.{0,20}'tag'|docker tag") 'No image tagging in the deployment core'
}
Test 'resumed patches never touch the interrupted attempt''s files and the rollout applies the new path' {
    $core=Get-FunctionText 'Deploy-VerifiedRadarComponentsCore'
    Assert ($core -match 'New-DeploymentPatchPath -RuntimeDirectory \$RuntimeDir -Name \$name -Tag \$tag -Resume:\(\[bool\]\$ResumeAuditTag\)') 'Patch path must come from the collision-checked helper'
    Assert ($core -notmatch 'Copy-Item|interrupted-|Move-Item|Remove-Item') 'No copy/move/remove of original patches'
    Assert ($core -match '--patch-file.,\$patchPaths\[\$name\]') 'Rollout must apply the recorded unique patch path'
    Assert (([regex]::Matches($core,'Set-Content -LiteralPath \$path\b')).Count -eq 1) 'Exactly one patch write, to the helper path'
}
$tmp=Join-Path ([IO.Path]::GetTempPath()) ('resume-patch-tests-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
$tag='review-20261107-211558-30f5022be3a14f05b01ba510ff2ba104'
function Get-Sha($f) { return (Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash }
function New-OriginalPatch($name) {
    $f=Join-Path $tmp "$name-$tag.patch.json"
    [IO.File]::WriteAllBytes($f,[Text.Encoding]::ASCII.GetBytes('{"original":"interrupted attempt","name":"'+$name+'"}'))
    return $f
}
try {
    Test 'successful resume writes a new unique file; the original stays byte-for-byte unchanged' {
        $orig=New-OriginalPatch 'research-engine'; $before=Get-Sha $orig; $bytes=[IO.File]::ReadAllBytes($orig)
        $new=New-DeploymentPatchPath -RuntimeDirectory $tmp -Name 'research-engine' -Tag $tag -Resume
        Assert ($new -cne $orig -and -not (Test-Path -LiteralPath $new)) 'Resume path must be new'
        Assert ((Split-Path -Leaf $new) -cmatch "^research-engine-$tag\.resume-[0-9A-Za-z-]{8,100}\.patch\.json$") 'Unexpected resume file name'
        @{spec='resumed'} | ConvertTo-Json | Set-Content -LiteralPath $new -Encoding ASCII
        Assert ((Get-Sha $orig) -ceq $before) 'Original patch changed'
        Assert (([IO.File]::ReadAllBytes($orig) -join ',') -ceq ($bytes -join ',')) 'Original bytes changed'
        Assert ((Get-Content -LiteralPath $new -Raw) -match 'resumed') 'New patch not written'
    }
    Test 'each resumed attempt gets its own path' {
        $a=New-DeploymentPatchPath -RuntimeDirectory $tmp -Name 'frontend' -Tag $tag -Resume
        $b=New-DeploymentPatchPath -RuntimeDirectory $tmp -Name 'frontend' -Tag $tag -Resume
        Assert ($a -cne $b) 'Two resume attempts must not share a path'
    }
    Test 'collision fails closed and leaves the original and the colliding file untouched' {
        $orig=New-OriginalPatch 'api-gateway'; $before=Get-Sha $orig
        $first=New-DeploymentPatchPath -RuntimeDirectory $tmp -Name 'api-gateway' -Tag $tag -Resume -UniqueSuffix 'fixed-suffix-0001'
        [IO.File]::WriteAllText($first,'earlier resumed patch'); $firstHash=Get-Sha $first
        Throws { New-DeploymentPatchPath -RuntimeDirectory $tmp -Name 'api-gateway' -Tag $tag -Resume -UniqueSuffix 'fixed-suffix-0001' } '*refusing to overwrite*'
        Assert ((Get-Sha $orig) -ceq $before -and (Get-Sha $first) -ceq $firstHash) 'A failed resume attempt modified an existing artifact'
    }
    Test 'a non-resume run also refuses to overwrite an existing patch' {
        $orig=New-OriginalPatch 'portfolio-service'; $before=Get-Sha $orig
        Throws { New-DeploymentPatchPath -RuntimeDirectory $tmp -Name 'portfolio-service' -Tag $tag } '*refusing to overwrite*'
        Assert ((Get-Sha $orig) -ceq $before) 'Existing patch modified'
    }
    Test 'the resume helper can never return the original path' {
        foreach ($n in 'api-gateway','research-engine','portfolio-service','frontend') {
            $orig=Join-Path $tmp "$n-$tag.patch.json"
            1..20 | ForEach-Object { Assert ((New-DeploymentPatchPath -RuntimeDirectory $tmp -Name $n -Tag $tag -Resume) -cne $orig) 'Original path returned' }
        }
    }
    Test 'invalid component, tag or suffix is rejected' {
        Throws { New-DeploymentPatchPath -RuntimeDirectory $tmp -Name '..\evil' -Tag $tag -Resume } '*Invalid patch component*'
        Throws { New-DeploymentPatchPath -RuntimeDirectory $tmp -Name 'frontend' -Tag 'review-x' -Resume } '*Invalid patch review tag*'
        Throws { New-DeploymentPatchPath -RuntimeDirectory $tmp -Name 'frontend' -Tag $tag -Resume -UniqueSuffix '..\x' } '*Invalid patch suffix*'
    }
    Test 'a failure after the helper (patch never written) leaves the original unchanged' {
        $orig=New-OriginalPatch 'research-engine'; $before=Get-Sha $orig
        $p=New-DeploymentPatchPath -RuntimeDirectory $tmp -Name 'research-engine' -Tag $tag -Resume
        Throws { throw 'simulated failure after path allocation' } '*simulated*'
        Assert ((Get-Sha $orig) -ceq $before -and -not (Test-Path -LiteralPath $p)) 'Failed attempt altered artifacts'
    }
} finally { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }
Write-Output "$script:Passed tests passed; no external commands executed."
