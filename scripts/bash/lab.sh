#!/usr/bin/env bash
set -Eeuo pipefail
trap 'printf "Failed at line %s (exit %s).\n" "$LINENO" "$?" >&2' ERR

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
state_file="$root/.lab/state.json"
kubeconfig="$root/.lab/kubeconfig"
action="${1:-help}"
[[ $# -eq 0 ]] || shift
mode=auto
iterations=30
scenario=all
filter=''
yes=false
dry_run=false
check=false
include_template=false
parallel=0
regions=''
repeats=1
images=''
seed=0
cold_image=false
provider=stub
recovery=safe
# LAB_ASSUME_YES=1 approves every prompt for unattended CI; never set it on a machine you use for anything else.
[[ "${LAB_ASSUME_YES:-}" != 1 ]] || yes=true

die() { printf '%s\n' "$*" >&2; exit 1; }
usage() {
    cat <<'HELP'
Usage: bash scripts/bash/lab.sh ACTION [OPTIONS]
Actions: preflight, doctor, deploy, preview, configure, verify, run-demo, run-scenarios,
         benchmark, compare, status, subscriptions, smoke, dashboard,
         security, isolation-boundaries, blast-radius, concurrency, memory, cold-repeat, capacity, agent-loop,
         paired-benchmark, performance-study, failure-recovery, stop, start, initialize-template, cleanup
azd hooks: prepare-provision, guard-down, finalize-cleanup
Options: --scenario all|invoice-reconciliation|incident-triage|sales-analysis|
                    ticket-routing|change-validation
         --mode auto|cold|template  --iterations 3..100 (default 30)
         --parallel N (concurrency, memory) --repeats 1..5 (cold-repeat)
         --parallel 0..3 (performance-study: 0 selects 3)
         --repeats 1..5 (performance-study: default 1; recommend 3)
         --images REF,REF (performance-study: digest-pinned Python-compatible images)
         --seed 0..2147483647 (performance-study: default 0)
         --regions a,b,c (capacity) --provider stub|openai|foundry (agent-loop)
         --cold-image (paired-benchmark: evict the workload image from the node before every sample)
         --recovery safe|node (failure-recovery; node creates and reimages a temporary pool)
         --check (run-scenarios/run-demo: compare results with demo/expected.json)
         --include-template (smoke: also run the privileged template step)
         --filter TEXT (subscriptions: part of a subscription name)
         --yes (approve this script's prompts; azd may still prompt)
         --dry-run (print the action without external calls or changes)
HELP
}
while [[ $# -gt 0 ]]; do
    case "$1" in
        --mode|--iterations|--scenario|--filter|--parallel|--regions|--repeats|--images|--seed|--provider|--recovery)
            [[ $# -ge 2 ]] || die "Missing value for $1"
            case "$1" in
                --mode) mode="$2" ;;
                --iterations) iterations="$2" ;;
                --scenario) scenario="$2" ;;
                --filter) filter="$2" ;;
                --parallel) parallel="$2" ;;
                --regions) regions="$2" ;;
                --repeats) repeats="$2" ;;
                --images) images="$2" ;;
                --seed) seed="$2" ;;
                --provider) provider="$2" ;;
                --recovery) recovery="$2" ;;
            esac
            shift 2 ;;
        --cold-image) cold_image=true; shift ;;
        --yes) yes=true; shift ;;
        --dry-run) dry_run=true; shift ;;
        --check) check=true; shift ;;
        --include-template) include_template=true; shift ;;
        *) die "Unknown option: $1" ;;
    esac
done
case "$action" in
    help|--help|-h) usage; exit 0 ;;
    preflight|doctor|deploy|preview|prepare-provision|configure|verify|run-demo|run-scenarios|benchmark|compare|status|subscriptions|smoke|dashboard|security|isolation-boundaries|blast-radius|concurrency|memory|cold-repeat|paired-benchmark|performance-study|failure-recovery|capacity|agent-loop|stop|start|initialize-template|cleanup|guard-down|finalize-cleanup) ;;
    *) die "Unknown action: $action" ;;
esac
[[ "$provider" == stub || "$provider" == openai || "$provider" == foundry ]] || die 'Provider must be stub, openai or foundry.'
[[ "$recovery" == safe || "$recovery" == node ]] || die 'Recovery must be safe or node.'
[[ "$repeats" =~ ^[1-5]$ ]] || die 'Repeats must be 1..5.'
[[ "$parallel" =~ ^([0-9]|[1-4][0-9]|50)$ ]] || die 'Parallel must be 0..50.'
[[ "$seed" =~ ^(0|[1-9][0-9]{0,9})$ ]] && (( seed <= 2147483647 )) ||
    die 'Seed must be 0..2147483647.'
if [[ "$action" == performance-study ]] && (( parallel > 3 )); then
    die 'Performance-study parallel must be 0..3 (0 selects 3).'
fi
[[ "$mode" == auto || "$mode" == cold || "$mode" == template ]] || die 'Mode must be auto, cold, or template.'
[[ "$iterations" =~ ^([3-9]|[1-9][0-9]|100)$ ]] || die 'Iterations must be 3..100.'
case "$scenario" in
    all|invoice-reconciliation|incident-triage|sales-analysis|ticket-routing|change-validation) ;;
    *) die "Unknown scenario: $scenario" ;;
esac
if $dry_run; then
    # Hook previews must fail closed instead of allowing the parent azd operation.
    case "$action" in
        prepare-provision|guard-down) die 'Hook dry-run refused; parent azd operation must not continue.' ;;
    esac
    printf 'Would run %s (scenario=%s mode=%s iterations=%s); no commands executed.\n' "$action" "$scenario" "$mode" "$iterations"
    exit 0
fi

required_tools=(az azd kubectl jq python3)
case "$action" in
    compare|dashboard) required_tools=(jq python3) ;;
    subscriptions|doctor) required_tools=(az jq) ;;
    capacity) required_tools=(az jq python3) ;;
esac
for tool in "${required_tools[@]}"; do
    command -v "$tool" >/dev/null || die "Install $tool before running this action."
done
config="$(cat "$root/lab.config.json")"
unrestricted_api_override="${LAB_ALLOW_UNRESTRICTED_API_SERVER:-}"
[[ -z "$unrestricted_api_override" || "$unrestricted_api_override" == 1 ]] ||
    die 'LAB_ALLOW_UNRESTRICTED_API_SERVER accepts only 1 when explicitly allowing unrestricted API access.'
allow_unrestricted_api_server="$(jq -er '
    if has("AllowUnrestrictedApiServer") then
        .AllowUnrestrictedApiServer | if type == "boolean" then tostring else error("must be a boolean") end
    else "false" end
' <<< "$config")" || die 'AllowUnrestrictedApiServer must be a boolean.'
[[ "$unrestricted_api_override" != 1 ]] || allow_unrestricted_api_server=true
resource_group="$(jq -er .ResourceGroup <<< "$config")"
cluster="$(jq -er .ClusterName <<< "$config")"
resource_group="${KATA_RESOURCE_GROUP:-$resource_group}"
cluster="${KATA_CLUSTER_NAME:-$cluster}"
[[ "$resource_group" =~ ^[a-zA-Z0-9][a-zA-Z0-9-]{0,62}$ && "$cluster" =~ ^[a-zA-Z0-9][a-zA-Z0-9-]{0,62}$ ]] ||
    die 'Invalid KATA_RESOURCE_GROUP or KATA_CLUSTER_NAME.'
