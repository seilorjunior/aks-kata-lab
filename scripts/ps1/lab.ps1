#requires -Version 7.2
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'High')]
param(
    [Parameter(Mandatory)]
    [ValidateSet('Preflight', 'Doctor', 'Deploy', 'Preview', 'PrepareProvision', 'Configure', 'Verify', 'RunDemo', 'RunScenarios',
        'Benchmark', 'Compare', 'Status', 'Subscriptions', 'Smoke', 'Dashboard', 'Security', 'IsolationBoundaries', 'BlastRadius', 'Concurrency',
        'Memory', 'ColdRepeat', 'PairedBenchmark', 'PerformanceStudy', 'FailureRecovery', 'Capacity', 'AgentLoop', 'Stop', 'Start', 'InitializeTemplate', 'Cleanup', 'GuardDown',
        'FinalizeCleanup')]
    [string] $Action,
    [ValidateSet('auto', 'cold', 'template')]
    [string] $Mode = 'auto',
    [ValidateRange(3, 100)]
    [int] $Iterations = 30,
    [ValidateSet('all', 'invoice-reconciliation', 'incident-triage', 'sales-analysis',
        'ticket-routing', 'change-validation')]
    [string] $Scenario = 'all',
    [switch] $Check,
    [switch] $IncludeTemplate,
    [switch] $ColdImage,
    [switch] $Yes,
    [string] $Filter = '',
    [ValidateRange(0, 50)]
    [int] $Parallel = 0,
    [string] $Regions = '',
    [ValidateRange(1, 5)]
    [int] $Repeats = 1,
    [string] $Images = '',
    [ValidateRange(0, 2147483647)]
    [int] $Seed = 0,
    [ValidateSet('stub', 'openai', 'foundry')]
    [string] $Provider = 'stub',
    [ValidateSet('safe', 'node')]
    [string] $Recovery = 'safe'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($Action -eq 'PerformanceStudy' -and $Parallel -gt 3) {
    throw 'PerformanceStudy Parallel must be 0..3 (0 selects 3).'
}
# -Yes approves every prompt of this script (including privileged steps requested explicitly); azd may still ask.
# LAB_ASSUME_YES=1 does the same for unattended CI; never set it on a machine you use for anything else.
if ($Yes -or $env:LAB_ASSUME_YES -eq '1') { $ConfirmPreference = 'None' }
$projectRoot = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$config = Get-Content -LiteralPath (Join-Path $projectRoot 'lab.config.json') -Raw | ConvertFrom-Json -AsHashtable
$unrestrictedApiOverride = $env:LAB_ALLOW_UNRESTRICTED_API_SERVER
if ($unrestrictedApiOverride -and $unrestrictedApiOverride -ne '1') {
    throw 'LAB_ALLOW_UNRESTRICTED_API_SERVER accepts only 1 when explicitly allowing unrestricted API access.'
}
$allowUnrestrictedApiServer = $false
if ($config.Contains('AllowUnrestrictedApiServer')) {
    if ($config.AllowUnrestrictedApiServer -isnot [bool]) {
        throw 'AllowUnrestrictedApiServer must be a boolean.'
    }
    $allowUnrestrictedApiServer = $config.AllowUnrestrictedApiServer
}
if ($unrestrictedApiOverride -eq '1') {
    $allowUnrestrictedApiServer = $true
}
foreach ($entry in @{ KATA_RESOURCE_GROUP = 'ResourceGroup'; KATA_CLUSTER_NAME = 'ClusterName' }.GetEnumerator()) {
    $value = [Environment]::GetEnvironmentVariable($entry.Key)
    if ($value) {
        if ($value -notmatch '^[a-zA-Z0-9][a-zA-Z0-9-]{0,62}$') { throw "Invalid resource name in $($entry.Key)." }
        $config[$entry.Value] = $value
    }
}
$stateDirectory = Join-Path $projectRoot '.lab'
$stateFile = Join-Path $stateDirectory 'state.json'
$kubeconfig = Join-Path $stateDirectory 'kubeconfig'
$resultsDirectory = Join-Path $projectRoot 'results'
$manifestDirectory = Join-Path $projectRoot 'manifests'
$namespace = $config.Namespace
$script:state = $null

function Invoke-Native {
    param([string] $File, [string[]] $Arguments, [AllowNull()][string] $InputText)
    if ($null -ne $InputText) {
        $output = $InputText | & $File @Arguments
    }
    else {
        $output = & $File @Arguments
    }
    if ($LASTEXITCODE -ne 0) {
        throw "$File failed (exit $LASTEXITCODE): $($Arguments -join ' ')"
    }
    return $output
}

function Invoke-Az {
    param([string[]] $Arguments)
    if ($null -ne $script:state) {
        $Arguments += @('--subscription', $script:state.Subscription)
    }
    Invoke-Native -File az -Arguments ($Arguments + @('--only-show-errors'))
}

function Invoke-Kube {
    param([string[]] $Arguments, [AllowNull()][string] $InputText)
    Invoke-Native -File kubectl -Arguments (@('--kubeconfig', $kubeconfig) + $Arguments) -InputText $InputText
}

function Invoke-Azd {
    param([string[]] $Arguments)
    Invoke-Native -File azd -Arguments (@('--cwd', $projectRoot) + $Arguments)
}

function Save-State {
    $script:state | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $stateFile
}

function Assert-Tools {
    foreach ($tool in @('az', 'azd', 'kubectl')) {
        if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
            throw "Install $tool before running this action."
        }
    }
}

function Get-Preflight {
    Assert-Tools
    $cli = (Invoke-Az @('version', '-o', 'json')) | ConvertFrom-Json
    if ([version]$cli.'azure-cli' -lt [version]'2.80.0') {
        throw 'Azure CLI 2.80.0 or later is required.'
    }
    $account = (Invoke-Az @('account', 'show', '-o', 'json')) | ConvertFrom-Json
    $versions = (Invoke-Az @('aks', 'get-versions', '--location', $config.Location, '-o', 'json')) | ConvertFrom-Json -AsHashtable
    $stable = @($versions['values'] | Where-Object {
        $_['isPreview'] -ne $true -and [version]$_['version'] -ge [version]'1.34'
    } | Sort-Object { [version]$_.version } -Descending)
    if ($stable.Count -eq 0) { throw 'No stable Kubernetes version >= 1.34 found in this region.' }
    $version = $config.KubernetesVersion
    if (-not $version) { $version = $stable[0].version }
    if ([version]$version -lt [version]'1.34') { throw 'Kata v2 requires Kubernetes >= 1.34.' }
    $skus = @((Invoke-Az @('vm', 'list-skus', '--location', $config.Location,
        '--size', $config.VmSize, '--all', '-o', 'json')) | ConvertFrom-Json |
        Where-Object { $_.name -eq $config.VmSize -and $_.resourceType -eq 'virtualMachines' })
    if ($skus.Count -ne 1) { throw "VM size $($config.VmSize) was not found in the selected region." }
    $regionBlocks = @($skus[0].restrictions | Where-Object { $_.type -eq 'Location' })
    if ($regionBlocks.Count -gt 0) { throw 'This VM size has a regional subscription restriction.' }
    $generations = @($skus[0].capabilities | Where-Object { $_.name -eq 'HyperVGenerations' })
    if ($generations.Count -ne 1 -or $generations[0].value -notmatch 'V2') {
        throw 'The VM size must support generation 2.'
    }
    Write-Host "Subscription: $($account.name); region: $($config.Location); Kubernetes: $version"
    $systemSkus = @((Invoke-Az @('vm', 'list-skus', '--location', $config.Location,
        '--size', $config.SystemVmSize, '--all', '-o', 'json')) | ConvertFrom-Json |
        Where-Object { $_.name -eq $config.SystemVmSize -and $_.resourceType -eq 'virtualMachines' })
    if ($systemSkus.Count -ne 1 -or @($systemSkus[0].restrictions | Where-Object { $_.type -eq 'Location' }).Count -gt 0) {
        throw "System VM size $($config.SystemVmSize) is unavailable or restricted in the selected region."
    }
    Write-Host "System node $($config.SystemVmSize) and Kata node $($config.VmSize) will be billed, plus networking/disks. Check regional and family vCPU quota."
    Write-Host 'Nested virtualization and the required node image must also be available; see README.'
    return @{ Subscription = $account.id; KubernetesVersion = $version }
}

function Get-PublicIpv4 {
    try {
        $url = if ($env:LAB_PUBLIC_IP_URL) { $env:LAB_PUBLIC_IP_URL } else { 'https://api.ipify.org' }
        $address = "$(Invoke-RestMethod -Uri $url -TimeoutSec 10)".Trim()
        $parsed = $null
        if ([System.Net.IPAddress]::TryParse($address, [ref] $parsed) -and
            $parsed.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork) {
            return $address
        }
    }
    catch { }
    throw "Could not detect this machine's public IPv4 address (needs internet access). Put your CIDR in ApiServerAuthorizedIpRanges instead."
}

