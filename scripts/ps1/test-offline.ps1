#requires -Version 7.2
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$originalUnrestrictedApiOverride = $env:LAB_ALLOW_UNRESTRICTED_API_SERVER
$root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$entrypoint = Join-Path $root 'scripts\ps1\lab.ps1'
$infraParameters = Get-Content -LiteralPath (Join-Path $root 'infra\main.parameters.json') -Raw | ConvertFrom-Json
if ($infraParameters.parameters.allowUnrestrictedApiServer.value -ne '${KATA_ALLOW_UNRESTRICTED_API_SERVER}') {
    throw 'The explicit API access override must be passed to Bicep.'
}
if (Test-Path (Join-Path $root '.lab\state.json')) {
    # A live lab exists here: run from a clean copy so its state, kubeconfig, and results are never touched.
    $copy = Join-Path $root ".offline-ps-suite-$([guid]::NewGuid())"
    New-Item -ItemType Directory -Path $copy | Out-Null
    try {
        foreach ($item in @('scripts', 'demo', 'manifests', 'tests', 'infra', 'azure.yaml', 'lab.config.json')) {
            if (Test-Path (Join-Path $root $item)) { Copy-Item (Join-Path $root $item) -Destination $copy -Recurse }
        }
        & (Join-Path $copy 'scripts\ps1\test-offline.ps1')
    }
    finally {
        Remove-Item -LiteralPath $copy -Recurse -Force
    }
    return
}
$pythonCommand = foreach ($candidate in @(Get-Command python3, python -ErrorAction SilentlyContinue)) {
    # The Windows Store alias can exist without a working interpreter.
    & $candidate.Source -c 'pass' 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { $candidate; break }
}
if ($null -eq $pythonCommand) { throw 'Install Python to run the offline tests; the scenarios run for real.' }
$global:kataOffline = @{
    Python = $pythonCommand.Source
    DefaultSubscription = 'offline-subscription'
    ForbiddenSubscription = ''
    ManySubscriptions = $false
    DryRunStyle = 'documents'
    CliVersion = '2.80.0'
    KubernetesVersion = '1.35'
    FailCommand = ''
    Commands = [System.Collections.Generic.List[string]]::new()
    FeatureState = 'NotRegistered'
    FreeCores = 100
    GroupExists = $false
    ForeignOwner = $false
    HookRoot = ''
    NodeImage = 'AKSAzureLinux-V3gen2-202611.13.0'
    Scenario = ''
    FailScenario = ''
    CreatedPods = [System.Collections.Generic.List[object]]::new()
}

# All external calls are intercepted; unexpected commands fail closed.
function az {
    $command = $args -join ' '
    $global:kataOffline.Commands.Add($command)
    $global:LASTEXITCODE = 0
    if ($global:kataOffline.FailCommand -and $command.StartsWith($global:kataOffline.FailCommand)) {
        $global:LASTEXITCODE = 7
        return
    }
    $command = $command -replace ' --subscription offline-subscription', ''
    switch -Regex ($command) {
        '^version --only-show-errors$' {
            # Missing arguments must be caught rather than returning misleading mock output.
            throw 'Azure CLI output-format arguments were dropped.'
        }
        '^version -o json --only-show-errors$' {
            return '{"azure-cli":"' + $global:kataOffline.CliVersion + '"}'
        }
        '^account show -o json --only-show-errors$' {
            return '{"name":"offline-lab","id":"' + $global:kataOffline.DefaultSubscription + '"}'
        }
        '^account list --query .* -o json --only-show-errors$' {
            if ($global:kataOffline.ManySubscriptions) {
                return (1..25 | ForEach-Object { @{ name = "Bulk $_"; id = "bulk-$_" } } | ConvertTo-Json -AsArray)
            }
            return '[{"name":"Offline Lab","id":"offline-subscription"},{"name":"Other Offline","id":"other-subscription"},{"name":"Blocked Offline","id":"blocked-subscription"}]'
        }
        '^aks show .* --only-show-errors$' {
            return '{"state":"Succeeded","version":"1.35.0","power":"Running"}'
        }
        '^aks nodepool list .* --only-show-errors$' {
            return '[{"name":"system","runtime":null,"vm":"Standard_D4ads_v6","state":"Succeeded"},{"name":"kata","runtime":"KataVmIsolation","vm":"Standard_D4ads_v6","state":"Succeeded"}]'
        }
        '^aks get-versions --location \S+ -o json --only-show-errors$' {
            return '{"values":[{"version":"' + $global:kataOffline.KubernetesVersion + '"}]}'
        }
        '^vm list-skus --location \S+ --size \S+ --all -o json --only-show-errors$' {
            if ($command -match '--size Standard_D2ads_v6 ') {
                return '[{"name":"Standard_D2ads_v6","resourceType":"virtualMachines","family":"standardDADSv6Family","restrictions":[],"capabilities":[{"name":"HyperVGenerations","value":"V2"},{"name":"vCPUs","value":"2"}]}]'
            }
            return '[{"name":"Standard_D4ads_v6","resourceType":"virtualMachines","family":"standardDADSv6Family","restrictions":[],"capabilities":[{"name":"HyperVGenerations","value":"V1,V2"},{"name":"vCPUs","value":"4"}]}]'
        }
        '^feature show .* --only-show-errors$' { return $global:kataOffline.FeatureState }
        '^vm list-usage .* -o json --only-show-errors$' {
            $free = $global:kataOffline.FreeCores
            return (ConvertTo-Json -Compress -Depth 5 @(
                @{ name = @{ value = 'cores' }; currentValue = 0; limit = $free },
                @{ name = @{ value = 'standardDADSv6Family' }; currentValue = 0; limit = $free }))
        }
        '^vm list-usage .* --only-show-errors$' { return 'offline quota table' }
        '^group exists .* --only-show-errors$' {
            if ($command -match ' --subscription (\S+)' -and $Matches[1] -eq $global:kataOffline.ForbiddenSubscription) {
                $global:LASTEXITCODE = 1
                return
            }
            return "$($global:kataOffline.GroupExists)".ToLowerInvariant()
        }
        '^group show .* --only-show-errors$' {
            $state = Get-Content (Join-Path $global:kataOffline.HookRoot '.lab\state.json') -Raw | ConvertFrom-Json
            $owner = if ($global:kataOffline.ForeignOwner) { 'someone-else' } else { $state.OwnershipToken }
            return @{ tags = @{ kataLabOwner = $owner; 'azd-env-name' = $state.AzdEnvironment } } | ConvertTo-Json
        }
        '^(feature register|provider register) .* --only-show-errors$' { return }
        '^aks (stop|start) .* --only-show-errors$' { return }
        '^aks get-credentials .* --only-show-errors$' { return }
        '^aks nodepool show .* --only-show-errors$' {
            return @{
                osSku = 'AzureLinux'
                workloadRuntime = 'KataVmIsolation'
                orchestratorVersion = '1.35.0'
                nodeImageVersion = $global:kataOffline.NodeImage
            } | ConvertTo-Json
        }
        default { throw "Unexpected external command in offline test: az $command" }
    }
}