config="$(jq --arg group "$resource_group" --arg cluster "$cluster" \
    '.ResourceGroup=$group | .ClusterName=$cluster' <<< "$config")"
location="$(jq -er .Location <<< "$config")"
pool="$(jq -er .KataPool <<< "$config")"
namespace="$(jq -er .Namespace <<< "$config")"
vm_size="$(jq -er .VmSize <<< "$config")"
system_vm_size="$(jq -er .SystemVmSize <<< "$config")"
version="$(jq -r .KubernetesVersion <<< "$config")"
authorized_ip_ranges_json='[]'
subscription=''
environment=''
state=''
az_cli() {
    if [[ -n "$subscription" ]]; then
        az "$@" --subscription "$subscription" --only-show-errors
    else
        az "$@" --only-show-errors
    fi
}
azd_cli() { azd --cwd "$root" "$@"; }
kube() { kubectl --kubeconfig "$kubeconfig" "$@"; }
approve() {
    $yes && return 0
    local answer
    printf '%s [y/N]: ' "$*" >&2
    if ! read -r answer; then die 'Approval unavailable; refusing the operation.'; fi
    [[ "$answer" == y || "$answer" == Y ]] || die 'Operation not approved.'
}
version_ge() {
    local a b c x y z
    IFS=. read -r a b c <<< "$1"
    IFS=. read -r x y z <<< "$2"
    [[ "$a" =~ ^[0-9]+$ && "${b:-0}" =~ ^[0-9]+$ && "${c:-0}" =~ ^[0-9]+$ ]] ||
        die "Unrecognized version: $1"
    (( 10#$a > 10#$x ||
       (10#$a == 10#$x && 10#${b:-0} > 10#${y:-0}) ||
       (10#$a == 10#$x && 10#${b:-0} == 10#${y:-0} && 10#${c:-0} >= 10#${z:-0}) ))
}
save_state() {
    mkdir -p "$root/.lab"
    printf '%s\n' "$state" > "$state_file.tmp"
    mv -- "$state_file.tmp" "$state_file"
}
read_state() {
    [[ -f "$state_file" ]] || die 'No lab state found. Run azd up first.'
    state="$(cat "$state_file")"
    for key in ResourceGroup ClusterName KataPool Namespace; do
        [[ "$(jq -er --arg key "$key" '.[$key]' <<< "$state")" == \
           "$(jq -er --arg key "$key" '.[$key]' <<< "$config")" ]] ||
            die "Configuration $key differs from the recorded deployment."
    done
    subscription="$(jq -er .Subscription <<< "$state")"
    location="$(jq -er .Location <<< "$state")"
    environment="$(jq -er '.AzdEnvironment // error("Legacy CLI deployment; clean up with the original script.")' <<< "$state")"
}
assert_context() {
    [[ -n "${AZURE_ENV_NAME:-}" && -n "${AZURE_SUBSCRIPTION_ID:-}" && -n "${AZURE_LOCATION:-}" ]] ||
        die 'Run this hook through azd with a configured environment.'
    if [[ -n "$state" ]]; then
        [[ "$AZURE_ENV_NAME" == "$environment" && "$AZURE_SUBSCRIPTION_ID" == "$subscription" &&
           "$AZURE_LOCATION" == "$location" ]] || die 'azd environment does not match the recorded lab.'
    fi
}
initialize_provision_context() {
    [[ -n "${AZURE_ENV_NAME:-}" ]] || die 'Create/select an environment with azd env new or azd env select.'
    if [[ -n "$state" ]]; then
        [[ "$AZURE_ENV_NAME" == "$environment" &&
           ( -z "${AZURE_SUBSCRIPTION_ID:-}" || "$AZURE_SUBSCRIPTION_ID" == "$subscription" ) &&
           ( -z "${AZURE_LOCATION:-}" || "$AZURE_LOCATION" == "$location" ) ]] ||
            die 'azd environment does not match the recorded lab.'
    fi
    local proposed_sub='' proposed_location='' account
    if [[ -z "${AZURE_SUBSCRIPTION_ID:-}" ]]; then
        if [[ -n "$state" ]]; then
            proposed_sub="$subscription"
            printf 'Proposing the subscription from the recorded lab state.\n'
        else
            account="$(az_cli account show -o json)"
            subscription_readable "$(jq -er .id <<< "$account")" ||
                die "The current Azure CLI subscription '$(jq -er .name <<< "$account")' ($(jq -er .id <<< "$account")) denies reading resource groups, so it is not proposed. Find one you can use with: bash scripts/bash/lab.sh subscriptions --filter <part of a name>, then run: azd env set AZURE_SUBSCRIPTION_ID <id> --environment $AZURE_ENV_NAME and retry."
            proposed_sub="$(jq -er .id <<< "$account")"
            printf 'Proposing the current Azure CLI subscription: %s\n' "$(jq -er .name <<< "$account")"
        fi
    fi
    if [[ -z "${AZURE_LOCATION:-}" ]]; then
        proposed_location="$location"
        printf 'Proposing region: %s\n' "$proposed_location"
    fi
    if [[ -n "$proposed_sub" || -n "$proposed_location" ]]; then
        approve "Save missing subscription/location settings for azd environment $AZURE_ENV_NAME using this context?"
        if [[ -n "$proposed_sub" ]]; then
            azd_cli env set AZURE_SUBSCRIPTION_ID "$proposed_sub" --environment "$AZURE_ENV_NAME"
            export AZURE_SUBSCRIPTION_ID="$proposed_sub"
        fi
        if [[ -n "$proposed_location" ]]; then
            azd_cli env set AZURE_LOCATION "$proposed_location" --environment "$AZURE_ENV_NAME"
            export AZURE_LOCATION="$proposed_location"
        fi
    fi
    assert_context
}
subscription_readable() {
    # Reading resource groups is the minimum this lab needs; it does not prove permission to create them.
    az group exists -n "$resource_group" -o tsv --subscription "$1" --only-show-errors >/dev/null 2>&1
}
assert_ownership() {
    local exists group
    exists="$(az_cli group exists -n "$resource_group" -o tsv)"
    if [[ "$exists" == true ]]; then
        group="$(az_cli group show -n "$resource_group" -o json)"
        jq -e --arg owner "$(jq -er .OwnershipToken <<< "$state")" --arg env "$environment" \
            '.tags.kataLabOwner == $owner and .tags["azd-env-name"] == $env' <<< "$group" >/dev/null ||
            die 'Ownership tags do not match. Refusing the operation.'
    fi
}
preflight() {
    local cli account versions skus
    cli="$(az_cli version -o json)"
    version_ge "$(jq -er '."azure-cli"' <<< "$cli")" 2.80.0 || die 'Azure CLI 2.80.0 or later is required.'
    account="$(az_cli account show -o json)"
    versions="$(az_cli aks get-versions --location "$location" -o json)"
    local stable
    stable="$(jq -r '[.values[] | select(.isPreview != true) |
        select((.version | split(".") | map(tonumber)) >= [1,34])] |
        sort_by(.version | split(".") | map(tonumber)) | last | .version // empty' <<< "$versions")"
    [[ -n "$stable" ]] || die 'No stable Kubernetes version >= 1.34 found in this region.'
    [[ -n "$version" ]] || version="$stable"
    version_ge "$version" 1.34.0 || die 'Kata v2 requires Kubernetes >= 1.34.'
    skus="$(az_cli vm list-skus --location "$location" --size "$vm_size" --all -o json)"
    jq -e --arg size "$vm_size" '[.[] | select(.name == $size and .resourceType == "virtualMachines")] |
        length == 1 and (.[0] | ([.restrictions[] | select(.type == "Location")] | length == 0) and
        ([.capabilities[] | select(.name == "HyperVGenerations" and (.value | contains("V2")))] | length == 1))' \
        <<< "$skus" >/dev/null || die 'VM size unavailable/restricted or does not support generation 2.'
    skus="$(az_cli vm list-skus --location "$location" --size "$system_vm_size" --all -o json)"
    jq -e --arg size "$system_vm_size" '[.[] | select(.name == $size and .resourceType == "virtualMachines")] |
        length == 1 and ([.[0].restrictions[] | select(.type == "Location")] | length == 0)' \
        <<< "$skus" >/dev/null || die 'System VM size unavailable or restricted in the selected region.'
    printf 'Subscription: %s; region: %s; Kubernetes: %s\n' "$(jq -r .name <<< "$account")" "$location" "$version"
    printf 'System node %s and Kata node %s are billable. Check quota, nested virtualization, and regional Kata image rollout.\n' "$system_vm_size" "$vm_size"
}
public_ipv4() {
    command -v curl >/dev/null || return 1
    local ip
    ip="$(curl -fsS --max-time 10 "${LAB_PUBLIC_IP_URL:-https://api.ipify.org}")" || return 1
    python3 -c 'import ipaddress, sys; assert ipaddress.ip_address(sys.argv[1]).version == 4' "$ip" 2>/dev/null || return 1
    printf '%s\n' "$ip"
}
doctor_failed=false
check() {
    printf '%-4s %s: %s\n' "$1" "$2" "$3"
    [[ "$1" != FAIL ]] || doctor_failed=true
}
doctor() {
    local tool cli current account versions stable sku system_sku system_cores system_family need_cores kata_cores family_needed usage regional family_left system_family_left ranges
    for tool in azd kubectl; do
        if command -v "$tool" >/dev/null; then check PASS "tool $tool" installed; else check FAIL "tool $tool" 'not installed'; fi
    done
    if ! cli="$(az_cli version -o json 2>&1)"; then
        check FAIL 'azure cli' 'az version failed'; return
    fi
    current="$(jq -r '."azure-cli"' <<< "$cli")"
    if version_ge "$current" 2.80.0; then check PASS 'azure cli' "$current"; else check FAIL 'azure cli' "$current; 2.80.0 or later required"; fi
    if account="$(az_cli account show -o json 2>&1)"; then
        check PASS subscription "$(jq -r .name <<< "$account")"
    else
        check FAIL subscription 'not signed in; run az login'; return
    fi
    if [[ "$pool" == kata && "$namespace" == kata-lab ]]; then
        check PASS 'lab.config.json' 'KataPool and Namespace match the manifests'
    else
        check FAIL 'lab.config.json' 'keep KataPool=kata and Namespace=kata-lab'
    fi
    if versions="$(az_cli aks get-versions --location "$location" -o json 2>&1)"; then
        stable="$(jq -r '[.values[] | select(.isPreview != true) |
            select((.version | split(".") | map(tonumber)) >= [1,34])] |
            sort_by(.version | split(".") | map(tonumber)) | last | .version // empty' <<< "$versions")"
        if [[ -z "$stable" ]]; then
            check FAIL kubernetes "no stable version >= 1.34 in $location"
        elif [[ -n "$version" ]] && ! version_ge "$version" 1.34.0; then
            check FAIL kubernetes "configured $version is older than 1.34"
        else
            check PASS kubernetes "${version:-$stable} available in $location"
        fi
    else
        check FAIL kubernetes "cannot list versions for $location"
    fi
    if ! sku="$(az_cli vm list-skus --location "$location" --size "$vm_size" --all -o json 2>&1)"; then
        check FAIL 'vm size' "cannot query $vm_size in $location"
    elif jq -e --arg size "$vm_size" '[.[] | select(.name == $size and .resourceType == "virtualMachines")] |
        length == 1 and (.[0] | ([.restrictions[] | select(.type == "Location")] | length == 0) and
        ([.capabilities[] | select(.name == "HyperVGenerations" and (.value | contains("V2")))] | length == 1))' \
        <<< "$sku" >/dev/null; then
        check PASS 'vm size' "$vm_size available with generation 2 in $location"
        system_sku="$(az_cli vm list-skus --location "$location" --size "$system_vm_size" --all -o json)" ||
            { check FAIL 'system vm size' "cannot query $system_vm_size in $location"; return; }
        if ! jq -e --arg size "$system_vm_size" '[.[] | select(.name == $size and .resourceType == "virtualMachines")] |
            length == 1 and ([.[0].restrictions[] | select(.type == "Location")] | length == 0)' <<< "$system_sku" >/dev/null; then
            check FAIL 'system vm size' "$system_vm_size unavailable or restricted in $location"
            return
        fi
        check PASS 'system vm size' "$system_vm_size available in $location"
        kata_cores="$(jq -r --arg size "$vm_size" '[.[] | select(.name == $size)][0] |
            [.capabilities[] | select(.name == "vCPUs") | .value | tonumber][0] // 0' <<< "$sku")"
        system_cores="$(jq -r --arg size "$system_vm_size" '[.[] | select(.name == $size)][0] |
            [.capabilities[] | select(.name == "vCPUs") | .value | tonumber][0] // 0' <<< "$system_sku")"
        need_cores=$((kata_cores + system_cores))
        family="$(jq -r --arg size "$vm_size" '[.[] | select(.name == $size)][0].family // empty' <<< "$sku")"
        system_family="$(jq -r --arg size "$system_vm_size" '[.[] | select(.name == $size)][0].family // empty' <<< "$system_sku")"
        family_needed="$kata_cores"
        if [[ "$family" == "$system_family" ]]; then family_needed="$need_cores"; fi
        if (( kata_cores > 0 && system_cores > 0 )) && usage="$(az_cli vm list-usage --location "$location" -o json 2>&1)"; then
            regional="$(jq -r '[.[] | select(.name.value == "cores")][0] | (.limit | tonumber) - (.currentValue | tonumber)' <<< "$usage")"
            family_left="$(jq -r --arg family "$family" '[.[] | select((.name.value | ascii_downcase) == ($family | ascii_downcase))][0] |
                if . == null then "unknown" else (.limit | tonumber) - (.currentValue | tonumber) end' <<< "$usage")"
            if (( regional < need_cores )); then
                check FAIL 'regional vCPU quota' "$regional free, $need_cores needed"
            elif [[ "$family_left" != unknown ]] && (( family_left < family_needed )); then
                check FAIL 'family vCPU quota' "$family_left free of $family; insufficient for the configured nodes"
            else
                system_family_left="$(jq -r --arg family "$system_family" '[.[] | select((.name.value | ascii_downcase) == ($family | ascii_downcase))][0] |
                    if . == null then "unknown" else (.limit | tonumber) - (.currentValue | tonumber) end' <<< "$usage")"
                if [[ "$family" != "$system_family" && "$system_family_left" != unknown ]] && (( system_family_left < system_cores )); then
                    check FAIL 'family vCPU quota' "$system_family_left free of $system_family; $system_cores needed"
                else
                    check PASS 'vCPU quota' "$need_cores needed; regional $regional free, family ${family_left} free"
                fi
            fi
        else
            check WARN 'vCPU quota' 'could not read usage; check it in the portal'
        fi
    else
        check FAIL 'vm size' "$vm_size is unavailable, restricted, or lacks generation 2 in $location"
    fi
    current="$(az_cli feature show --namespace Microsoft.ContainerService --name KataVMIsolationV2Preview --query properties.state -o tsv 2>/dev/null || true)"
    if [[ "$current" == Registered ]]; then
        check PASS 'preview feature' 'KataVMIsolationV2Preview registered'
    else
        check WARN 'preview feature' "state '${current:-unknown}'; prepare-provision registers it and can take a while"
    fi
    ranges="$(jq -c '.ApiServerAuthorizedIpRanges // []' <<< "$config")"
    if [[ "$ranges" == '[]' && "$allow_unrestricted_api_server" != true ]]; then
        check FAIL 'api server access' 'unrestricted access is disabled; set ApiServerAuthorizedIpRanges or explicitly set AllowUnrestrictedApiServer=true'
    elif [[ "$ranges" == '[]' ]]; then
        check WARN 'api server access' 'public and unrestricted by explicit opt-in; use only for a disposable lab'
    else
        check PASS 'api server access' "restricted to $ranges"
    fi
}
assert_runtime() {
    local info image runtime nodes
    info="$(az_cli aks nodepool show -g "$resource_group" --cluster-name "$cluster" -n "$pool" -o json)"
    jq -e '.osSku == "AzureLinux" and .workloadRuntime == "KataVmIsolation"' <<< "$info" >/dev/null ||
        die 'The pool must use AzureLinux and KataVmIsolation.'
    version_ge "$(jq -er .orchestratorVersion <<< "$info")" 1.34.0 || die 'The pool requires Kubernetes >= 1.34.'
    image="$(jq -er .nodeImageVersion <<< "$info")"
    [[ "$image" =~ ([0-9]{6}\.[0-9]+\.[0-9]+)$ ]] || die "Unrecognized node image: $image"
    version_ge "${BASH_REMATCH[1]}" 202611.13.0 || die 'Node image is too old.'
    runtime="$(kube get runtimeclass kata-vm-isolation-v2 -o json)"
    printf 'RuntimeClass scheduling overhead: %s (not measured RAM usage)\n' "$(jq -er .overhead.podFixed.memory <<< "$runtime")"
    nodes="$(kube get nodes -l "kubernetes.azure.com/agentpool=$pool" -o json)"
    jq -e '.items | length == 1 and (.[0] |
        .metadata.labels["kubernetes.azure.com/kata-vm-isolation-v2"] == "true" and
        any(.status.conditions[]; .type == "Ready" and .status == "True"))' <<< "$nodes" >/dev/null ||
        die 'Expected exactly one Ready node with the managed Kata v2 label.'
    node="$(jq -er '.items[0].metadata.name' <<< "$nodes")"
}
apply_manifest() { kube apply -f "$root/manifests/$1"; }
remove_sessions() {
    kube -n "$namespace" delete pods -l app.kubernetes.io/part-of=kata-v2-lab --wait=true --timeout=180s
}
new_session() {
    local template
    template="$(kube create --dry-run=client --validate=false -f "$root/manifests/isolation.yaml" -o json)"
    # kubectl prints either one List or one JSON object per manifest document, depending on version.
    jq -s --arg name "$1" --arg node "$node" '(if length == 1 and (.[0] | has("items")) then .[0].items[1] else .[1] end) | .metadata.name = $name |
        .spec.nodeSelector["kubernetes.io/hostname"] = $node' <<< "$template" | kube create -f -
}
wait_session() { kube -n "$namespace" wait --for=condition=Ready "pod/$1" --timeout=300s; }
delete_session() { kube -n "$namespace" delete pod "$1" --wait=true --timeout=180s; }
new_run_id() { python3 -c 'from datetime import datetime; print(datetime.now().strftime("%Y%m%d-%H%M%S-%f"))'; }
now_seconds() { python3 -c 'import time; print(time.time())'; }
last_line() { grep -v '^[[:space:]]*$' "$1" | tail -n 1 || true; }
latest_result() { find "$root/results" -maxdepth 1 -name "$1" 2>/dev/null | sort | tail -n 1 || true; }
smoke_step() {
    local name="$1"
    shift
    bash "${BASH_SOURCE[0]}" "$@" --yes > "$smoke_dir/$name.log" 2>&1
}
run_experiment() {
    local name="$1"
    shift
    python3 -B "$root/demo/experiments.py" "$name" --kubeconfig "$kubeconfig" --namespace "$namespace" \
        --results "$root/results" --manifests "$root/manifests" --pool "$pool" --vm-size "$vm_size" \
        --node "${node:-}" --subscription "$subscription" --resource-group "$resource_group" \
        --cluster "$cluster" --location "$location" "$@"
}
add_row() {
    smoke_rows+=("$1"$'\t'"$2"$'\t'"$3")
    [[ "$2" != FAIL ]] || smoke_failed=true
}
compare_results() {
    python3 - "$root/results" <<'PY'
import csv, math, statistics, sys
from pathlib import Path

results = Path(sys.argv[1])


def stats(rows, column):
    if not rows or column not in rows[0]:
        return None
    values = sorted(float(row[column]) for row in rows)
    return {"n": len(values), "mean": statistics.mean(values), "median": statistics.median(values),
            "p95": values[math.ceil(0.95 * len(values)) - 1], "min": values[0], "max": values[-1]}


def latest(mode):
    files = sorted(results.glob(f"{mode}-*.csv")) if results.is_dir() else []
    if not files:
        return None
    with files[-1].open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    return {"mode": mode, "file": files[-1].name, "api": stats(rows, "Seconds"),
            "client": stats(rows, "ClientSeconds"), "node": rows[0]["NodeImage"], "harness": rows[0].get("Harness", "")}


cold, template = latest("cold"), latest("template")
if cold is None and template is None:
    sys.exit("No benchmark results found. Run benchmark first.")
print(f'{"Mode":<9}{"Samples":>8}{"Mean":>8}{"Median":>8}{"P95":>8}{"Min":>8}{"Max":>8}{"ClientMedian":>14}  {"Harness":<10}File')
for item in (cold, template):
    if item:
        api, client = item["api"], item["client"]
        client_median = f'{client["median"]:.2f}' if client else "n/a"
        print(f'{item["mode"]:<9}{api["n"]:>8}{api["mean"]:>8.2f}{api["median"]:>8.2f}{api["p95"]:>8.2f}'
              f'{api["min"]:>8.2f}{api["max"]:>8.2f}{client_median:>14}  {item["harness"] or "unknown":<10}{item["file"]}')
if cold is None or template is None:
    print("Only one mode has results; nothing to compare yet.")
    sys.exit(0)


def change(before, after):
    return "n/a" if before == 0 else f"{int(round((after - before) / before * 100))}%"


a, b = cold["api"]["median"], template["api"]["median"]
print(f"Median change cold -> template (API timestamps): {change(a, b)} ({a:.2f} s -> {b:.2f} s)")
same_harness = bool(cold["harness"]) and cold["harness"] == template["harness"]
if cold["client"] and template["client"]:
    if same_harness:
        a, b = cold["client"]["median"], template["client"]["median"]
        print(f"Median change cold -> template (client observed): {change(a, b)} ({a:.2f} s -> {b:.2f} s)")
    else:
        print("Client-observed medians not compared: the runs came from different or unknown scripts "
              f"(cold: '{cold['harness']}', template: '{template['harness']}'), so their kubectl overhead differs.")
if cold["api"]["n"] < 20 or template["api"]["n"] < 20:
    print("Caution: fewer than 20 samples in a mode; treat the result as indicative.")
if abs(cold["api"]["median"] - template["api"]["median"]) < 1:
    print("Caution: the median difference is below the 1 s API timestamp resolution; " +
          ("prefer the client-observed medians." if same_harness else "rerun both modes with the same script for finer client-observed timing."))
if cold["node"] != template["node"]:
    print("Caution: the two runs used different node images.")
print("Client-observed time includes kubectl process overhead in both modes. This is one node, image-cache-warm.")
PY
}

case "$action" in preflight|doctor|deploy|preview|prepare-provision|subscriptions|compare|dashboard|capacity) ;; *) read_state ;; esac
case "$action" in
    verify|run-demo|run-scenarios|benchmark|smoke|security|isolation-boundaries|concurrency|memory|agent-loop) approve 'Replace disposable lab pods and run the exercise?' ;;