function Write-Check {
    param([ValidateSet('PASS', 'WARN', 'FAIL')][string] $Level, [string] $Name, [string] $Detail)
    Write-Host ('{0,-4} {1}: {2}' -f $Level, $Name, $Detail)
    if ($Level -eq 'FAIL') { $script:doctorFailed = $true }
}

function Invoke-Doctor {
    $script:doctorFailed = $false
    foreach ($tool in @('azd', 'kubectl')) {
        if (Get-Command $tool -ErrorAction SilentlyContinue) { Write-Check PASS "tool $tool" 'installed' }
        else { Write-Check FAIL "tool $tool" 'not installed' }
    }
    try { $cli = (Invoke-Az @('version', '-o', 'json')) | ConvertFrom-Json }
    catch { Write-Check FAIL 'azure cli' 'az version failed'; return }
    if ([version]$cli.'azure-cli' -ge [version]'2.80.0') { Write-Check PASS 'azure cli' $cli.'azure-cli' }
    else { Write-Check FAIL 'azure cli' "$($cli.'azure-cli'); 2.80.0 or later required" }
    try { $account = (Invoke-Az @('account', 'show', '-o', 'json')) | ConvertFrom-Json }
    catch { Write-Check FAIL 'subscription' 'not signed in; run az login'; return }
    Write-Check PASS 'subscription' $account.name
    $location = $config.Location
    if ($config.KataPool -eq 'kata' -and $namespace -eq 'kata-lab') {
        Write-Check PASS 'lab.config.json' 'KataPool and Namespace match the manifests'
    }
    else { Write-Check FAIL 'lab.config.json' 'keep KataPool=kata and Namespace=kata-lab' }
    try {
        $versions = (Invoke-Az @('aks', 'get-versions', '--location', $location, '-o', 'json')) | ConvertFrom-Json -AsHashtable
        $stable = @($versions['values'] | Where-Object {
            $_['isPreview'] -ne $true -and [version]$_['version'] -ge [version]'1.34'
        } | Sort-Object { [version]$_.version } -Descending)
        if ($stable.Count -eq 0) { Write-Check FAIL 'kubernetes' "no stable version >= 1.34 in $location" }
        elseif ($config.KubernetesVersion -and [version]$config.KubernetesVersion -lt [version]'1.34') {
            Write-Check FAIL 'kubernetes' "configured $($config.KubernetesVersion) is older than 1.34"
        }
        else {
            $shown = if ($config.KubernetesVersion) { $config.KubernetesVersion } else { $stable[0].version }
            Write-Check PASS 'kubernetes' "$shown available in $location"
        }
    }
    catch { Write-Check FAIL 'kubernetes' "cannot list versions for $location" }
    $size = $config.VmSize
    try {
        $sku = @((Invoke-Az @('vm', 'list-skus', '--location', $location, '--size', $size, '--all', '-o', 'json')) |
            ConvertFrom-Json | Where-Object { $_.name -eq $size -and $_.resourceType -eq 'virtualMachines' })
        $generation = @($sku[0].capabilities | Where-Object { $_.name -eq 'HyperVGenerations' -and $_.value -match 'V2' })
        $blocked = @($sku[0].restrictions | Where-Object { $_.type -eq 'Location' })
        if ($sku.Count -ne 1 -or $blocked.Count -gt 0 -or $generation.Count -ne 1) { throw 'unavailable' }
        Write-Check PASS 'vm size' "$size available with generation 2 in $location"
        $systemSku = @((Invoke-Az @('vm', 'list-skus', '--location', $location, '--size', $config.SystemVmSize, '--all', '-o', 'json')) |
            ConvertFrom-Json | Where-Object { $_.name -eq $config.SystemVmSize -and $_.resourceType -eq 'virtualMachines' })
        if ($systemSku.Count -ne 1 -or @($systemSku[0].restrictions | Where-Object { $_.type -eq 'Location' }).Count -gt 0) {
            throw 'system VM unavailable'
        }
        Write-Check PASS 'system vm size' "$($config.SystemVmSize) available in $location"
        $vcpu = @($sku[0].capabilities | Where-Object { $_.name -eq 'vCPUs' })
        $systemVcpu = @($systemSku[0].capabilities | Where-Object { $_.name -eq 'vCPUs' })
        $needed = if ($vcpu.Count -eq 1 -and $systemVcpu.Count -eq 1) { [int]$vcpu[0].value + [int]$systemVcpu[0].value } else { 0 }
        try {
            if ($needed -eq 0) { throw 'unknown vCPU count' }
            $usage = @((Invoke-Az @('vm', 'list-usage', '--location', $location, '-o', 'json')) | ConvertFrom-Json)
            $regionalRow = $usage | Where-Object { $_.name.value -eq 'cores' } | Select-Object -First 1
            $regional = [int]$regionalRow.limit - [int]$regionalRow.currentValue
            $familyRow = $usage | Where-Object { $_.name.value -ieq $sku[0].family } | Select-Object -First 1
            $familyFree = if ($null -ne $familyRow) { [int]$familyRow.limit - [int]$familyRow.currentValue } else { $null }
            if ($regional -lt $needed) { Write-Check FAIL 'regional vCPU quota' "$regional free, $needed needed" }
            elseif ($null -ne $familyFree -and $familyFree -lt $(if ($sku[0].family -eq $systemSku[0].family) { $needed } else { [int]$vcpu[0].value })) {
                Write-Check FAIL 'family vCPU quota' "$familyFree free of $($sku[0].family); insufficient for the configured nodes"
            }
            elseif ($sku[0].family -ne $systemSku[0].family -and
                ($systemFamilyRow = $usage | Where-Object { $_.name.value -ieq $systemSku[0].family } | Select-Object -First 1) -and
                ([int]$systemFamilyRow.limit - [int]$systemFamilyRow.currentValue) -lt [int]$systemVcpu[0].value) {
                Write-Check FAIL 'family vCPU quota' "Insufficient quota for $($systemSku[0].family)"
            }
            else {
                $familyText = if ($null -ne $familyFree) { $familyFree } else { 'unknown' }
                Write-Check PASS 'vCPU quota' "$needed needed; regional $regional free, family $familyText free"
            }
        }
        catch { Write-Check WARN 'vCPU quota' 'could not read usage; check it in the portal' }
    }
    catch { Write-Check FAIL 'vm size' "$size is unavailable, restricted, or lacks generation 2 in $location" }
    $featureState = try {
        "$(Invoke-Az @('feature', 'show', '--namespace', 'Microsoft.ContainerService',
            '--name', 'KataVMIsolationV2Preview', '--query', 'properties.state', '-o', 'tsv'))".Trim()
    } catch { '' }
    if ($featureState -eq 'Registered') { Write-Check PASS 'preview feature' 'KataVMIsolationV2Preview registered' }
    else {
        $shown = if ($featureState) { $featureState } else { 'unknown' }
        Write-Check WARN 'preview feature' "state '$shown'; PrepareProvision registers it and can take a while"
    }
    if (@($config.ApiServerAuthorizedIpRanges).Count -eq 0 -and -not $allowUnrestrictedApiServer) {
        Write-Check FAIL 'api server access' 'unrestricted access is disabled; set ApiServerAuthorizedIpRanges or explicitly set AllowUnrestrictedApiServer=true'
    }
    elseif (@($config.ApiServerAuthorizedIpRanges).Count -eq 0) {
        Write-Check WARN 'api server access' 'public and unrestricted by explicit opt-in; use only for a disposable lab'
    }
    else {
        Write-Check PASS 'api server access' "restricted to $(ConvertTo-Json -InputObject @($config.ApiServerAuthorizedIpRanges) -Compress)"
    }
}

function Test-SubscriptionReadable {
    param([string] $SubscriptionId)
    # Reading resource groups is the minimum this lab needs; it does not prove permission to create them.
    try {
        $null = Invoke-Native -File az -Arguments @('group', 'exists', '-n', $config.ResourceGroup, '-o', 'tsv',
            '--subscription', $SubscriptionId, '--only-show-errors')
        return $true
    }
    catch {
        return $false
    }
}