function kubectl {
    $command = $args -join ' '
    $payload = $input -join "`n"
    $global:kataOffline.Commands.Add("kubectl $command")
    $global:LASTEXITCODE = 0
    switch -Regex ($command) {
        ' get runtimeclasses -o json$' {
            return '{"items":[{"metadata":{"name":"kata-vm-isolation-v2"}}]}'
        }
        ' get runtimeclass kata-vm-isolation-v2 -o json$' {
            return '{"overhead":{"podFixed":{"memory":"32Mi"}}}'
        }
        ' get nodes -l kubernetes.azure.com/agentpool=kata -o json$' {
            return '{"items":[{"metadata":{"name":"offline-node","labels":{"kubernetes.azure.com/kata-vm-isolation-v2":"true"}},"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}'
        }
        ' apply -f .*(namespace|network-policy|isolation|template-init)\.yaml$' { return 'configured' }
        ' rollout status daemonset/kata-lab-template-init --timeout=600s$' { return 'rolled out' }
        ' create --dry-run=client --validate=false -f .*isolation\.yaml -o json$' {
            # Newer kubectl prints one object per manifest document; older versions print a List.
            if ($global:kataOffline.DryRunStyle -eq 'list') {
                return '{"items":[{"metadata":{"name":"normal"}},{"metadata":{"name":"guest-a"},"spec":{"runtimeClassName":"kata-vm-isolation-v2","nodeSelector":{"kubernetes.azure.com/agentpool":"kata"}}}]}'
            }
            return @('{', '  "metadata": {"name": "normal"}', '}',
                '{', '  "metadata": {"name": "guest-a"},',
                '  "spec": {"runtimeClassName": "kata-vm-isolation-v2", "nodeSelector": {"kubernetes.azure.com/agentpool": "kata"}}',
                '}')
        }
        ' create -f -$' {
            $created = $payload | ConvertFrom-Json
            $global:kataOffline.CreatedPods.Add($created)
            New-Item -ItemType Directory -Force -Path (Join-Path $global:kataOffline.HookRoot "pods\$($created.metadata.name)") | Out-Null
            return 'created'
        }
        ' wait --for=condition=Ready pod/\S+.* --timeout=300s$' { return 'ready' }
        ' exec -i scenario-\S+ -- python -B -c ' {
            if ($payload -notmatch 'def reconcile') { throw 'Scenario runner was not uploaded.' }
            return
        }
        ' exec -i scenario-(\S+) -- python -B /workspace/scenarios.py --scenario (\S+) --input - --workspace /workspace$' {
            if ($Matches[1] -ne $Matches[2]) { throw 'Scenario was executed in the wrong pod.' }
            $name = $Matches[2]
            if ($global:kataOffline.FailScenario -eq $name) {
                $global:LASTEXITCODE = 9
                return
            }
            $workspace = Join-Path $global:kataOffline.HookRoot "pods\scenario-$name"
            $output = $payload | & $global:kataOffline.Python -B (Join-Path $global:kataOffline.HookRoot 'demo\scenarios.py') `
                --scenario $name --input - --workspace $workspace
            if ($LASTEXITCODE -ne 0) { throw "The real scenario code failed for $name." }
            return $output
        }
        ' exec (scenario-\S+|coding-task) -- cat /workspace/report.json$' {
            return Get-Content -LiteralPath (Join-Path $global:kataOffline.HookRoot "pods\$($Matches[1])\report.json") -Raw
        }
        ' exec -i coding-task -- python -B -$' {
            $workspace = Join-Path $global:kataOffline.HookRoot 'pods\coding-task'
            return $payload | & $global:kataOffline.Python -B - $workspace
        }
        ' exec normal -- uname -r$' { return 'host-kernel' }
        ' exec guest-a -- uname -r$' { return 'guest-kernel' }
        ' exec guest-[ab] -- sh -ec ' { return }
        ' get pods -o wide$' { return 'NAME READY STATUS' }
        ' get node offline-node -o jsonpath=' { return 'AKSAzureLinux-V3gen2-202611.13.0' }
        ' get pod (bench-\S+) -o json$' {
            # Template starts are faster than cold starts so comparisons have a known answer.
            $ready = if ($Matches[1] -like 'bench-template-*') { '10:00:01' } else { '10:00:02' }
            return '{"metadata":{"creationTimestamp":"2026-12-04T10:00:00Z"},"spec":{"nodeName":"offline-node"},"status":{"conditions":[{"type":"Ready","status":"True","lastTransitionTime":"2026-12-04T' + $ready + 'Z"}],"containerStatuses":[{"imageID":"sha256:offline"}]}}'
        }
        ' get daemonsets -o json$' {
            $recorded = Get-Content (Join-Path $global:kataOffline.HookRoot '.lab\state.json') -Raw | ConvertFrom-Json
            if ($recorded.TemplateRequested) {
                return '{"items":[{"metadata":{"name":"kata-lab-template-init"},"status":{"desiredNumberScheduled":1,"numberReady":1}}]}'
            }
            return '{"items":[]}'
        }
        ' delete (pods -l app.kubernetes.io/part-of=kata-v2-lab|pod \S+) --wait=true --timeout=180s$' {
            return 'deleted'
        }
        default { throw "Unexpected Kubernetes call in offline test: $args" }
    }
}

function azd {
    $command = $args -join ' '
    $global:kataOffline.Commands.Add("azd $command")
    $global:LASTEXITCODE = 0
    if ($command -match ' env set (KATA_\S+|AZURE_SUBSCRIPTION_ID|AZURE_LOCATION) (\S+) --environment offline-env$') {
        return
    }
    if ($command -match ' (up|down --environment offline-env|hooks run preprovision|provision --preview)$') { return }
    throw "Unexpected azd command in offline test: $command"
}

function Expect-Failure {
    param([scriptblock] $Run, [string] $Message)
    try { & $Run; throw 'Expected an error, but the action succeeded.' }
    catch {
        if ($_.Exception.Message -notlike "*$Message*") { throw }
    }
}

& $entrypoint -Action Preflight | Out-Null
$global:kataOffline.Commands.Clear()
& $entrypoint -Action Preview -WhatIf
if ($global:kataOffline.Commands | Where-Object { $_ -like 'azd *' }) {
    throw 'Preview WhatIf must not run azd or hooks.'
}
& $entrypoint -Action Preview -Confirm:$false
$previewCommands = @($global:kataOffline.Commands | Where-Object { $_ -like 'azd *' })
if ($previewCommands.Count -ne 2 -or $previewCommands[0] -notlike '* hooks run preprovision' -or
    $previewCommands[1] -notlike '* provision --preview') {
    throw 'Preview must prepare the azd environment before invoking ARM preview.'
}
$global:kataOffline.Commands.Clear()
& $entrypoint -Action Deploy -WhatIf | Out-Null
if (Test-Path (Join-Path $root '.lab\state.json')) { throw 'WhatIf wrote deployment state.' }
if ($global:kataOffline.Commands | Where-Object { $_ -match 'register|create|delete' }) {
    throw 'WhatIf issued a mutating Azure command.'
}
$global:kataOffline.CliVersion = '2.79.0'
Expect-Failure { & $entrypoint -Action Preflight } '2.80.0 or later'
$global:kataOffline.CliVersion = '2.80.0'
$global:kataOffline.KubernetesVersion = '1.33'
Expect-Failure { & $entrypoint -Action Preflight } 'No stable Kubernetes version'
$global:kataOffline.KubernetesVersion = '1.35'
$global:kataOffline.FailCommand = 'account show'
Expect-Failure { & $entrypoint -Action Preflight } 'failed (exit 7)'
$global:kataOffline.FailCommand = ''

# Doctor is read-only: it reports PASS/WARN/FAIL and never registers, creates, or deletes anything.
$global:kataOffline.Commands.Clear()
$env:LAB_ALLOW_UNRESTRICTED_API_SERVER = $null
$doctorOutput = & $entrypoint -Action Doctor 6>&1 | Out-String
foreach ($pattern in @('PASS vCPU quota', 'WARN preview feature', 'WARN api server access.*explicit opt-in')) {
    if ($doctorOutput -notmatch $pattern) { throw "Doctor output is missing '$pattern'." }
}
if ($doctorOutput -notmatch '6 needed') { throw 'Doctor must count both system and Kata node vCPUs.' }
if ($global:kataOffline.Commands | Where-Object { $_ -match '^(feature|provider) register |^group create |^azd ' }) {
    throw 'Doctor changed something.'
}
$global:kataOffline.FreeCores = 6
& $entrypoint -Action Doctor 6>&1 | Out-Null
$global:kataOffline.FreeCores = 5
Expect-Failure { & $entrypoint -Action Doctor 6>&1 | Out-Null } 'Doctor found blocking problems'
$global:kataOffline.FreeCores = 100
$global:kataOffline.CliVersion = '2.79.0'
Expect-Failure { & $entrypoint -Action Doctor 6>&1 | Out-Null } 'Doctor found blocking problems'
$global:kataOffline.CliVersion = '2.80.0'
$env:LAB_ALLOW_UNRESTRICTED_API_SERVER = $null

$temporaryRoot = Join-Path $root ".offline-ps-test-$([guid]::NewGuid())"
$savedEnvironment = @{}
foreach ($key in @('AZURE_ENV_NAME', 'AZURE_SUBSCRIPTION_ID', 'AZURE_LOCATION', 'LAB_FAKE_TOOLS', 'LAB_FAKE_PRICES', 'LAB_FAKE_SECURITY_FAIL', 'LAB_ASSUME_YES', 'LAB_ALLOW_UNRESTRICTED_API_SERVER', 'KATA_RESOURCE_GROUP', 'KATA_CLUSTER_NAME')) {
    $savedEnvironment[$key] = [Environment]::GetEnvironmentVariable($key)
}
$savedEnvironment['LAB_ALLOW_UNRESTRICTED_API_SERVER'] = $originalUnrestrictedApiOverride
try {
    New-Item -ItemType Directory -Path $temporaryRoot | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $temporaryRoot 'scripts\ps1') -Force | Out-Null
    Copy-Item $entrypoint -Destination (Join-Path $temporaryRoot 'scripts\ps1\lab.ps1')
    Copy-Item (Join-Path $root 'lab.config.json') -Destination $temporaryRoot
    New-Item -ItemType Directory -Path (Join-Path $temporaryRoot 'demo') | Out-Null
    Copy-Item (Join-Path $root 'demo\*') -Destination (Join-Path $temporaryRoot 'demo') -Recurse
    $global:kataOffline.HookRoot = $temporaryRoot
    # The Python experiments run against a built-in fake kubectl/az (demo/fake_tools.py), never a real cluster.
    $env:LAB_FAKE_TOOLS = '1'
    $env:LAB_FAKE_PRICES = '1'
    $env:LAB_FAKE_SECURITY_FAIL = 'workspace-size-bounded'   # mirrors the real, informational Kata finding
    $env:AZURE_ENV_NAME = 'offline-env'
    $env:AZURE_SUBSCRIPTION_ID = 'offline-subscription'
    $env:AZURE_LOCATION = 'westus3'
    $global:kataOffline.FeatureState = 'Registered'
    $lab = Join-Path $temporaryRoot 'scripts\ps1\lab.ps1'
    $statePath = Join-Path $temporaryRoot '.lab\state.json'
    $configPath = Join-Path $temporaryRoot 'lab.config.json'
    $testConfig = Get-Content $configPath -Raw | ConvertFrom-Json -AsHashtable
    $testConfig.AllowUnrestrictedApiServer = $true
    $testConfig | ConvertTo-Json -Depth 20 | Set-Content $configPath
    $env:AZURE_SUBSCRIPTION_ID = $null
    $env:AZURE_LOCATION = $null
    $global:kataOffline.Commands.Clear()
    Expect-Failure { & $lab -Action PrepareProvision -WhatIf } 'initialization was not approved'
    if (Test-Path $statePath) { throw 'Declined environment initialization wrote lab state.' }
    if ($global:kataOffline.Commands | Where-Object { $_ -like 'azd *' -or $_ -match '^feature register ' }) {
        throw 'Declined initialization changed azd settings or registered the feature.'
    }
    $global:kataOffline.DefaultSubscription = 'blocked-subscription'
    $global:kataOffline.ForbiddenSubscription = 'blocked-subscription'
    $global:kataOffline.Commands.Clear()
    Expect-Failure { & $lab -Action PrepareProvision -Confirm:$false } 'denies reading resource groups'
    if (Test-Path $statePath) { throw 'Inaccessible default subscription wrote lab state.' }
    if ($global:kataOffline.Commands | Where-Object { $_ -like 'azd *' -or $_ -match '^feature register ' }) {
        throw 'Inaccessible default subscription was saved or registered.'
    }
    $global:kataOffline.DefaultSubscription = 'offline-subscription'
    $global:kataOffline.ForbiddenSubscription = 'blocked-subscription'
    $subscriptionList = & $lab -Action Subscriptions -Filter offline 6>&1 | Out-String
    $global:kataOffline.ForbiddenSubscription = ''
    if ($subscriptionList -notmatch 'Offline Lab\s+offline-subscription\s+True' -or
        $subscriptionList -notmatch 'Blocked Offline\s+blocked-subscription\s+False') {
        throw "Subscriptions did not report access per subscription: $subscriptionList"
    }
    Expect-Failure { & $lab -Action Subscriptions -Filter 'no such name' } 'No enabled subscription name contains'
    $global:kataOffline.ManySubscriptions = $true
    Expect-Failure { & $lab -Action Subscriptions } 'Narrow the list'
    $global:kataOffline.ManySubscriptions = $false
    $env:AZURE_SUBSCRIPTION_ID = 'offline-subscription'
    $env:AZURE_LOCATION = 'westus3'
    $global:kataOffline.FailCommand = 'group exists'
    Expect-Failure { & $lab -Action PrepareProvision -Confirm:$false } 'Cannot read resource groups'
    $global:kataOffline.FailCommand = ''
    if (Test-Path $statePath) { throw 'Inaccessible subscription wrote lab state.' }
    if ($global:kataOffline.Commands | Where-Object { $_ -match '^feature register ' }) {
        throw 'Inaccessible subscription registered the feature.'
    }
    $apiAccessContract = Get-Content (Join-Path $temporaryRoot 'demo\api-access-contract.json') -Raw | ConvertFrom-Json
    foreach ($case in $apiAccessContract.cases) {
        $testConfig.AllowUnrestrictedApiServer = [bool]$case.allow_unrestricted
        $testConfig.ApiServerAuthorizedIpRanges = @($case.ranges)
        $testConfig | ConvertTo-Json -Depth 20 | Set-Content $configPath
        $global:kataOffline.Commands.Clear()
        if ($case.valid) {
            $env:AZURE_SUBSCRIPTION_ID = $null
            $env:AZURE_LOCATION = $null
            & $lab -Action PrepareProvision -Confirm:$false
            $bootstrapped = Get-Content $statePath -Raw | ConvertFrom-Json
            if ($bootstrapped.Subscription -ne 'offline-subscription' -or $bootstrapped.Location -ne 'eastus2') {
                throw "API access contract case '$($case.name)' did not bootstrap the proposed context."
            }
            $rangesJson = ConvertTo-Json -InputObject @($case.ranges) -Compress
            $allowValue = "$($case.allow_unrestricted)".ToLowerInvariant()
            if (-not ($global:kataOffline.Commands | Where-Object {
                $_.Contains("env set KATA_API_SERVER_AUTHORIZED_IP_RANGES $rangesJson")
            })) {
                throw "API access contract case '$($case.name)' passed the wrong ranges to azd."
            }
            if (-not ($global:kataOffline.Commands | Where-Object {
                $_.Contains("env set KATA_ALLOW_UNRESTRICTED_API_SERVER $allowValue")
            })) {
                throw "API access contract case '$($case.name)' passed the wrong unrestricted flag to azd."
            }
            & $lab -Action FinalizeCleanup
        }
        else {
            Expect-Failure { & $lab -Action PrepareProvision -Confirm:$false } $case.expected_error
            if ($global:kataOffline.Commands.Count -ne 0 -or (Test-Path $statePath)) {
                throw "Invalid API access contract case '$($case.name)' changed provisioning state."
            }
        }
    }
    $testConfig.ApiServerAuthorizedIpRanges = @('auto')
    $testConfig | ConvertTo-Json -Depth 20 | Set-Content $configPath
    $env:AZURE_SUBSCRIPTION_ID = 'offline-subscription'
    $env:AZURE_LOCATION = 'eastus2'
    $global:kataOffline.Commands.Clear()
    function global:Invoke-RestMethod { '198.51.100.7' }
    & $lab -Action PrepareProvision -Confirm:$false 6>&1 | Out-Null
    if (-not ($global:kataOffline.Commands | Where-Object {
        $_ -like 'azd * env set KATA_API_SERVER_AUTHORIZED_IP_RANGES *' -and $_.Contains('["198.51.100.7/32"]')
    })) {
        throw 'The auto API server range was not resolved to this machine.'
    }
    if ((Get-Content $statePath -Raw | ConvertFrom-Json).PSObject.Properties.Name -notcontains 'CreatedUtc') {
        throw 'State must record when the lab was provisioned.'
    }
    function global:Invoke-RestMethod { 'not-an-ip' }
    Expect-Failure { & $lab -Action PrepareProvision -Confirm:$false } 'Could not detect'
    Remove-Item function:global:Invoke-RestMethod
    & $lab -Action FinalizeCleanup
    $testConfig.ApiServerAuthorizedIpRanges = @('203.0.113.10/32')
    $testConfig | ConvertTo-Json -Depth 20 | Set-Content $configPath
    $env:AZURE_SUBSCRIPTION_ID = $null
    $env:AZURE_LOCATION = 'westus3'
    $global:kataOffline.Commands.Clear()
    & $lab -Action PrepareProvision -Confirm:$false
    if (-not ($global:kataOffline.Commands | Where-Object {
        $_ -like 'azd * env set KATA_API_SERVER_AUTHORIZED_IP_RANGES *' -and
            $_.Contains('["203.0.113.10/32"]')
    })) {
        throw 'Configured API server IP ranges were not passed to azd.'
    }
    if ($env:AZURE_LOCATION -ne 'westus3' -or
        ($global:kataOffline.Commands | Where-Object { $_ -like 'azd * env set AZURE_LOCATION *' })) {
        throw 'Bootstrap overwrote the explicitly configured region.'
    }
    & $lab -Action FinalizeCleanup
    $global:kataOffline.Commands.Clear()
    & $lab -Action PrepareProvision -Confirm:$false
    $state = Get-Content $statePath -Raw | ConvertFrom-Json
    if ($state.Location -ne 'westus3' -or $state.AzdEnvironment -ne 'offline-env') {
        throw 'Preprovision did not use the selected azd context.'
    }
    $sets = @($global:kataOffline.Commands | Where-Object { $_ -like 'azd * env set *' })
    if ($sets.Count -ne 8) { throw 'Preprovision must populate all eight Bicep-specific environment parameters.' }
    if (-not ($sets | Where-Object { $_ -like '*env set KATA_SYSTEM_VM_SIZE Standard_D2ads_v6 *' })) {
        throw 'Preprovision did not set the system VM size.'
    }
    $registration = @($global:kataOffline.Commands | Where-Object { $_ -match '^feature register ' })
    if ($registration.Count -ne 1) { throw 'Preview registration was not requested.' }
    if ($global:kataOffline.Commands | Where-Object { $_ -match '^(aks create|aks nodepool add|group create)' }) {
        throw 'Azure CLI must not provision the azd infrastructure.'
    }
    $state.TemplateRequested = $true
    $state | ConvertTo-Json | Set-Content $statePath
    $global:kataOffline.GroupExists = $true
    $env:AZURE_SUBSCRIPTION_ID = $null
    $env:AZURE_LOCATION = $null
    & $lab -Action PrepareProvision -Confirm:$false
    $retried = Get-Content $statePath -Raw | ConvertFrom-Json
    if ($retried.OwnershipToken -ne $state.OwnershipToken -or -not $retried.TemplateRequested) {
        throw 'Reprovisioning lost ownership or the cold-baseline safeguard.'
    }
    if ($env:AZURE_SUBSCRIPTION_ID -ne 'offline-subscription' -or $env:AZURE_LOCATION -ne 'westus3') {
        throw 'Missing context was not recovered from recorded state.'
    }
    $global:kataOffline.ForeignOwner = $true
    Expect-Failure { & $lab -Action PrepareProvision -Confirm:$false } 'Ownership tags do not match'
    Expect-Failure { & $lab -Action GuardDown -Confirm:$false } 'Ownership tags do not match'
    $global:kataOffline.ForeignOwner = $false
    & $lab -Action Configure
    $global:kataOffline.NodeImage = 'AKSAzureLinux-V3gen2-202610.01.0'
    Expect-Failure { & $lab -Action Configure } 'too old'
    $global:kataOffline.NodeImage = 'AKSAzureLinux-V3gen2-202611.13.0'
    $global:kataOffline.Commands.Clear()
    & $lab -Action RunScenarios -WhatIf
    if ($global:kataOffline.Commands.Count -ne 0) { throw 'RunScenarios WhatIf issued an external command.' }
    & $lab -Action RunScenarios -Confirm:$false
    if ($global:kataOffline.CreatedPods.Count -ne 5) { throw 'Expected a separate pod for each of five scenarios.' }
    $names = @($global:kataOffline.CreatedPods.metadata.name | Sort-Object -Unique)
    if ($names.Count -ne 5) { throw 'Scenarios did not use unique pods.' }
    foreach ($pod in $global:kataOffline.CreatedPods) {
        if ($pod.spec.runtimeClassName -ne 'kata-vm-isolation-v2' -or
            $pod.spec.nodeSelector.'kubernetes.io/hostname' -ne 'offline-node') {
            throw 'Scenarios must use the verified Kata node and runtime.'
        }
    }
    $reports = @(Get-ChildItem (Join-Path $temporaryRoot 'results') -Recurse -Filter '*.json')
    if ($reports.Count -ne 10) { throw 'Expected five reports and five exported inputs.' }
    $global:kataOffline.CreatedPods.Clear()
    & $lab -Action RunScenarios -Scenario sales-analysis -Confirm:$false
    if ($global:kataOffline.CreatedPods.Count -ne 1) { throw 'Single-scenario selector ran other workloads.' }
    $global:kataOffline.FailScenario = 'invoice-reconciliation'
    $global:kataOffline.Commands.Clear()
    Expect-Failure { & $lab -Action RunScenarios -Scenario invoice-reconciliation -Confirm:$false } 'failed (exit 9)'
    if ($global:kataOffline.Commands | Where-Object { $_ -match ' delete pod scenario-invoice-reconciliation ' }) {
        throw 'Failed scenario pod must be retained for inspection.'
    }
    $global:kataOffline.FailScenario = ''

    # Isolation, demo, and golden-result checks use real Python workloads.
    $global:kataOffline.CreatedPods.Clear()
    $global:kataOffline.DryRunStyle = 'list'
    $global:kataOffline.CreatedPods.Clear()
    & $lab -Action Verify -Yes | Out-Null
    if (@($global:kataOffline.CreatedPods | Where-Object { $_.metadata.name -eq 'guest-b' }).Count -ne 1) {
        throw 'The older kubectl List output was not handled.'
    }
    $global:kataOffline.DryRunStyle = 'documents'
    $global:kataOffline.CreatedPods.Clear()
    & $lab -Action Verify -Yes | Out-Null
    if (@($global:kataOffline.CreatedPods | Where-Object { $_.metadata.name -eq 'guest-b' }).Count -ne 1) {
        throw 'The newer kubectl per-document output was not handled.'
    }
    $demoOutput = & $lab -Action RunDemo -Yes -Check 6>&1 | Out-String
    if ($demoOutput -notmatch 'PASS coding-task') { throw "Coding demo check did not pass: $demoOutput" }
    $scenarioOutput = & $lab -Action RunScenarios -Yes -Check 6>&1 | Out-String
    foreach ($name in @('invoice-reconciliation', 'incident-triage', 'sales-analysis', 'ticket-routing', 'change-validation')) {
        if ($scenarioOutput -notmatch "PASS $name") { throw "Missing golden-result pass for $name." }
    }
    $expectedPath = Join-Path $temporaryRoot 'demo\expected.json'
    $originalExpected = Get-Content -LiteralPath $expectedPath -Raw
    ($originalExpected -replace '"decision": "blocked"', '"decision": "approved"') | Set-Content -LiteralPath $expectedPath
    Expect-Failure { & $lab -Action RunScenarios -Scenario change-validation -Yes -Check } 'differ from demo'
    $originalExpected | Set-Content -LiteralPath $expectedPath

    # Benchmark mode selection, one-command smoke test, comparison, and status.
    $recorded = Get-Content $statePath -Raw | ConvertFrom-Json
    $recorded.TemplateRequested = $false
    $recorded | ConvertTo-Json | Set-Content $statePath
    $global:kataOffline.Commands.Clear()
    & $lab -Action InitializeTemplate -WhatIf
    if ($global:kataOffline.Commands | Where-Object { $_ -match ' apply -f .*template-init\.yaml$' }) {
        throw 'InitializeTemplate WhatIf applied the privileged DaemonSet.'
    }
    if ((Get-Content $statePath -Raw | ConvertFrom-Json).TemplateRequested) {
        throw 'InitializeTemplate WhatIf changed the cold-baseline state.'
    }
    $benchmarkOutput = & $lab -Action Benchmark -Iterations 3 -Yes 6>&1 | Out-String
    if ($benchmarkOutput -notmatch 'Mode auto selected: cold') { throw 'Auto mode must choose cold before the template exists.' }
    $smokeOutput = & $lab -Action Smoke -IncludeTemplate -Iterations 3 -Yes 6>&1 | Out-String
    foreach ($pattern in @('isolation\s+PASS', 'scenario: invoice-reconciliation\s+PASS', 'coding demo\s+PASS',
            'template initialization\s+PASS', 'benchmark-template\s+PASS', 'Median change cold -> template \(API timestamps\): -50%',
            'SMOKE PASSED')) {
        if ($smokeOutput -notmatch $pattern) { throw "Smoke output is missing '$pattern': $smokeOutput" }
    }
    if (-not (Get-ChildItem (Join-Path $temporaryRoot 'results') -Directory -Filter 'smoke-*' |
            Where-Object { Test-Path (Join-Path $_.FullName 'summary.txt') })) {
        throw 'Smoke did not save its logs and summary.'
    }
    Expect-Failure { & $lab -Action Benchmark -Mode cold -Iterations 3 -Yes } 'use -Mode template'
    $benchmarkOutput = & $lab -Action Benchmark -Iterations 3 -Yes 6>&1 | Out-String
    if ($benchmarkOutput -notmatch 'Mode auto selected: template') { throw 'Auto mode must choose template after initialization.' }
    $smokeOutput = & $lab -Action Smoke -Iterations 3 -Yes 6>&1 | Out-String
    if ($smokeOutput -notmatch 'SMOKE PASSED') { throw 'Smoke on an initialized node did not pass.' }
    $summaryFile = Get-ChildItem (Join-Path $temporaryRoot 'results') -Directory -Filter 'smoke-*' |
        Sort-Object Name | Select-Object -Last 1 | ForEach-Object { Join-Path $_.FullName 'summary.json' }
    $summary = Get-Content $summaryFile -Raw | ConvertFrom-Json
    if (-not $summary.passed -or @($summary.steps).Count -lt 8 -or $summary.steps[0].step -ne 'isolation') {
        throw 'Smoke did not write a machine-readable summary.json.'
    }
    $dashboardOutput = & $lab -Action Dashboard 6>&1 | Out-String
    $dashboardFile = Join-Path $temporaryRoot 'results\dashboard.html'
    if ($dashboardOutput -notmatch 'Dashboard written to' -or -not (Test-Path $dashboardFile)) {
        throw 'Dashboard action did not write the HTML file.'
    }
    $dashboardHtml = Get-Content $dashboardFile -Raw
    foreach ($pattern in @('PASSED', 'Invoice reconciliation', 'guest ≠ host')) {
        if ($dashboardHtml -notmatch [regex]::Escape($pattern)) { throw "Dashboard is missing '$pattern'." }
    }
    if ($dashboardHtml -match [regex]::Escape($recorded.OwnershipToken)) { throw 'Dashboard leaked the ownership token.' }
    foreach ($pattern in @('sandbox policy\s+PASS', 'security: workspace-size-bounded\s+INFO')) {
        if ($smokeOutput -notmatch $pattern) { throw "Smoke output is missing '$pattern'." }
    }

    # Live-experiment actions (run through the shared Python module and its fake tools).
    $out = & $lab -Action Security -Yes 6>&1 | Out-String
    if ($out -notmatch 'Sandbox policy: 9 of 9 enforced checks passed') { throw "Security did not pass: $out" }
    $env:LAB_ASSUME_YES = '1'
    $out = & $lab -Action Security 6>&1 | Out-String
    $env:LAB_ASSUME_YES = $null
    if ($out -notmatch 'enforced checks passed') { throw 'LAB_ASSUME_YES did not approve the prompt.' }
    $out = & $lab -Action IsolationBoundaries -WhatIf 6>&1 | Out-String
    if ($out -match 'PASS workspace|PASS process|PASS network') { throw 'IsolationBoundaries ran without approval.' }
    $out = & $lab -Action IsolationBoundaries -Yes 6>&1 | Out-String
    if ([regex]::Matches($out, '(?m)^PASS (workspace|process|network|kernel):').Count -ne 7) {
        throw "IsolationBoundaries output: $out"
    }
    $out = & $lab -Action BlastRadius -WhatIf 6>&1 | Out-String
    if ($out -match 'DEMONSTRATED') { throw 'BlastRadius ran without approval.' }
    $out = & $lab -Action BlastRadius -Yes 6>&1 | Out-String
    if ($out -notmatch 'DEMONSTRATED') { throw "BlastRadius output: $out" }
    $out = & $lab -Action Concurrency -Parallel 6 -Yes 6>&1 | Out-String
    if ($out -notmatch 'Requested 6 concurrent Kata v2 pods: 3 Ready, 3 not Ready') { throw "Concurrency output: $out" }
    $out = & $lab -Action Memory -Parallel 2 -Yes 6>&1 | Out-String
    if ($out -notmatch 'kata-v1\s+RuntimeClass overhead 600 MiB; 350 MiB per idle pod') { throw "Memory output: $out" }
    $out = & $lab -Action AgentLoop -Yes 6>&1 | Out-String
    if ($out -notmatch 'PASS injected-ticket' -or $out -notmatch 'not an LLM') { throw "AgentLoop output: $out" }
    $out = & $lab -Action AgentLoop -Provider foundry -WhatIf 6>&1 | Out-String
    if ($out -match 'PASS injected-ticket') { throw 'Foundry AgentLoop ran without approval.' }
    $before = @(Get-ChildItem (Join-Path $temporaryRoot 'results') -Filter 'cold-*-00.csv').Count
    $out = & $lab -Action ColdRepeat -Iterations 3 -Yes 6>&1 | Out-String
    $after = @(Get-ChildItem (Join-Path $temporaryRoot 'results') -Filter 'cold-*-00.csv').Count
    if ($out -notmatch 'Fresh pool 1/1' -or $after -ne $before + 1) { throw "ColdRepeat output: $out" }
    $out = & $lab -Action ColdRepeat -WhatIf 6>&1 | Out-String
    if ($out -match 'Fresh pool') { throw 'ColdRepeat added a pool without approval.' }
    $out = & $lab -Action PairedBenchmark -Iterations 3 -Repeats 3 -Yes 6>&1 | Out-String
    if ($out -notmatch 'Completed 3 same-node cold/template pairs') { throw "PairedBenchmark output: $out" }
    $global:kataOffline.Commands.Clear()
    Expect-Failure { & $lab -Action PerformanceStudy -Parallel 4 -Yes } 'Parallel must be 0..3'
    foreach ($invalidSeed in @('-1', '2147483648', 'invalid')) {
        Expect-Failure { & $lab -Action PerformanceStudy -Seed $invalidSeed -Yes } 'Seed'
    }
    if ($global:kataOffline.Commands.Count -ne 0) { throw 'Invalid study options issued external commands.' }
    $out = & $lab -Action PerformanceStudy -WhatIf 6>&1 | Out-String
    if ($out -notmatch '8 fresh billable pools per image per repeat' -or
        $out -notmatch 'image-reference eviction only, not layer purging; no shared-cache deletions') {
        throw "PerformanceStudy omitted scope warnings: $out"
    }
    if ($global:kataOffline.Commands | Where-Object { $_ -match '^kubectl .* delete ' }) {
        throw 'PerformanceStudy deleted sessions without approval.'
    }
    $global:kataOffline.ForeignOwner = $true
    Expect-Failure { & $lab -Action PerformanceStudy -Yes } 'Ownership tags do not match'
    $global:kataOffline.ForeignOwner = $false
    $out = & $lab -Action PerformanceStudy -Iterations 3 -Yes 6>&1 | Out-String
    if ($out -notmatch '8 fresh billable pools per image per repeat') { throw "PerformanceStudy output: $out" }
    $study = Get-ChildItem (Join-Path $temporaryRoot 'results') -Filter 'performance-study-*.json' |
        Sort-Object LastWriteTime | Select-Object -Last 1 | Get-Content -Raw | ConvertFrom-Json
    if ($study.seed -ne 0 -or $study.planned_pools -ne 8 -or
        @($study.summary | Where-Object { $_.parallel -eq 3 }).Count -eq 0) {
        throw 'PerformanceStudy did not forward default seed/repeats or map Parallel=0 to 3.'
    }
    $studyImages = 'python:3.12-slim@sha256:' + ('a' * 64) + ',python:3.13-slim@sha256:' + ('b' * 64)
    & $lab -Action PerformanceStudy -Iterations 3 -Repeats 2 -Parallel 1 -Seed 2147483647 -Images $studyImages -Yes | Out-Null
    $study = Get-ChildItem (Join-Path $temporaryRoot 'results') -Filter 'performance-study-*.json' |
        Sort-Object LastWriteTime | Select-Object -Last 1 | Get-Content -Raw | ConvertFrom-Json
    if ($study.seed -ne 2147483647 -or $study.planned_pools -ne 32 -or
        @($study.trials.image | Select-Object -Unique).Count -ne 2 -or
        @($study.summary | Where-Object { $_.parallel -ne 1 }).Count -ne 0) {
        throw 'PerformanceStudy did not forward explicit images/repeats/parallel/seed.'
    }
    $out = & $lab -Action FailureRecovery -Recovery safe -Yes 6>&1 | Out-String
    if ($out -notmatch 'PASS memory-exhaustion' -or $out -notmatch 'PASS pod-replacement') { throw "FailureRecovery output: $out" }
    $out = & $lab -Action FailureRecovery -Recovery node -Yes 6>&1 | Out-String
    if ($out -notmatch 'PASS node-replacement') { throw "Node recovery output: $out" }
    foreach ($action in @('PairedBenchmark', 'FailureRecovery')) {
        $out = & $lab -Action $action -WhatIf 6>&1 | Out-String
        if ($out -match 'Completed .* pairs|PASS node-replacement|PASS memory-exhaustion') { throw "$action ran without approval." }
    }
    $out = & $lab -Action Capacity -Regions 'eastus2,nowhere' 6>&1 | Out-String
    if ($out -notmatch 'eastus2\s+yes' -or $out -notmatch 'VM size not offered') { throw "Capacity output: $out" }
    $global:kataOffline.Commands.Clear()
    & $lab -Action Stop -Yes
    & $lab -Action Start -Yes
    foreach ($verb in @('stop', 'start')) {
        if (-not ($global:kataOffline.Commands | Where-Object { $_ -match "^aks $verb " })) { throw "Missing aks $verb." }
    }
    $global:kataOffline.Commands.Clear()
    & $lab -Action Stop -WhatIf
    if ($global:kataOffline.Commands | Where-Object { $_ -match '^aks stop ' }) { throw 'Stop ran without approval.' }
    $global:kataOffline.FailScenario = 'invoice-reconciliation'
    Expect-Failure { & $lab -Action Smoke -Iterations 3 -Yes } 'SMOKE FAILED'
    $global:kataOffline.FailScenario = ''
    $global:kataOffline.Commands.Clear()
    & $lab -Action Smoke -WhatIf | Out-Null
    if ($global:kataOffline.Commands.Count -ne 0) { throw 'Smoke WhatIf issued an external command.' }
    $comparison = & $lab -Action Compare 6>&1 | Out-String
    if ($comparison -notmatch 'Client-observed medians not compared') { throw 'Compare must refuse to compare client timings from different scripts.' }
    if ($comparison -notmatch 'fewer than 20 samples') { throw 'Compare must warn about small samples.' }
    $statusOutput = & $lab -Action Status 6>&1 | Out-String
    if ($statusOutput -notmatch 'No local kubeconfig') { throw 'Status must explain a missing kubeconfig.' }
    Set-Content -LiteralPath (Join-Path $temporaryRoot '.lab\kubeconfig') -Value 'offline'
    $statusOutput = & $lab -Action Status 6>&1 | Out-String
    foreach ($pattern in @('Cluster: Succeeded', 'VM template: initialized', 'Billing:', 'Latest results:')) {
        if ($statusOutput -notmatch $pattern) { throw "Status output is missing '$pattern': $statusOutput" }
    }
    if ($statusOutput -match 'still running') { throw 'Status warned about a fresh lab.' }
    $env:LAB_MAX_HOURS = '0'
    $oldOutput = & $lab -Action Status 6>&1 | Out-String
    $env:LAB_MAX_HOURS = $null
    if ($oldOutput -notmatch 'still running') { throw 'Status must warn about an old running lab.' }
    $global:kataOffline.GroupExists = $false
    $statusOutput = & $lab -Action Status 6>&1 | Out-String
    if ($statusOutput -notmatch 'no lab resources are billing') { throw 'Status must explain when nothing is billing.' }
    $global:kataOffline.GroupExists = $true
    $recorded.TemplateRequested = $true
    $recorded | ConvertTo-Json | Set-Content $statePath
    $env:AZURE_ENV_NAME = 'wrong-env'
    Expect-Failure { & $lab -Action GuardDown -Confirm:$false } 'environment does not match'
    $env:AZURE_ENV_NAME = 'offline-env'
    & $lab -Action GuardDown -Confirm:$false
    Expect-Failure { & $lab -Action FinalizeCleanup } 'absence was not confirmed'
    if (-not (Test-Path $statePath)) { throw 'Failed deletion lost recovery state.' }
    & $lab -Action Deploy -Confirm:$false
    & $lab -Action Cleanup -Confirm:$false
    $global:kataOffline.GroupExists = $false
    & $lab -Action FinalizeCleanup
    if (Test-Path $statePath) { throw 'Successful cleanup did not remove local state.' }
    $env:KATA_RESOURCE_GROUP = 'rg-offline-unique-run'
    $env:KATA_CLUSTER_NAME = 'aks-offline-unique-run'
    & $lab -Action PrepareProvision -Yes
    $unique = Get-Content $statePath -Raw | ConvertFrom-Json
    if ($unique.ResourceGroup -ne $env:KATA_RESOURCE_GROUP -or $unique.ClusterName -ne $env:KATA_CLUSTER_NAME) {
        throw 'Explicit per-run names did not reach recorded state.'
    }
    $env:KATA_RESOURCE_GROUP = 'rg-another-run'
    Expect-Failure { & $lab -Action GuardDown -Yes } 'differs from the recorded deployment'
    $env:KATA_RESOURCE_GROUP = 'rg-offline-unique-run'
    & $lab -Action FinalizeCleanup
}
finally {
    foreach ($key in $savedEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($key, $savedEnvironment[$key])
    }
    Remove-Item -LiteralPath $temporaryRoot -Recurse -Force
}
Remove-Variable kataOffline -Scope Global
Write-Output 'Offline azd lifecycle and five-scenario orchestration checks passed, including selection, WhatIf, isolated pods, exports, and failure retention.'