esac
case "$action" in
    doctor)
        doctor
        if $doctor_failed; then die 'Doctor found blocking problems. Fix the FAIL lines before deploying.'; fi
        printf 'Doctor found no blocking problems. Warnings are advisory.\n' ;;
    preflight)
        preflight
        az_cli feature show --namespace Microsoft.ContainerService --name KataVMIsolationV2Preview --query properties.state -o tsv
        az_cli vm list-usage --location "$location" -o table ;;
    deploy)
        approve 'Run azd up to provision a billable AKS lab?'
        azd_cli up ;;
    preview)
        printf 'Preparing the azd environment first; this may register the Kata preview feature and update local state.\n'
        azd_cli hooks run preprovision
        azd_cli provision --preview ;;
    prepare-provision)
        [[ "$pool" == kata && "$namespace" == kata-lab ]] || die 'Keep KataPool=kata and Namespace=kata-lab.'
        authorized_ip_ranges_json="$(jq -ce '
            .ApiServerAuthorizedIpRanges |
            if type == "array" and all(.[]; type == "string") then . else error("must be an array of strings") end
        ' <<< "$config")" || die 'ApiServerAuthorizedIpRanges must be an array of IPv4 CIDR strings.'
        if jq -e 'index("auto") != null' <<< "$authorized_ip_ranges_json" >/dev/null; then
            my_ip="$(public_ipv4)" || die 'Could not detect this machine'"'"'s public IPv4 address (needs curl and internet access). Put your CIDR in ApiServerAuthorizedIpRanges instead.'
            authorized_ip_ranges_json="$(jq -c --arg ip "$my_ip/32" 'map(if . == "auto" then $ip else . end) | unique' <<< "$authorized_ip_ranges_json")"
            printf 'Restricting the AKS API server to this machine: %s/32\n' "$my_ip"
        fi
        python3 -c '