function Get-SubsetMismatch {
    param($Expected, $Actual, [string] $Path = '$')
    $isNumber = { param($v) $v -is [int] -or $v -is [long] -or $v -is [double] -or $v -is [decimal] }
    if ($Expected -is [System.Collections.IDictionary]) {
        if ($Actual -isnot [System.Collections.IDictionary]) { return "${Path}: expected an object" }
        foreach ($key in $Expected.Keys) {
            if (-not $Actual.Contains($key)) { "${Path}.${key}: missing"; continue }
            Get-SubsetMismatch -Expected $Expected[$key] -Actual $Actual[$key] -Path "${Path}.${key}"
        }
        return
    }
    if ($Expected -is [System.Collections.IList]) {
        if ($Actual -isnot [System.Collections.IList] -or $Actual.Count -ne $Expected.Count) {
            return "${Path}: expected $($Expected.Count) item(s)"
        }
        for ($i = 0; $i -lt $Expected.Count; $i++) {
            Get-SubsetMismatch -Expected $Expected[$i] -Actual $Actual[$i] -Path "${Path}[$i]"
        }
        return
    }
    $same = if ($null -eq $Expected) { $null -eq $Actual }
        elseif ($Expected -is [bool]) { $Actual -is [bool] -and $Actual -eq $Expected }
        elseif ($Expected -is [string]) { $Actual -is [string] -and $Actual -ceq $Expected }
        elseif (& $isNumber $Expected) { (& $isNumber $Actual) -and [double]$Actual -eq [double]$Expected }
        else { $false }
    if (-not $same) { "${Path}: expected '$Expected' but found '$Actual'" }
}

function Test-Expected {
    param([string] $Name, [string] $ReportJson)
    $expected = Get-Content -LiteralPath (Join-Path $projectRoot 'demo\expected.json') -Raw |
        ConvertFrom-Json -AsHashtable
    if (-not $expected.ContainsKey($Name)) { throw "No expected result is defined for $Name in demo\expected.json." }
    $found = @(Get-SubsetMismatch -Expected $expected[$Name] -Actual ($ReportJson | ConvertFrom-Json -AsHashtable))
    if ($found.Count -eq 0) { Write-Host "PASS $Name"; return $true }
    Write-Host "FAIL $Name"
    $found | ForEach-Object { Write-Host "  $_" }
    return $false
}

function Get-Stats {
    param([double[]] $Values)
    $sorted = @($Values | Sort-Object)
    $median = if ($sorted.Count % 2) { $sorted[[int][math]::Floor($sorted.Count / 2)] }
        else { ($sorted[$sorted.Count / 2 - 1] + $sorted[$sorted.Count / 2]) / 2 }
    [pscustomobject]@{
        Samples = $sorted.Count
        Mean = ($sorted | Measure-Object -Average).Average
        Median = $median
        P95 = $sorted[[int][math]::Ceiling(0.95 * $sorted.Count) - 1]
        Min = $sorted[0]
        Max = $sorted[-1]
    }
}

function Get-LatestBenchmark {
    param([string] $BenchmarkMode)
    if (-not (Test-Path -LiteralPath $resultsDirectory)) { return $null }
    $file = Get-ChildItem -LiteralPath $resultsDirectory -Filter "$BenchmarkMode-*.csv" -File |
        Sort-Object Name | Select-Object -Last 1
    if ($null -eq $file) { return $null }
    $rows = @(Import-Csv -LiteralPath $file.FullName)
    $stats = Get-Stats @($rows | ForEach-Object { [double]$_.Seconds })
    $client = if ($rows[0].PSObject.Properties['ClientSeconds']) {
        Get-Stats @($rows | ForEach-Object { [double]$_.ClientSeconds })
    }
    $harness = if ($rows[0].PSObject.Properties['Harness']) { $rows[0].Harness } else { '' }
    [pscustomobject]@{ Mode = $BenchmarkMode; File = $file.Name; Api = $stats; Client = $client; Node = $rows[0].NodeImage; Harness = $harness }
}

function Write-Comparison {
    $cold = Get-LatestBenchmark 'cold'
    $template = Get-LatestBenchmark 'template'
    if ($null -eq $cold -and $null -eq $template) { throw 'No benchmark results found. Run Benchmark first.' }
    $table = foreach ($item in (@($cold, $template) | Where-Object { $_ })) {
        [pscustomobject]@{
            Mode = $item.Mode; Samples = $item.Api.Samples
            Mean = '{0:N2}' -f $item.Api.Mean; Median = '{0:N2}' -f $item.Api.Median
            P95 = '{0:N2}' -f $item.Api.P95; Min = '{0:N2}' -f $item.Api.Min; Max = '{0:N2}' -f $item.Api.Max
            ClientMedian = if ($item.Client) { '{0:N2}' -f $item.Client.Median } else { 'n/a' }
            Harness = if ($item.Harness) { $item.Harness } else { 'unknown' }
            File = $item.File
        }
    }
    ($table | Format-Table -AutoSize | Out-String).TrimEnd() | Write-Host
    if ($null -eq $cold -or $null -eq $template) {
        Write-Host 'Only one mode has results; nothing to compare yet.'
        return
    }
    $delta = { param($a, $b) if ($a -eq 0) { 'n/a' } else { '{0:N0}%' -f (($b - $a) / $a * 100) } }
    Write-Host ("Median change cold -> template (API timestamps): {0} ({1:N2} s -> {2:N2} s)" -f
        (& $delta $cold.Api.Median $template.Api.Median), $cold.Api.Median, $template.Api.Median)
    $sameHarness = $cold.Harness -and $cold.Harness -eq $template.Harness
    if ($cold.Client -and $template.Client) {
        if ($sameHarness) {
            Write-Host ("Median change cold -> template (client observed): {0} ({1:N2} s -> {2:N2} s)" -f
                (& $delta $cold.Client.Median $template.Client.Median), $cold.Client.Median, $template.Client.Median)
        }
        else {
            Write-Host ("Client-observed medians not compared: the runs came from different or unknown scripts " +
                "(cold: '$($cold.Harness)', template: '$($template.Harness)'), so their kubectl overhead differs.")
        }
    }
    if ($cold.Api.Samples -lt 20 -or $template.Api.Samples -lt 20) {
        Write-Host 'Caution: fewer than 20 samples in a mode; treat the result as indicative.'
    }
    if ([math]::Abs($cold.Api.Median - $template.Api.Median) -lt 1) {
        Write-Host ('Caution: the median difference is below the 1 s API timestamp resolution; ' +
            $(if ($sameHarness) { 'prefer the client-observed medians.' } else { 'rerun both modes with the same script for finer client-observed timing.' }))
    }
    if ($cold.Node -ne $template.Node) { Write-Host 'Caution: the two runs used different node images.' }
    Write-Host 'Client-observed time includes kubectl process overhead in both modes. This is one node, image-cache-warm.'
}

function Read-State {
    if (-not (Test-Path -LiteralPath $stateFile)) { throw 'No lab state found. Run Deploy first.' }
    $script:state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
    foreach ($key in @('ResourceGroup', 'ClusterName', 'KataPool', 'Namespace')) {
        if ($script:state.$key -ne $config[$key]) {
            throw "Configuration $key differs from the recorded deployment. Restore the original configuration."
        }
    }
    $config.Location = $script:state.Location
}

function Assert-AzdContext {
    foreach ($key in @('AZURE_ENV_NAME', 'AZURE_SUBSCRIPTION_ID', 'AZURE_LOCATION')) {
        if (-not [Environment]::GetEnvironmentVariable($key)) {
            throw "Missing $key. Run this action through azd with a configured environment."
        }
    }
    if ($null -ne $script:state) {
        if (-not $script:state.PSObject.Properties['AzdEnvironment']) {
            throw 'Legacy CLI deployment detected. Clean it up using the original lab script before using azd.'
        }
        if ($env:AZURE_ENV_NAME -ne $script:state.AzdEnvironment -or
            $env:AZURE_SUBSCRIPTION_ID -ne $script:state.Subscription -or
            $env:AZURE_LOCATION -ne $script:state.Location) {
            throw 'The azd environment does not match the recorded lab. Refusing to change resources.'
        }
    }
}

function Initialize-AzdProvisionContext {
    if (-not $env:AZURE_ENV_NAME) {
        throw 'Missing AZURE_ENV_NAME. Create/select an environment with azd env new or azd env select.'
    }
    if ($null -ne $script:state) {
        if (-not $script:state.PSObject.Properties['AzdEnvironment'] -or
            $env:AZURE_ENV_NAME -ne $script:state.AzdEnvironment -or
            ($env:AZURE_SUBSCRIPTION_ID -and $env:AZURE_SUBSCRIPTION_ID -ne $script:state.Subscription) -or
            ($env:AZURE_LOCATION -and $env:AZURE_LOCATION -ne $script:state.Location)) {
            throw 'The azd environment does not match the recorded lab. Refusing to change resources.'
        }
    }
    $missing = @{}
    if (-not $env:AZURE_SUBSCRIPTION_ID) {
        if ($null -ne $script:state) {
            $missing.AZURE_SUBSCRIPTION_ID = $script:state.Subscription
            Write-Host 'Proposing the subscription from the recorded lab state.'
        }
        else {
            $account = (Invoke-Az @('account', 'show', '-o', 'json')) | ConvertFrom-Json
            if (-not $account.id) { throw 'Azure CLI did not return a subscription. Run az login and az account set first.' }
            if (-not (Test-SubscriptionReadable $account.id)) {
                throw ("The current Azure CLI subscription '$($account.name)' ($($account.id)) denies reading resource groups, so it is not proposed. " +
                    'Find one you can use with: .\scripts\ps1\lab.ps1 -Action Subscriptions -Filter <part of a name>, then run: ' +
                    "azd env set AZURE_SUBSCRIPTION_ID <id> --environment $($env:AZURE_ENV_NAME) and retry.")
            }
            $missing.AZURE_SUBSCRIPTION_ID = $account.id
            Write-Host "Proposing the current Azure CLI subscription: $($account.name)"
        }
    }
    if (-not $env:AZURE_LOCATION) {
        $missing.AZURE_LOCATION = $config.Location
        Write-Host "Proposing region: $($config.Location)"
    }
    if ($missing.Count -gt 0) {
        if (-not $PSCmdlet.ShouldProcess($env:AZURE_ENV_NAME,
            'Save missing azd subscription/location settings using the proposed context')) {
            throw 'Environment initialization was not approved. Set AZURE_SUBSCRIPTION_ID and AZURE_LOCATION with azd env set before provisioning.'
        }
        foreach ($key in $missing.Keys) {
            Invoke-Azd @('env', 'set', $key, $missing[$key], '--environment', $env:AZURE_ENV_NAME)
            [Environment]::SetEnvironmentVariable($key, $missing[$key])
        }
    }
    Assert-AzdContext
}

function Assert-Ownership {
    $exists = Invoke-Az @('group', 'exists', '-n', $config.ResourceGroup, '-o', 'tsv')
    if ("$exists".Trim() -eq 'true') {
        $group = (Invoke-Az @('group', 'show', '-n', $config.ResourceGroup, '-o', 'json')) |
            ConvertFrom-Json -AsHashtable
        $tags = $group['tags']
        if ($null -eq $tags -or $tags['kataLabOwner'] -ne $script:state.OwnershipToken -or
            $tags['azd-env-name'] -ne $script:state.AzdEnvironment) {
            throw 'Ownership tags do not match local state and azd environment. Refusing the operation.'
        }
    }
}

function Assert-Runtime {
    $pool = (Invoke-Az @('aks', 'nodepool', 'show', '-g', $config.ResourceGroup,
        '--cluster-name', $config.ClusterName, '-n', $config.KataPool, '-o', 'json')) | ConvertFrom-Json
    if ($pool.osSku -ne 'AzureLinux' -or $pool.workloadRuntime -ne 'KataVmIsolation') {
        throw 'The lab pool must use AzureLinux and KataVmIsolation.'
    }
    if ([version]$pool.orchestratorVersion -lt [version]'1.34') { throw 'The node pool requires Kubernetes >= 1.34.' }
    if ($pool.nodeImageVersion -notmatch '(\d{6}\.\d+\.\d+)$') {
        throw "Unrecognized node image: $($pool.nodeImageVersion)"
    }
    if ([version]$Matches[1] -lt [version]'202611.13.0') {
        throw "Node image $($pool.nodeImageVersion) is too old. Check regional rollout."
    }
    $runtime = (Invoke-Kube @('get', 'runtimeclass', 'kata-vm-isolation-v2', '-o', 'json')) | ConvertFrom-Json
    Write-Host "RuntimeClass scheduling overhead: $($runtime.overhead.podFixed.memory) (not measured RAM usage)"
    $nodes = (Invoke-Kube @('get', 'nodes', '-l',
        "kubernetes.azure.com/agentpool=$($config.KataPool)", '-o', 'json')) | ConvertFrom-Json
    if ($nodes.items.Count -ne 1) { throw 'This small lab expects exactly one Kata node.' }
    $node = $nodes.items[0]
    if ($node.metadata.labels.'kubernetes.azure.com/kata-vm-isolation-v2' -ne 'true') {
        throw 'The node is missing the managed Kata v2 label. Do not add that label manually.'
    }
    if (-not ($node.status.conditions | Where-Object { $_.type -eq 'Ready' -and $_.status -eq 'True' })) {
        throw 'The Kata node is not Ready.'
    }
    return $node.metadata.name
}

function Apply-Manifest {
    param([string] $Name)
    Invoke-Kube @('apply', '-f', (Join-Path $manifestDirectory $Name)) | Write-Host
}

function Get-PodTemplate {
    $output = Invoke-Kube @('create', '--dry-run=client', '--validate=false',
        '-f', (Join-Path $manifestDirectory 'isolation.yaml'), '-o', 'json')
    # kubectl prints either one List or one top-level JSON object per manifest document, depending on version.
    $documents = [System.Collections.Generic.List[object]]::new()
    $buffer = [System.Collections.Generic.List[string]]::new()
    foreach ($line in (@($output) -join "`n") -split "`r?`n") {
        if ($buffer.Count -eq 0 -and $line.Trim().Length -eq 0) { continue }
        $buffer.Add($line)
        if ($line.TrimEnd() -eq '}') {
            $documents.Add((($buffer -join "`n") | ConvertFrom-Json -AsHashtable))
            $buffer.Clear()
        }
    }
    if ($buffer.Count -gt 0) { $documents.Add((($buffer -join "`n") | ConvertFrom-Json -AsHashtable)) }
    if ($documents.Count -eq 1 -and $documents[0].ContainsKey('items')) { return $documents[0].items[1] }
    if ($documents.Count -ge 2) { return $documents[1] }
    throw 'Could not read the guest pod template from isolation.yaml.'
}

function New-Session {
    param([string] $Name, [string] $Node)
    $pod = Get-PodTemplate
    $pod.metadata.name = $Name
    $pod.spec.nodeSelector['kubernetes.io/hostname'] = $Node
    Invoke-Kube -Arguments @('create', '-f', '-') -InputText ($pod | ConvertTo-Json -Depth 30) | Write-Host
}

function Remove-Sessions {
    Invoke-Kube @('-n', $namespace, 'delete', 'pods', '-l',
        'app.kubernetes.io/part-of=kata-v2-lab', '--wait=true', '--timeout=180s') | Write-Host
}

function Get-PythonPath {
    foreach ($candidate in @(Get-Command python3, python -ErrorAction SilentlyContinue)) {
        # The Windows Store alias can exist without a working interpreter.
        & $candidate.Source -c 'pass' 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { return $candidate.Source }
    }
    throw 'Install Python 3 to run this action.'
}

function Get-ApiServerAuthorizedIpRangesJson {
    if ($config.ApiServerAuthorizedIpRanges -isnot [array]) {
        throw 'ApiServerAuthorizedIpRanges must be an array of IPv4 CIDR strings.'
    }
    $ranges = @($config.ApiServerAuthorizedIpRanges)
    if ($ranges -contains 'auto') {
        $address = Get-PublicIpv4
        Write-Host "Restricting the AKS API server to this machine: $address/32"
        $ranges = @($ranges | ForEach-Object { if ($_ -eq 'auto') { "$address/32" } else { $_ } } | Select-Object -Unique)
    }
    $rangesJson = if ($ranges.Count -eq 0) {
        '[]'
    }
    else {
        ConvertTo-Json -InputObject $ranges -Compress
    }
    $python = Get-PythonPath
    $validation = @'
import ipaddress
import json
import sys
for value in json.loads(sys.argv[1]):
    network = ipaddress.ip_network(value, strict=True)
    if network.version != 4 or network.prefixlen == 0:
        raise ValueError(value)
'@
    $null = & $python -c $validation $rangesJson 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw 'ApiServerAuthorizedIpRanges must contain IPv4 CIDR network addresses (for example, ["203.0.113.10/32"]); do not use 0.0.0.0/0.'
    }
    if ($rangesJson -eq '[]' -and -not $allowUnrestrictedApiServer) {
        throw 'Unrestricted AKS API access is disabled. Set ApiServerAuthorizedIpRanges, or explicitly set AllowUnrestrictedApiServer=true (or LAB_ALLOW_UNRESTRICTED_API_SERVER=1).'
    }
    if ($rangesJson -eq '[]') {
        Write-Warning 'Explicitly allowing a public, unrestricted AKS API endpoint for this disposable lab.'
    }
    return $rangesJson
}

function Invoke-Experiment {
    param([string] $Name, [string[]] $ExtraArguments = @(), [string] $Node = '')
    $python = Get-PythonPath
    $arguments = @('-B', (Join-Path $projectRoot 'demo\experiments.py'), $Name,
        '--kubeconfig', $kubeconfig, '--namespace', $namespace, '--results', $resultsDirectory,
        '--manifests', $manifestDirectory, '--pool', $config.KataPool, '--vm-size', $config.VmSize)
    if ($Node) { $arguments += @('--node', $Node) }
    if ($null -ne $script:state) {
        $arguments += @('--subscription', $script:state.Subscription, '--resource-group', $config.ResourceGroup,
            '--cluster', $config.ClusterName, '--location', $script:state.Location)
    }
    & $python @arguments @ExtraArguments | Write-Host
    if ($LASTEXITCODE -ne 0) { throw "Experiment $Name failed (exit $LASTEXITCODE)." }
}