import ipaddress, json, sys
for value in json.loads(sys.argv[1]):
    network = ipaddress.ip_network(value, strict=True)
    if network.version != 4 or network.prefixlen == 0:
        raise ValueError(value)
' "$authorized_ip_ranges_json" 2>/dev/null ||
            die 'ApiServerAuthorizedIpRanges must contain IPv4 CIDR network addresses (for example, ["203.0.113.10/32"]); do not use 0.0.0.0/0.'
        if [[ "$authorized_ip_ranges_json" == '[]' && "$allow_unrestricted_api_server" != true ]]; then
            die 'Unrestricted AKS API access is disabled. Set ApiServerAuthorizedIpRanges, or explicitly set AllowUnrestrictedApiServer=true (or LAB_ALLOW_UNRESTRICTED_API_SERVER=1).'
        fi
        [[ "$authorized_ip_ranges_json" != '[]' ]] ||
            printf 'WARNING: explicitly allowing a public, unrestricted AKS API endpoint for this disposable lab.\n' >&2
        if [[ -f "$state_file" ]]; then
            read_state
        fi
        initialize_provision_context
        if [[ -z "$state" ]]; then
            subscription="$AZURE_SUBSCRIPTION_ID"
            environment="$AZURE_ENV_NAME"
            location="$AZURE_LOCATION"
            owner="$(python3 -c 'import uuid; print(uuid.uuid4())')"
            state="$(jq -n --arg sub "$subscription" --arg rg "$resource_group" --arg cluster "$cluster" \
                --arg location "$location" --arg pool "$pool" --arg namespace "$namespace" \
                --arg env "$environment" --arg owner "$owner" --arg created "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
                '{Subscription:$sub, ResourceGroup:$rg, ClusterName:$cluster, Location:$location,
                  KataPool:$pool, Namespace:$namespace, AzdEnvironment:$env, OwnershipToken:$owner,
                  TemplateRequested:false, CreatedUtc:$created}')"
        fi
        az_cli group exists -n "$resource_group" -o tsv >/dev/null ||
            die "Cannot read resource groups in subscription $subscription; access may be denied (Forbidden). Choose a subscription where you can create resource groups: azd env set AZURE_SUBSCRIPTION_ID <id> --environment $AZURE_ENV_NAME, then retry."
        assert_ownership
        preflight
        if [[ "$(printf '%s' "${KATA_ENABLE_FOUNDRY:-}" | tr '[:upper:]' '[:lower:]')" == true ]]; then
            python3 -B "$root/demo/foundry_preflight.py" --subscription "$subscription" --location "$location" ||
                die 'Foundry model availability/quota preflight failed; fix the model, region, or quota before provisioning.'
        fi
        approve 'Register subscription preview/provider and prepare billable azd infrastructure?'
        save_state
        azd_cli env set KATA_RESOURCE_GROUP "$resource_group" --environment "$environment"
        azd_cli env set KATA_CLUSTER_NAME "$cluster" --environment "$environment"
        azd_cli env set KATA_KUBERNETES_VERSION "$version" --environment "$environment"
        azd_cli env set KATA_VM_SIZE "$vm_size" --environment "$environment"
        azd_cli env set KATA_SYSTEM_VM_SIZE "$system_vm_size" --environment "$environment"
        azd_cli env set KATA_API_SERVER_AUTHORIZED_IP_RANGES "$authorized_ip_ranges_json" --environment "$environment"
        azd_cli env set KATA_ALLOW_UNRESTRICTED_API_SERVER "$allow_unrestricted_api_server" --environment "$environment"
        azd_cli env set KATA_OWNERSHIP_TOKEN "$(jq -er .OwnershipToken <<< "$state")" --environment "$environment"
        az_cli feature register --namespace Microsoft.ContainerService --name KataVMIsolationV2Preview -o none
        deadline=$((SECONDS + 1800))
        while :; do
            feature="$(az_cli feature show --namespace Microsoft.ContainerService --name KataVMIsolationV2Preview --query properties.state -o tsv)"
            [[ "$feature" != Registered ]] || break
            (( SECONDS < deadline )) || die 'Preview registration timed out.'
            sleep 15
        done
        az_cli provider register --namespace Microsoft.ContainerService --wait ;;
    configure)
        assert_context
        assert_ownership
        az_cli aks get-credentials -g "$resource_group" -n "$cluster" --file "$kubeconfig" --overwrite-existing -o none
        deadline=$((SECONDS + 300))
        while :; do
            classes="$(kube get runtimeclasses -o json)"
            if jq -e 'any(.items[]; .metadata.name == "kata-vm-isolation-v2")' <<< "$classes" >/dev/null; then break; fi
            (( SECONDS < deadline )) || die 'Kata v2 RuntimeClass did not reconcile.'
            sleep 10
        done
        assert_runtime
        apply_manifest namespace.yaml
        apply_manifest network-policy.yaml ;;
    verify)
        assert_runtime
        remove_sessions
        apply_manifest isolation.yaml
        wait_session normal
        wait_session guest-a
        new_session guest-b
        wait_session guest-b
        host_kernel="$(kube -n "$namespace" exec normal -- uname -r)"
        guest_kernel="$(kube -n "$namespace" exec guest-a -- uname -r)"
        printf 'Node: %s; host kernel: %s; guest kernel: %s\n' "$node" "$host_kernel" "$guest_kernel"
        [[ "$host_kernel" != "$guest_kernel" ]] || die 'Kernel versions match; inspect runtime/isolation manually.'
        kube -n "$namespace" exec guest-a -- sh -ec 'echo session-a > /workspace/only-a'
        kube -n "$namespace" exec guest-b -- sh -ec 'test ! -e /workspace/only-a'
        kube -n "$namespace" get pods -o wide ;;
    run-demo)
        assert_runtime
        remove_sessions
        new_session coding-task
        wait_session coding-task
        kube -n "$namespace" exec -i coding-task -- python -B - < "$root/demo/coding-task.py"
        mkdir -p "$root/results"
        report="$(kube -n "$namespace" exec coding-task -- cat /workspace/report.json)"
        jq -e '.before_exit_code == 1 and .after_exit_code == 0 and .tests == 2' <<< "$report" >/dev/null ||
            die 'Unexpected coding task result.'
        printf '%s\n' "$report" > "$root/results/coding-task.json"
        if $check; then
            python3 "$root/demo/check_expected.py" "$root/demo/expected.json" coding-task "$root/results/coding-task.json" ||
                die 'The coding demo report differs from demo/expected.json.'
        fi ;;
    run-scenarios)
        assert_runtime
        run_dir="$root/results/scenarios-$(new_run_id)"
        mkdir -p "$run_dir"
        failed_checks=()
        names=("$scenario")
        if [[ "$scenario" == all ]]; then
            names=()
            cr=$'\r'
            while IFS= read -r name; do names+=("${name%"$cr"}"); done < <(jq -r 'keys[]' "$root/demo/fixtures.json")
            [[ "${#names[@]}" -eq 5 ]] || die 'Expected five scenario fixtures.'
        fi
        remove_sessions
        for name in "${names[@]}"; do
            pod="scenario-$name"
            new_session "$pod"
            wait_session "$pod"
            kube -n "$namespace" exec -i "$pod" -- python -B -c \
                'import pathlib,sys; pathlib.Path("/workspace/scenarios.py").write_text(sys.stdin.read(), encoding="utf-8")' \
                < "$root/demo/scenarios.py"
            input_json="$(jq -e --arg name "$name" '.[$name]' "$root/demo/fixtures.json")"
            kube -n "$namespace" exec -i "$pod" -- python -B /workspace/scenarios.py \
                --scenario "$name" --input - --workspace /workspace <<< "$input_json"
            report="$(kube -n "$namespace" exec "$pod" -- cat /workspace/report.json)"
            jq -e --arg name "$name" '.scenario == $name and .execution == "deterministic-tool"' <<< "$report" >/dev/null ||
                die "Unexpected report for $name; pod retained."
            printf '%s\n' "$report" > "$run_dir/$name.json"
            printf '%s\n' "$input_json" > "$run_dir/$name-input.json"
            if $check; then
                python3 "$root/demo/check_expected.py" "$root/demo/expected.json" "$name" "$run_dir/$name.json" ||
                    failed_checks+=("$name")
            fi
            delete_session "$pod"
        done
        printf 'Scenario reports and inputs saved to %s\n' "$run_dir"
        if (( ${#failed_checks[@]} > 0 )); then
            die "Results differ from demo/expected.json for: ${failed_checks[*]}. Expected values apply to the default fixtures."
        fi ;;
    initialize-template)
        assert_runtime
        approve 'Run a privileged hostPID DaemonSet as node root and initialize persistent VM templates?'
        state="$(jq '.TemplateRequested = true' <<< "$state")"
        save_state
        apply_manifest template-init.yaml
        kube -n kube-system rollout status daemonset/kata-lab-template-init --timeout=600s
        printf 'Template initialized. Removing the DaemonSet does not erase the host template.\n' ;;
    benchmark)
        assert_runtime
        daemonsets="$(kube -n kube-system get daemonsets -o json)"
        initializer="$(jq '[.items[] | select(.metadata.name == "kata-lab-template-init")]' <<< "$daemonsets")"
        initialized=false
        if jq -e '.TemplateRequested == true' <<< "$state" >/dev/null || [[ "$(jq length <<< "$initializer")" != 0 ]]; then
            initialized=true
        fi
        if [[ "$mode" == auto ]]; then
            if $initialized; then mode=template; else mode=cold; fi
            printf 'Mode auto selected: %s.\n' "$mode"
        fi
        if [[ "$mode" == cold ]]; then
            ! $initialized ||
                die 'Cold baseline invalid after template initialization was requested. Recreate the lab/pool; deleting the initializer does not reset templates. To measure the initialized node use --mode template (or the default --mode auto).'
        else
            jq -e '.TemplateRequested == true' <<< "$state" >/dev/null || die 'Run initialize-template first.'
            jq -e 'length == 1 and (.[0].status | .desiredNumberScheduled == 1 and .numberReady == 1)' \
                <<< "$initializer" >/dev/null || die 'Template initializer is not ready on the single node.'
        fi
        remove_sessions
        mkdir -p "$root/results"
        csv="$root/results/$mode-$(new_run_id).csv"
        printf '"Mode","Iteration","Node","CreatedUtc","ReadyUtc","Seconds","ClientSeconds","NodeImage","ImageID","Harness"\n' > "$csv"
        node_image="$(kube get node "$node" -o 'jsonpath={.metadata.labels.kubernetes\.azure\.com/node-image-version}')"
        for ((i=0; i<=iterations; i++)); do
            pod="bench-$mode-$i"
            started="$(now_seconds)"
            new_session "$pod"
            wait_session "$pod"
            finished="$(now_seconds)"
            info="$(kube -n "$namespace" get pod "$pod" -o json)"
            if (( i > 0 )); then
                # Python handles RFC3339 timestamps consistently on Linux and macOS.
                printf '%s' "$info" | python3 -c '
import csv, json, sys
from datetime import datetime
pod = json.load(sys.stdin)
created = pod["metadata"]["creationTimestamp"]
ready = next(c["lastTransitionTime"] for c in pod["status"]["conditions"] if c["type"] == "Ready" and c["status"] == "True")
seconds = (datetime.fromisoformat(ready.replace("Z", "+00:00")) - datetime.fromisoformat(created.replace("Z", "+00:00"))).total_seconds()
client = round(float(sys.argv[5]) - float(sys.argv[4]), 3)
csv.writer(sys.stdout).writerow([sys.argv[1], int(sys.argv[2]), pod["spec"]["nodeName"], created, ready, seconds, client, sys.argv[3], pod["status"]["containerStatuses"][0]["imageID"], "bash"])
' "$mode" "$i" "$node_image" "$started" "$finished" >> "$csv"
            fi
            delete_session "$pod"
        done
        python3 -c '
import csv, math, statistics, sys
with open(sys.argv[1], newline="") as stream:
    rows = list(csv.DictReader(stream))
api = sorted(float(row["Seconds"]) for row in rows)
client = sorted(float(row["ClientSeconds"]) for row in rows)
p95 = api[math.ceil(0.95 * len(api)) - 1]
print({"samples": len(api), "mean_seconds": round(statistics.mean(api), 2), "median_seconds": statistics.median(api),
       "p95_seconds": p95, "min_seconds": api[0], "max_seconds": api[-1], "client_median_seconds": round(statistics.median(client), 2)})
print(f"Benchmark result: mode={sys.argv[2]} samples={len(api)} median={statistics.median(api):.2f} p95={p95:.2f} client_median={statistics.median(client):.2f}")
' "$csv" "$mode"
        printf 'Seconds = API creation -> Pod Ready (timestamp precision ~1 s). ClientSeconds = create -> ready as seen by this script, including kubectl overhead. Image-cache-warm, sequential, one node. CSV: %s\n' "$csv" ;;
    compare)
        compare_results ;;
    dashboard)
        mkdir -p "$root/results"
        python3 -B "$root/demo/dashboard.py" --root "$root" --output "$root/results/dashboard.html"
        printf 'Dashboard written to %s\n' "$root/results/dashboard.html" ;;
    security|isolation-boundaries)
        assert_runtime
        remove_sessions
        run_experiment "$action" ;;
    concurrency|memory)
        assert_runtime
        remove_sessions
        extra=()
        (( parallel == 0 )) || extra=(--parallel "$parallel")
        run_experiment "$action" ${extra[@]+"${extra[@]}"} ;;
    agent-loop)
        assert_runtime
        remove_sessions
        run_experiment agent-loop --provider "$provider" ;;
    blast-radius)
        assert_runtime
        approve 'Run PRIVILEGED pods (normal and Kata) in a separate namespace and read the first 2 KiB of host disk partitions from the normal pod?'
        remove_sessions
        run_experiment blast-radius ;;
    cold-repeat)
        assert_runtime
        assert_ownership
        approve "Add a temporary billable Kata node pool $repeats time(s), measure cold starts on it, and delete it each time?"
        remove_sessions
        run_experiment cold-repeat --repeats "$repeats" --iterations "$iterations" ;;
    paired-benchmark)
        assert_runtime
        assert_ownership
        approve "Create $repeats fresh billable pools, initialize a privileged template on each, measure both modes and delete each pool?"
        remove_sessions
        extra=()
        [[ "$cold_image" != true ]] || extra=(--cold-image)
        run_experiment paired-benchmark --repeats "$repeats" --iterations "$iterations" \
            ${extra[@]+"${extra[@]}"} ;;
    performance-study)
        assert_runtime
        assert_ownership
        printf 'Cost scope: 8 fresh billable pools per image per repeat (2 cache arms x 2 probes x 2 guest modes), one at a time.\n'
        printf 'Cold cache means image-reference eviction only, not layer purging; no shared-cache deletions.\n'
        approve 'Create and delete billable study pools and run privileged template/cache-inspection pods as node root?'
        remove_sessions
        study_parallel="$parallel"
        (( study_parallel != 0 )) || study_parallel=3
        extra=()
        [[ -z "$images" ]] || extra=(--images "$images")
        run_experiment performance-study --iterations "$iterations" --repeats "$repeats" \
            --parallel "$study_parallel" --seed "$seed" ${extra[@]+"${extra[@]}"} ;;
    failure-recovery)
        assert_runtime
        assert_ownership
        approve "Run $recovery failure recovery? Node mode creates and reimages a temporary billable pool; safe mode replaces only disposable lab pods."
        remove_sessions
        run_experiment failure-recovery --recovery "$recovery" ;;
    capacity)
        [[ ! -f "$state_file" ]] || read_state
        extra=()
        [[ -z "$regions" ]] || extra=(--regions "$regions")
        run_experiment capacity ${extra[@]+"${extra[@]}"} ;;
    stop)
        assert_ownership
        approve 'Stop the AKS cluster (compute billing stops; storage and the control plane tier keep their cost)?'
        az_cli aks stop -g "$resource_group" -n "$cluster"
        printf 'Cluster stopped. Run start to resume it. Disks and public IP still bill.\n' ;;
    start)
        assert_ownership
        approve 'Start the stopped AKS cluster (node compute billing resumes)?'
        az_cli aks start -g "$resource_group" -n "$cluster"
        az_cli aks get-credentials -g "$resource_group" -n "$cluster" --file "$kubeconfig" --overwrite-existing -o none
        printf 'Cluster started and kubeconfig refreshed. Run status, then smoke.\n' ;;
    status)
        printf 'Lab %s in %s (%s); subscription %s; azd environment %s.\n' "$cluster" "$resource_group" "$location" "$subscription" "$environment"
        exists="$(az_cli group exists -n "$resource_group" -o tsv)"
        if [[ "$exists" != true ]]; then
            printf 'The resource group does not exist, so no lab resources are billing. Local state is retained for recovery.\n'
        else
            info="$(az_cli aks show -g "$resource_group" -n "$cluster" \
                --query '{state:provisioningState,version:kubernetesVersion,power:powerState.code}' -o json)"
            printf 'Cluster: %s; Kubernetes %s; power state %s.\n' "$(jq -er .state <<< "$info")" \
                "$(jq -er .version <<< "$info")" "$(jq -er .power <<< "$info")"
            az_cli aks nodepool list -g "$resource_group" --cluster-name "$cluster" \
                --query '[].{name:name,runtime:workloadRuntime,vm:vmSize,state:provisioningState}' -o table
            if [[ -f "$kubeconfig" ]]; then
                daemonsets="$(kube -n kube-system get daemonsets -o json)"
                if jq -e '.TemplateRequested == true' <<< "$state" >/dev/null ||
                    jq -e 'any(.items[]; .metadata.name == "kata-lab-template-init")' <<< "$daemonsets" >/dev/null; then
                    printf 'VM template: initialized (permanent on the node).\n'
                else
                    printf 'VM template: not initialized (a cold baseline is still possible).\n'
                fi
                kube -n "$namespace" get pods -o wide
            else
                printf 'No local kubeconfig; run configure to fetch it.\n'
            fi
            latest=''
            for pattern in 'scenarios-*' 'smoke-*' 'cold-*.csv' 'template-*.csv' 'coding-task.json'; do
                found="$(latest_result "$pattern")"
                [[ -z "$found" ]] || latest="${latest:+$latest, }$(basename "$found")"
            done
            if [[ -n "$latest" ]]; then printf 'Latest results: %s\n' "$latest"; else printf 'No local results yet.\n'; fi
            printf "Billing: %s nodes and networking accrue charges until 'azd down' completes (see README cleanup).\n" "$vm_size"
            if [[ "$(jq -er .power <<< "$info")" == Running ]]; then
                age_hours="$(jq -r 'if .CreatedUtc then ((now - (.CreatedUtc | fromdateiso8601)) / 3600 | floor) else empty end' <<< "$state")"
                if [[ -n "$age_hours" ]] && (( age_hours >= ${LAB_MAX_HOURS:-8} )); then
                    printf 'WARNING: this lab was provisioned %s hours ago and is still running. Run stop to pause compute or azd down to delete it.\n' "$age_hours"
                fi
            fi
        fi ;;
    subscriptions)
        all="$(az_cli account list --query "[?state=='Enabled'].{name:name,id:id}" -o json)"
        matched="$(jq -c --arg f "$filter" '[.[] | select((.name | ascii_downcase) | contains($f | ascii_downcase))]' <<< "$all")"
        count="$(jq length <<< "$matched")"
        (( count > 0 )) || die "No enabled subscription name contains '$filter'."
        if (( count > 20 )); then
            jq -r '.[] | [.name, .id] | @tsv' <<< "$matched"
            die "$count subscriptions match. Narrow the list with --filter <part of a name> so access can be checked."
        fi
        printf '%-45s %-38s %s\n' Name Id CanReadResourceGroups
        while IFS=$'\t' read -r sub_name sub_id; do
            if subscription_readable "$sub_id"; then readable=True; else readable=False; fi
            printf '%-45s %-38s %s\n' "$sub_name" "$sub_id" "$readable"
        done < <(jq -r '.[] | [.name, .id] | @tsv' <<< "$matched")
        printf 'Reading resource groups is necessary but not sufficient: you also need rights to create resources.\n'
        printf 'Use one with: azd env set AZURE_SUBSCRIPTION_ID <id> --environment <azd environment>\n' ;;
    smoke)
        smoke_dir="$root/results/smoke-$(new_run_id)"
        mkdir -p "$smoke_dir"
        smoke_rows=()
        smoke_failed=false
        already_initialized=false
        jq -e '.TemplateRequested == true' <<< "$state" >/dev/null && already_initialized=true
        if $include_template && ! $already_initialized; then
            approve 'Run a privileged hostPID DaemonSet as node root and initialize persistent VM templates as part of the smoke test?'
        fi
        if smoke_step verify verify; then
            detail="$(grep -m1 '^Node:' "$smoke_dir/verify.log" || true)"
            add_row isolation PASS "$detail"
        else
            add_row isolation FAIL "$(last_line "$smoke_dir/verify.log")"
        fi
        if smoke_step scenarios run-scenarios --check; then ok=true; else ok=false; fi
        verdicts="$(grep -E '^(PASS|FAIL) [^ ]+$' "$smoke_dir/scenarios.log" || true)"
        saw_fail=false
        while IFS=' ' read -r word name; do
            [[ -n "$word" ]] || continue
            add_row "scenario: $name" "$word" 'matches demo/expected.json'
            [[ "$word" != FAIL ]] || saw_fail=true
        done <<< "$verdicts"
        if ! $ok && ! $saw_fail; then add_row scenarios FAIL "$(last_line "$smoke_dir/scenarios.log")"; fi
        if smoke_step demo run-demo --check; then
            add_row 'coding demo' PASS 'two failures, then two passes'
        else
            add_row 'coding demo' FAIL "$(last_line "$smoke_dir/demo.log")"
        fi
        if smoke_step security security; then policy_ok=PASS; else policy_ok=FAIL; fi
        policy_line="$(grep -m1 '^Sandbox policy:' "$smoke_dir/security.log" || true)"
        add_row 'sandbox policy' "$policy_ok" "${policy_line#Sandbox policy: }"
        while IFS= read -r line; do
            [[ -n "$line" ]] || continue
            word="${line%% *}"
            rest="${line#* }"
            add_row "security: ${rest%%: *}" "$word" "${rest#*: }"
        done < <(grep -E '^(FAIL|INFO) [^ ]+:' "$smoke_dir/security.log" || true)
        bench_steps=("benchmark|auto")
        if $include_template && ! $already_initialized; then
            if smoke_step template-init initialize-template; then
                add_row 'template initialization' PASS 'DaemonSet rolled out'
                bench_steps+=("benchmark-template|template")
            else
                add_row 'template initialization' FAIL "$(last_line "$smoke_dir/template-init.log")"
            fi
        fi
        for item in "${bench_steps[@]}"; do
            step_name="${item%%|*}"
            step_mode="${item##*|}"
            if smoke_step "$step_name" benchmark --mode "$step_mode" --iterations "$iterations"; then
                add_row "$step_name" PASS "$(grep -m1 '^Benchmark result:' "$smoke_dir/$step_name.log" | sed 's/^Benchmark result: //' || true)"
            else
                add_row "$step_name" FAIL "$(last_line "$smoke_dir/$step_name.log")"
            fi
        done
        smoke_step compare compare || true
        {
            printf '%-32s %-6s %s\n' Step Result Detail
            for row in "${smoke_rows[@]}"; do
                IFS=$'\t' read -r step_label step_result step_detail <<< "$row"
                printf '%-32s %-6s %s\n' "$step_label" "$step_result" "$step_detail"
            done
            printf '\n'
            cat "$smoke_dir/compare.log"
        } | tee "$smoke_dir/summary.txt"
        steps_json="$(for row in "${smoke_rows[@]}"; do
            IFS=$'\t' read -r step_label step_result step_detail <<< "$row"
            jq -n --arg step "$step_label" --arg result "$step_result" --arg detail "$step_detail" \
                '{step: $step, result: $result, detail: $detail}'
        done | jq -s .)"
        if $smoke_failed; then smoke_passed=false; else smoke_passed=true; fi
        jq -n --arg generated "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --argjson iterations "$iterations" \
            --argjson include "$include_template" --argjson passed "$smoke_passed" --argjson steps "$steps_json" \
            --arg comparison "$(cat "$smoke_dir/compare.log")" \
            '{generated_utc: $generated, iterations: $iterations, include_template: $include, passed: $passed,
              steps: $steps, comparison: $comparison}' > "$smoke_dir/summary.json"
        printf '\nStep logs: %s\n' "$smoke_dir"
        if $smoke_failed; then die "SMOKE FAILED. See $smoke_dir."; fi
        printf 'SMOKE PASSED. Remember: the lab still bills until azd down completes.\n' ;;
    cleanup)
        approve 'Run azd down to delete the dedicated lab resources?'
        azd_cli down --environment "$environment" ;;
    guard-down)
        assert_context
        assert_ownership
        approve 'Allow azd down to delete the entire dedicated lab resource group?' ;;
    finalize-cleanup)
        assert_context
        exists="$(az_cli group exists -n "$resource_group" -o tsv)"
        [[ "$exists" == false ]] || die 'Resource group still exists; retaining recovery state.'
        rm -f -- "$kubeconfig" "$state_file"
        printf 'Lab deleted. Local results and subscription-wide preview registration retained.\n' ;;
esac