function Invoke-SmokeStep {
    param([string] $Name, [hashtable] $Parameters, [string] $Directory)
    $Parameters.Yes = $true
    $lines = [System.Collections.Generic.List[string]]::new()
    $ok = $true
    try {
        & $PSCommandPath @Parameters *>&1 | ForEach-Object { $lines.Add("$_") }
    }
    catch {
        $ok = $false
        $lines.Add("$($_.Exception.Message)")
    }
    $text = $lines -join "`n"
    Set-Content -LiteralPath (Join-Path $Directory "$Name.log") -Value $text
    [pscustomobject]@{ Name = $Name; Ok = $ok; Text = $text; Lines = $lines.ToArray() }
}

if ($Action -eq 'Compare') { Write-Comparison; return }
if ($Action -eq 'Dashboard') {
    $python = Get-PythonPath
    New-Item -ItemType Directory -Path $resultsDirectory -Force | Out-Null
    $dashboardFile = Join-Path $resultsDirectory 'dashboard.html'
    & $python -B (Join-Path $projectRoot 'demo\dashboard.py') --root $projectRoot --output $dashboardFile
    if ($LASTEXITCODE -ne 0) { throw 'Dashboard generation failed.' }
    Write-Host "Dashboard written to $dashboardFile"
    return
}
if ($Action -eq 'Capacity') {
    if (-not (Get-Command az -ErrorAction SilentlyContinue)) { throw 'Install az before running this action.' }
    $capacityArguments = @()
    if ($Regions) { $capacityArguments += @('--regions', $Regions) }
    if (Test-Path -LiteralPath $stateFile) { Read-State }
    Invoke-Experiment 'capacity' $capacityArguments
    return
}
if ($Action -eq 'Subscriptions') {
    if (-not (Get-Command az -ErrorAction SilentlyContinue)) { throw 'Install az before running this action.' }
    $all = @((Invoke-Az @('account', 'list', '--query', "[?state=='Enabled'].{name:name,id:id}", '-o', 'json')) |
        ConvertFrom-Json)
    $matched = @($all | Where-Object { $_.name.IndexOf($Filter, [StringComparison]::OrdinalIgnoreCase) -ge 0 })
    if ($matched.Count -eq 0) { throw "No enabled subscription name contains '$Filter'." }
    if ($matched.Count -gt 20) {
        ($matched | Format-Table name, id -AutoSize | Out-String).TrimEnd() | Write-Host
        throw "$($matched.Count) subscriptions match. Narrow the list with -Filter <part of a name> so access can be checked."
    }
    $rows = foreach ($item in $matched) {
        [pscustomobject]@{ Name = $item.name; Id = $item.id; CanReadResourceGroups = (Test-SubscriptionReadable $item.id) }
    }
    ($rows | Format-Table -AutoSize | Out-String).TrimEnd() | Write-Host
    Write-Host 'Reading resource groups is necessary but not sufficient: you also need rights to create resources.'
    Write-Host 'Use one with: azd env set AZURE_SUBSCRIPTION_ID <id> --environment <azd environment>'
    return
}

if ($Action -ne 'Doctor') { Assert-Tools }
if ($Action -notin @('Preflight', 'Doctor', 'Deploy', 'Preview', 'PrepareProvision')) { Read-State }
if ($Action -in @('Verify', 'RunDemo', 'RunScenarios', 'Benchmark', 'Smoke', 'Security', 'IsolationBoundaries', 'Concurrency', 'Memory', 'AgentLoop')) {
    if (-not $PSCmdlet.ShouldProcess($namespace, 'Replace the disposable lab pods and run the selected exercise')) {
        return
    }
}

switch ($Action) {
    'Doctor' {
        Invoke-Doctor
        if ($script:doctorFailed) { throw 'Doctor found blocking problems. Fix the FAIL lines before deploying.' }
        Write-Host 'Doctor found no blocking problems. Warnings are advisory.'
    }
    'Preflight' {
        $null = Get-Preflight
        Invoke-Az @('feature', 'show', '--namespace', 'Microsoft.ContainerService',
            '--name', 'KataVMIsolationV2Preview', '--query', 'properties.state', '-o', 'tsv')
        Invoke-Az @('vm', 'list-usage', '--location', $config.Location, '-o', 'table')
    }
    'Deploy' {
        if ($PSCmdlet.ShouldProcess('azd environment', 'Run azd up to provision the billable AKS lab')) {
            Invoke-Azd @('up')
        }
    }
    'Preview' {
        if ($PSCmdlet.ShouldProcess('azd environment', 'Prepare the environment and preview the AKS deployment')) {
            Write-Host 'Preparing the azd environment first; this may register the Kata preview feature and update local state.'
            Invoke-Azd @('hooks', 'run', 'preprovision')
            Invoke-Azd @('provision', '--preview')
        }
    }
    'PrepareProvision' {
        # Manifests intentionally use stable names to keep the exercises inspectable.
        if ($config.KataPool -ne 'kata' -or $namespace -ne 'kata-lab') {
            throw 'Keep KataPool=kata and Namespace=kata-lab unless you also update the manifests.'
        }
        $authorizedIpRangesJson = Get-ApiServerAuthorizedIpRangesJson
        if (Test-Path -LiteralPath $stateFile) {
            Read-State
        }
        Initialize-AzdProvisionContext
        $config.Location = $env:AZURE_LOCATION
        if ($null -eq $script:state) {
            $script:state = [pscustomobject]@{
                Subscription = $env:AZURE_SUBSCRIPTION_ID
                ResourceGroup = $config.ResourceGroup
                ClusterName = $config.ClusterName
                Location = $config.Location
                KataPool = $config.KataPool
                Namespace = $namespace
                AzdEnvironment = $env:AZURE_ENV_NAME
                OwnershipToken = [guid]::NewGuid().ToString()
                TemplateRequested = $false
                CreatedUtc = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
            }
        }
        try {
            $exists = Invoke-Az @('group', 'exists', '-n', $config.ResourceGroup, '-o', 'tsv')
        }
        catch {
            throw ("Cannot read resource groups in subscription $($script:state.Subscription); access may be denied (Forbidden). " +
                'Choose a subscription where you can create resource groups: azd env set AZURE_SUBSCRIPTION_ID <id> --environment ' +
                "$($env:AZURE_ENV_NAME), then retry. Details: $($_.Exception.Message)")
        }
        if ("$exists".Trim() -eq 'true') { Assert-Ownership }
        $preflight = Get-Preflight
        if ($env:KATA_ENABLE_FOUNDRY -ieq 'true') {
            Invoke-Native -File python -Arguments @(
                '-B', (Join-Path $projectRoot 'demo/foundry_preflight.py'),
                '--subscription', $script:state.Subscription,
                '--location', $config.Location
            )
        }
        if (-not $PSCmdlet.ShouldProcess($config.ResourceGroup,
            'Register subscription preview/provider and prepare azd to provision a billable AKS lab')) {
            throw 'Provisioning preparation was not approved.'
        }
        New-Item -ItemType Directory -Path $stateDirectory -Force | Out-Null
        Save-State
        $parameters = @{
            KATA_RESOURCE_GROUP = $config.ResourceGroup
            KATA_CLUSTER_NAME = $config.ClusterName
            KATA_KUBERNETES_VERSION = $preflight.KubernetesVersion
            KATA_VM_SIZE = $config.VmSize
            KATA_SYSTEM_VM_SIZE = $config.SystemVmSize
            KATA_API_SERVER_AUTHORIZED_IP_RANGES = $authorizedIpRangesJson
            KATA_ALLOW_UNRESTRICTED_API_SERVER = $allowUnrestrictedApiServer.ToString().ToLowerInvariant()
            KATA_OWNERSHIP_TOKEN = $script:state.OwnershipToken
        }
        foreach ($key in $parameters.Keys) {
            Invoke-Azd @('env', 'set', $key, $parameters[$key], '--environment', $script:state.AzdEnvironment)
        }
        Invoke-Az @('feature', 'register', '--namespace', 'Microsoft.ContainerService',
            '--name', 'KataVMIsolationV2Preview', '-o', 'none')
        $deadline = (Get-Date).AddMinutes(30)
        do {
            $feature = Invoke-Az @('feature', 'show', '--namespace', 'Microsoft.ContainerService',
                '--name', 'KataVMIsolationV2Preview', '--query', 'properties.state', '-o', 'tsv')
            if ("$feature".Trim() -eq 'Registered') { break }
            if ((Get-Date) -ge $deadline) { throw 'Feature registration timed out. Check registration and retry with a fresh lab.' }
            Start-Sleep -Seconds 15
        } while ($true)
        Invoke-Az @('provider', 'register', '--namespace', 'Microsoft.ContainerService', '--wait')
    }
    'Configure' {
        Assert-AzdContext
        Assert-Ownership
        Invoke-Az @('aks', 'get-credentials', '-g', $config.ResourceGroup, '-n', $config.ClusterName,
            '--file', $kubeconfig, '--overwrite-existing', '-o', 'none')
        $deadline = (Get-Date).AddMinutes(5)
        do {
            $classes = (Invoke-Kube @('get', 'runtimeclasses', '-o', 'json')) | ConvertFrom-Json
            if (@($classes.items | Where-Object { $_.metadata.name -eq 'kata-vm-isolation-v2' }).Count -gt 0) { break }
            if ((Get-Date) -ge $deadline) { throw 'Kata v2 RuntimeClass did not reconcile. See README troubleshooting.' }
            Start-Sleep -Seconds 10
        } while ($true)
        $null = Assert-Runtime
        Apply-Manifest 'namespace.yaml'
        Apply-Manifest 'network-policy.yaml'
        Write-Host 'Lab deployed. Run Smoke for the full test (it never touches the host template unless -IncludeTemplate is given).'
    }
    'Verify' {
        $node = Assert-Runtime
        Remove-Sessions
        Apply-Manifest 'isolation.yaml'
        Invoke-Kube @('-n', $namespace, 'wait', '--for=condition=Ready', 'pod/normal', 'pod/guest-a', '--timeout=300s')
        New-Session -Name 'guest-b' -Node $node
        Invoke-Kube @('-n', $namespace, 'wait', '--for=condition=Ready', 'pod/guest-b', '--timeout=300s')
        $hostKernel = Invoke-Kube @('-n', $namespace, 'exec', 'normal', '--', 'uname', '-r')
        $guestKernel = Invoke-Kube @('-n', $namespace, 'exec', 'guest-a', '--', 'uname', '-r')
        Write-Host "Same node: $node; host kernel: $hostKernel; guest kernel: $guestKernel"
        if ("$hostKernel" -eq "$guestKernel") { throw 'Kernel versions match; inspect runtime and isolation manually.' }
        Invoke-Kube @('-n', $namespace, 'exec', 'guest-a', '--', 'sh', '-ec', 'echo session-a > /workspace/only-a')
        Invoke-Kube @('-n', $namespace, 'exec', 'guest-b', '--', 'sh', '-ec', 'test ! -e /workspace/only-a')
        Invoke-Kube @('-n', $namespace, 'get', 'pods', '-o', 'wide')
        Write-Host 'Kernel distinction and private workspace checks passed. These are demonstrations, not a penetration test.'
    }
    'RunDemo' {
        $node = Assert-Runtime
        Remove-Sessions
        New-Session -Name 'coding-task' -Node $node
        Invoke-Kube @('-n', $namespace, 'wait', '--for=condition=Ready', 'pod/coding-task', '--timeout=300s')
        $code = Get-Content -LiteralPath (Join-Path $projectRoot 'demo\coding-task.py') -Raw
        Invoke-Kube -Arguments @('-n', $namespace, 'exec', '-i', 'coding-task', '--', 'python', '-B', '-') -InputText $code | Write-Host
        New-Item -ItemType Directory -Path $resultsDirectory -Force | Out-Null
        $report = Invoke-Kube @('-n', $namespace, 'exec', 'coding-task', '--', 'cat', '/workspace/report.json')
        $report | Set-Content -LiteralPath (Join-Path $resultsDirectory 'coding-task.json')
        Write-Host 'The two initial failures are expected; both tests must pass after repair.'
        if ($Check -and -not (Test-Expected 'coding-task' (@($report) -join "`n"))) {
            throw 'The coding demo report differs from demo\expected.json.'
        }
    }
    'RunScenarios' {
        $node = Assert-Runtime
        $fixtures = Get-Content -LiteralPath (Join-Path $projectRoot 'demo\fixtures.json') -Raw |
            ConvertFrom-Json -AsHashtable
        $code = Get-Content -LiteralPath (Join-Path $projectRoot 'demo\scenarios.py') -Raw
        $names = if ($Scenario -eq 'all') { @($fixtures.Keys | Sort-Object) } else { @($Scenario) }
        $runDirectory = Join-Path $resultsDirectory ("scenarios-" + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
        New-Item -ItemType Directory -Path $runDirectory -Force | Out-Null
        Remove-Sessions
        $failedChecks = [System.Collections.Generic.List[string]]::new()
        foreach ($name in $names) {
            $podName = "scenario-$name"
            New-Session -Name $podName -Node $node
            Invoke-Kube @('-n', $namespace, 'wait', '--for=condition=Ready', "pod/$podName", '--timeout=300s') | Write-Host
            $upload = 'import pathlib,sys; pathlib.Path("/workspace/scenarios.py").write_text(sys.stdin.read(), encoding="utf-8")'
            Invoke-Kube -Arguments @('-n', $namespace, 'exec', '-i', $podName, '--', 'python', '-B', '-c', $upload) -InputText $code | Write-Host
            $inputJson = $fixtures[$name] | ConvertTo-Json -Depth 30
            Invoke-Kube -Arguments @('-n', $namespace, 'exec', '-i', $podName, '--', 'python', '-B',
                '/workspace/scenarios.py', '--scenario', $name, '--input', '-', '--workspace', '/workspace') -InputText $inputJson | Write-Host
            $reportJson = (Invoke-Kube @('-n', $namespace, 'exec', $podName, '--', 'cat', '/workspace/report.json')) -join "`n"
            $report = $reportJson | ConvertFrom-Json
            if ($report.scenario -ne $name -or $report.execution -ne 'deterministic-tool') {
                throw "Unexpected report for $name. Pod retained for inspection."
            }
            $reportJson | Set-Content -LiteralPath (Join-Path $runDirectory "$name.json")
            $inputJson | Set-Content -LiteralPath (Join-Path $runDirectory "$name-input.json")
            if ($Check -and -not (Test-Expected $name $reportJson)) { $failedChecks.Add($name) }
            Invoke-Kube @('-n', $namespace, 'delete', 'pod', $podName, '--wait=true', '--timeout=180s') | Write-Host
        }
        Write-Host "Scenario reports and inputs saved to $runDirectory"
        Write-Host 'Each scenario used a fresh Kata pod. No external records or cluster configurations were changed.'
        if ($failedChecks.Count -gt 0) {
            throw "Results differ from demo\expected.json for: $($failedChecks -join ', '). Expected values apply to the default fixtures."
        }
    }
    'InitializeTemplate' {
        $null = Assert-Runtime
        if (-not $PSCmdlet.ShouldProcess($config.KataPool,
            'Run a privileged hostPID DaemonSet as node root and initialize persistent per-node VM templates')) { break }
        # Set before applying: a partial rollout must never be measured as a cold baseline.
        $script:state.TemplateRequested = $true
        Save-State
        Apply-Manifest 'template-init.yaml'
        Invoke-Kube @('-n', 'kube-system', 'rollout', 'status', 'daemonset/kata-lab-template-init', '--timeout=600s')
        Write-Host 'Template initialized. Removing the DaemonSet does NOT remove the host template.'
    }
    'Benchmark' {
        $node = Assert-Runtime
        $daemonsets = (Invoke-Kube @('-n', 'kube-system', 'get', 'daemonsets', '-o', 'json')) | ConvertFrom-Json
        $initializer = @($daemonsets.items | Where-Object { $_.metadata.name -eq 'kata-lab-template-init' })
        $initialized = $script:state.TemplateRequested -or $initializer.Count -gt 0
        if ($Mode -eq 'auto') {
            $Mode = if ($initialized) { 'template' } else { 'cold' }
            Write-Host "Mode auto selected: $Mode."
        }
        if ($Mode -eq 'cold' -and $initialized) {
            throw ('Cold baseline is no longer valid. Recreate the lab/pool; deleting the initializer does not reset templates. ' +
                'To measure the initialized node use -Mode template (or the default -Mode auto).')
        }
        if ($Mode -eq 'template') {
            if (-not $script:state.TemplateRequested -or $initializer.Count -ne 1) {
                throw 'Run InitializeTemplate successfully before a template benchmark.'
            }
            $status = $initializer[0].status
            if ($status.desiredNumberScheduled -ne 1 -or $status.numberReady -ne 1) {
                throw 'The template initializer must be ready on the single Kata node.'
            }
        }
        Remove-Sessions
        $template = Get-PodTemplate
        $template.spec.nodeSelector['kubernetes.io/hostname'] = $node
        New-Item -ItemType Directory -Path $resultsDirectory -Force | Out-Null
        $run = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
        $rows = [System.Collections.Generic.List[object]]::new()
        try {
            # The first pod warms the image cache and is excluded in both modes.
            foreach ($iteration in 0..$Iterations) {
                $name = "bench-$Mode-$iteration"
                $template.metadata.name = $name
                $watch = [System.Diagnostics.Stopwatch]::StartNew()
                Invoke-Kube -Arguments @('create', '-f', '-') -InputText ($template | ConvertTo-Json -Depth 30) | Write-Host
                Invoke-Kube @('-n', $namespace, 'wait', '--for=condition=Ready', "pod/$name", '--timeout=300s') | Write-Host
                $watch.Stop()
                $pod = (Invoke-Kube @('-n', $namespace, 'get', 'pod', $name, '-o', 'json')) | ConvertFrom-Json
                $ready = @($pod.status.conditions | Where-Object { $_.type -eq 'Ready' -and $_.status -eq 'True' })
                $start = [DateTimeOffset]::Parse($pod.metadata.creationTimestamp)
                $end = [DateTimeOffset]::Parse($ready[0].lastTransitionTime)
                if ($iteration -gt 0) {
                    $rows.Add([pscustomobject]@{
                        Mode = $Mode; Iteration = $iteration; Node = $pod.spec.nodeName
                        CreatedUtc = $start.ToString('o')
                        ReadyUtc = $end.ToString('o')
                        Seconds = ($end - $start).TotalSeconds
                        ClientSeconds = [math]::Round($watch.Elapsed.TotalSeconds, 3)
                        NodeImage = (Invoke-Kube @('get', 'node', $node, '-o',
                            'jsonpath={.metadata.labels.kubernetes\.azure\.com/node-image-version}')) -join ''
                        ImageID = $pod.status.containerStatuses[0].imageID
                        Harness = 'powershell'
                    })
                }
                Invoke-Kube @('-n', $namespace, 'delete', 'pod', $name, '--wait=true', '--timeout=180s') | Write-Host
            }
        }
        finally {
            if ($rows.Count -gt 0) {
                $rows | Export-Csv -LiteralPath (Join-Path $resultsDirectory "$Mode-$run.csv") -NoTypeInformation
            }
        }
        $stats = Get-Stats @($rows | ForEach-Object { [double]$_.Seconds })
        $client = Get-Stats @($rows | ForEach-Object { [double]$_.ClientSeconds })
        [pscustomobject]@{
            Mode = $Mode; Samples = $stats.Samples
            MeanSeconds = [math]::Round($stats.Mean, 2); MedianSeconds = [math]::Round($stats.Median, 2)
            P95Seconds = [math]::Round($stats.P95, 2); MinSeconds = $stats.Min; MaxSeconds = $stats.Max
            ClientMedianSeconds = [math]::Round($client.Median, 2)
        } | Format-Table | Out-String | Write-Host
        Write-Host ("Benchmark result: mode=$Mode samples=$($stats.Samples) median={0:N2} p95={1:N2} client_median={2:N2}" -f
            $stats.Median, $stats.P95, $client.Median)
        Write-Host ('Seconds = API creation -> Pod Ready (timestamp precision ~1 s). ClientMedianSeconds = create -> ready as seen ' +
            'by this script, including kubectl overhead. Image-cache-warm, sequential, one node.')
    }
    'Security' {
        $node = Assert-Runtime
        Remove-Sessions
        Invoke-Experiment 'security' @() $node
    }
    'IsolationBoundaries' {
        $node = Assert-Runtime
        Remove-Sessions
        Invoke-Experiment 'isolation-boundaries' @() $node
    }
    'Concurrency' {
        $node = Assert-Runtime
        Remove-Sessions
        $extra = @(); if ($Parallel -gt 0) { $extra += @('--parallel', "$Parallel") }
        Invoke-Experiment 'concurrency' $extra $node
    }
    'Memory' {
        $node = Assert-Runtime
        Remove-Sessions
        $extra = @(); if ($Parallel -gt 0) { $extra += @('--parallel', "$Parallel") }
        Invoke-Experiment 'memory' $extra $node
    }
    'AgentLoop' {
        $node = Assert-Runtime
        Remove-Sessions
        Invoke-Experiment 'agent-loop' @('--provider', $Provider) $node
    }
    'BlastRadius' {
        $node = Assert-Runtime
        if (-not $PSCmdlet.ShouldProcess('namespace kata-lab-unsafe',
            'Run PRIVILEGED pods (normal and Kata) in a separate namespace and read the first 2 KiB of host disk partitions from the normal pod')) { break }
        Remove-Sessions
        Invoke-Experiment 'blast-radius' @() $node
    }
    'ColdRepeat' {
        $node = Assert-Runtime
        Assert-Ownership
        if (-not $PSCmdlet.ShouldProcess($config.ClusterName,
            "Add a temporary billable Kata node pool $Repeats time(s), measure cold starts on it, and delete it each time")) { break }
        Remove-Sessions
        Invoke-Experiment 'cold-repeat' @('--repeats', "$Repeats", '--iterations', "$Iterations") $node
    }
    'PairedBenchmark' {
        $node = Assert-Runtime
        Assert-Ownership
        if (-not $PSCmdlet.ShouldProcess($config.ClusterName,
            "Create $Repeats fresh billable pools, initialize a privileged template on each, measure both modes and delete each pool")) { break }
        Remove-Sessions
        $pairedArgs = @('--repeats', "$Repeats", '--iterations', "$Iterations")
        if ($ColdImage) { $pairedArgs += '--cold-image' }
        Invoke-Experiment 'paired-benchmark' $pairedArgs $node
    }
    'PerformanceStudy' {
        $node = Assert-Runtime
        Assert-Ownership
        Write-Host 'Cost scope: 8 fresh billable pools per image per repeat (2 cache arms x 2 probes x 2 guest modes), one at a time.'
        Write-Host 'Cold cache means image-reference eviction only, not layer purging; no shared-cache deletions.'
        if (-not $PSCmdlet.ShouldProcess($config.ClusterName,
            'Create and delete billable study pools and run privileged template/cache-inspection pods as node root')) { break }
        Remove-Sessions
        $studyParallel = if ($Parallel -eq 0) { 3 } else { $Parallel }
        $studyArgs = @('--iterations', "$Iterations", '--repeats', "$Repeats",
            '--parallel', "$studyParallel", '--seed', "$Seed")
        if ($Images) { $studyArgs += @('--images', $Images) }
        Invoke-Experiment 'performance-study' $studyArgs $node
    }
    'FailureRecovery' {
        $node = Assert-Runtime
        Assert-Ownership
        $description = if ($Recovery -eq 'node') { 'Create a billable temporary pool and replace its node by reimaging it' } else {
            'Run bounded timeout, memory-exhaustion and disposable-pod replacement checks'
        }
        if (-not $PSCmdlet.ShouldProcess($config.ClusterName, $description)) { break }
        Remove-Sessions
        Invoke-Experiment 'failure-recovery' @('--recovery', $Recovery) $node
    }
    'Stop' {
        Assert-Ownership
        if ($PSCmdlet.ShouldProcess($config.ClusterName, 'Stop the AKS cluster (compute billing stops; storage and the control plane tier keep their cost)')) {
            Invoke-Az @('aks', 'stop', '-g', $config.ResourceGroup, '-n', $config.ClusterName)
            Write-Host 'Cluster stopped. Run Start to resume it. Disks and public IP still bill.'
        }
    }
    'Start' {
        Assert-Ownership
        if ($PSCmdlet.ShouldProcess($config.ClusterName, 'Start the stopped AKS cluster (node compute billing resumes)')) {
            Invoke-Az @('aks', 'start', '-g', $config.ResourceGroup, '-n', $config.ClusterName)
            Invoke-Az @('aks', 'get-credentials', '-g', $config.ResourceGroup, '-n', $config.ClusterName,
                '--file', $kubeconfig, '--overwrite-existing', '-o', 'none')
            Write-Host 'Cluster started and kubeconfig refreshed. Run Status, then Smoke.'
        }
    }
    'Status' {
        Write-Host ("Lab {0} in {1} ({2}); subscription {3}; azd environment {4}." -f $script:state.ClusterName,
            $script:state.ResourceGroup, $script:state.Location, $script:state.Subscription, $script:state.AzdEnvironment)
        $exists = "$(Invoke-Az @('group', 'exists', '-n', $config.ResourceGroup, '-o', 'tsv'))".Trim()
        if ($exists -ne 'true') {
            Write-Host 'The resource group does not exist, so no lab resources are billing. Local state is retained for recovery.'
            break
        }
        $cluster = (Invoke-Az @('aks', 'show', '-g', $config.ResourceGroup, '-n', $config.ClusterName,
            '--query', '{state:provisioningState,version:kubernetesVersion,power:powerState.code}', '-o', 'json')) |
            ConvertFrom-Json
        Write-Host "Cluster: $($cluster.state); Kubernetes $($cluster.version); power state $($cluster.power)."
        $pools = @((Invoke-Az @('aks', 'nodepool', 'list', '-g', $config.ResourceGroup, '--cluster-name', $config.ClusterName,
            '--query', '[].{name:name,runtime:workloadRuntime,vm:vmSize,state:provisioningState}', '-o', 'json')) |
            ConvertFrom-Json)
        ($pools | Format-Table -AutoSize | Out-String).TrimEnd() | Write-Host
        if (Test-Path -LiteralPath $kubeconfig) {
            $daemonsets = (Invoke-Kube @('-n', 'kube-system', 'get', 'daemonsets', '-o', 'json')) | ConvertFrom-Json
            $initializer = @($daemonsets.items | Where-Object { $_.metadata.name -eq 'kata-lab-template-init' })
            $template = if ($script:state.TemplateRequested -or $initializer.Count -gt 0) { 'initialized (permanent on the node)' }
                else { 'not initialized (a cold baseline is still possible)' }
            Write-Host "VM template: $template."
            Invoke-Kube @('-n', $namespace, 'get', 'pods', '-o', 'wide') | Write-Host
        }
        else {
            Write-Host 'No local kubeconfig; run Configure to fetch it.'
        }
        $latest = foreach ($pattern in @('scenarios-*', 'smoke-*', 'cold-*.csv', 'template-*.csv', 'coding-task.json')) {
            if (Test-Path -LiteralPath $resultsDirectory) {
                Get-ChildItem -LiteralPath $resultsDirectory -Filter $pattern | Sort-Object Name | Select-Object -Last 1
            }
        }
        if ($latest) { Write-Host "Latest results: $((@($latest) | ForEach-Object Name) -join ', ')" }
        else { Write-Host 'No local results yet.' }
        Write-Host ("Billing: {0} nodes and networking accrue charges until 'azd down' completes (see README cleanup)." -f $config.VmSize)
        if ($cluster.power -eq 'Running' -and $script:state.PSObject.Properties['CreatedUtc']) {
            $maxHours = if ($env:LAB_MAX_HOURS) { [int]$env:LAB_MAX_HOURS } else { 8 }
            $ageHours = [math]::Floor(((Get-Date).ToUniversalTime() - ([datetime]$script:state.CreatedUtc).ToUniversalTime()).TotalHours)
            if ($ageHours -ge $maxHours) {
                Write-Host "WARNING: this lab was provisioned $ageHours hours ago and is still running. Run Stop to pause compute or azd down to delete it."
            }
        }
    }
    'Smoke' {
        $smokeDirectory = Join-Path $resultsDirectory ('smoke-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
        New-Item -ItemType Directory -Path $smokeDirectory -Force | Out-Null
        if ($IncludeTemplate -and -not $script:state.TemplateRequested -and -not $PSCmdlet.ShouldProcess($config.KataPool,
            'Run a privileged hostPID DaemonSet as node root and initialize persistent per-node VM templates as part of the smoke test')) {
            throw 'The privileged template step was not approved. Rerun without -IncludeTemplate.'
        }
        $results = [System.Collections.Generic.List[object]]::new()
        $addRow = { param($Step, $Result, $Detail) $results.Add([pscustomobject]@{ Step = $Step; Result = $Result; Detail = $Detail }) }
        $lastLine = { param($Run) @($Run.Lines | Where-Object { $_.Trim() })[-1] }

        $run = Invoke-SmokeStep -Name 'verify' -Parameters @{ Action = 'Verify' } -Directory $smokeDirectory
        $detail = @($run.Lines | Where-Object { $_ -like 'Same node:*' })
        & $addRow 'isolation' $(if ($run.Ok) { 'PASS' } else { 'FAIL' }) $(if ($run.Ok -and $detail) { $detail[0] } else { & $lastLine $run })

        $run = Invoke-SmokeStep -Name 'scenarios' -Parameters @{ Action = 'RunScenarios'; Check = $true } -Directory $smokeDirectory
        $verdicts = @($run.Lines | Where-Object { $_ -match '^(PASS|FAIL) \S+$' })
        foreach ($line in $verdicts) {
            $word, $name = $line -split ' '
            & $addRow "scenario: $name" $word 'matches demo\expected.json'
        }
        if (-not $run.Ok -and @($verdicts | Where-Object { $_ -like 'FAIL *' }).Count -eq 0) {
            & $addRow 'scenarios' 'FAIL' (& $lastLine $run)
        }

        $run = Invoke-SmokeStep -Name 'demo' -Parameters @{ Action = 'RunDemo'; Check = $true } -Directory $smokeDirectory
        & $addRow 'coding demo' $(if ($run.Ok) { 'PASS' } else { 'FAIL' }) $(if ($run.Ok) { 'two failures, then two passes' } else { & $lastLine $run })

        $run = Invoke-SmokeStep -Name 'security' -Parameters @{ Action = 'Security' } -Directory $smokeDirectory
        $policy = @($run.Lines | Where-Object { $_ -like 'Sandbox policy:*' })
        & $addRow 'sandbox policy' $(if ($run.Ok) { 'PASS' } else { 'FAIL' }) $(if ($policy) { $policy[0] -replace '^Sandbox policy: ', '' } else { & $lastLine $run })
        foreach ($line in @($run.Lines | Where-Object { $_ -match '^(FAIL|INFO) \S+:' })) {
            $word, $rest = $line -split ' ', 2
            $label, $detail = $rest -split ': ', 2
            & $addRow "security: $label" $word $detail
        }

        $benchmarks = [System.Collections.Generic.List[hashtable]]::new()
        $benchmarks.Add(@{ Name = 'benchmark'; Parameters = @{ Action = 'Benchmark'; Mode = 'auto'; Iterations = $Iterations } })
        if ($IncludeTemplate -and -not $script:state.TemplateRequested) {
            $init = Invoke-SmokeStep -Name 'template-init' -Parameters @{ Action = 'InitializeTemplate' } -Directory $smokeDirectory
            & $addRow 'template initialization' $(if ($init.Ok) { 'PASS' } else { 'FAIL' }) $(if ($init.Ok) { 'DaemonSet rolled out' } else { & $lastLine $init })
            if ($init.Ok) {
                $benchmarks.Add(@{ Name = 'benchmark-template'; Parameters = @{ Action = 'Benchmark'; Mode = 'template'; Iterations = $Iterations } })
            }
        }
        foreach ($item in $benchmarks) {
            $run = Invoke-SmokeStep -Name $item.Name -Parameters $item.Parameters -Directory $smokeDirectory
            $summary = @($run.Lines | Where-Object { $_ -like 'Benchmark result:*' })
            & $addRow $item.Name $(if ($run.Ok) { 'PASS' } else { 'FAIL' }) $(if ($run.Ok -and $summary) { $summary[0] -replace '^Benchmark result: ', '' } else { & $lastLine $run })
        }
        $compare = Invoke-SmokeStep -Name 'compare' -Parameters @{ Action = 'Compare' } -Directory $smokeDirectory

        ($results | Format-Table -AutoSize -Wrap | Out-String).TrimEnd() | Write-Host
        Write-Host ''
        Write-Host $compare.Text
        Write-Host ''
        Write-Host "Step logs: $smokeDirectory"
        $failed = @($results | Where-Object Result -eq 'FAIL')
        ($results | Format-Table -AutoSize -Wrap | Out-String) + "`n" + $compare.Text |
            Set-Content -LiteralPath (Join-Path $smokeDirectory 'summary.txt')
        [ordered]@{
            generated_utc = (Get-Date).ToUniversalTime().ToString('o')
            iterations = $Iterations
            include_template = [bool]$IncludeTemplate
            passed = ($failed.Count -eq 0)
            steps = @($results | ForEach-Object { [ordered]@{ step = $_.Step; result = $_.Result; detail = $_.Detail } })
            comparison = $compare.Text
        } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $smokeDirectory 'summary.json')
        if ($failed.Count -gt 0) { throw "SMOKE FAILED: $($failed.Count) check(s) failed. See $smokeDirectory." }
        Write-Host 'SMOKE PASSED. Remember: the lab still bills until azd down completes.'
    }
    'Cleanup' {
        if ($PSCmdlet.ShouldProcess($config.ResourceGroup, 'Run azd down to delete the dedicated lab resources')) {
            Invoke-Azd @('down', '--environment', $script:state.AzdEnvironment)
        }
    }
    'GuardDown' {
        Assert-AzdContext
        Assert-Ownership
        if (-not $PSCmdlet.ShouldProcess($config.ResourceGroup,
            'Allow azd down to delete the entire dedicated lab resource group')) {
            throw 'Lab deletion was not approved.'
        }
    }
    'FinalizeCleanup' {
        Assert-AzdContext
        $exists = Invoke-Az @('group', 'exists', '-n', $config.ResourceGroup, '-o', 'tsv')
        if ("$exists".Trim() -ne 'false') { throw 'Resource group absence was not confirmed. Keeping local state for recovery.' }
        foreach ($file in @($kubeconfig, $stateFile)) {
            if (Test-Path -LiteralPath $file) { Remove-Item -LiteralPath $file }
        }
        Write-Host 'Lab deleted. Local results retained; subscription-wide preview registration retained.'
    }
}
