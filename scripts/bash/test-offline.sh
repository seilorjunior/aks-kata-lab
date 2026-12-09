#!/usr/bin/env bash
set -Eeuo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
for tool in jq python3; do command -v "$tool" >/dev/null || { echo "Install $tool." >&2; exit 1; }; done
jq -e '.parameters.allowUnrestrictedApiServer.value == "${KATA_ALLOW_UNRESTRICTED_API_SERVER}"' \
    "$root/infra/main.parameters.json" >/dev/null
temporary_root="$root/.offline-bash-test-$$-$RANDOM"
mkdir -- "$temporary_root"
trap 'rm -rf -- "$temporary_root"' EXIT
mkdir -p "$temporary_root/scripts/bash" "$temporary_root/demo"
cp -- "$root/scripts/bash/lab.sh" "$temporary_root/scripts/bash/lab.sh"
cp -- "$root/lab.config.json" "$temporary_root/lab.config.json"
cp -- "$root/demo/scenarios.py" "$root/demo/fixtures.json" "$root/demo/api-access-contract.json" "$root/demo/coding-task.py" \
    "$root/demo/expected.json" "$root/demo/check_expected.py" "$root/demo/dashboard.py" \
    "$root/demo/labkit.py" "$root/demo/experiments.py" "$root/demo/agent_loop.py" "$root/demo/fake_tools.py" \
    "$root/demo/security-checks.py" "$root/demo/blast-radius.py" "$root/demo/foundry_preflight.py" "$temporary_root/demo/"
cp -- "$root/demo/recovery.py" "$root/demo/isolation.py" "$root/demo/performance.py" "$temporary_root/demo/"
# The Python experiments run against a built-in fake kubectl/az (demo/fake_tools.py), never a real cluster.
export LAB_FAKE_TOOLS=1 LAB_FAKE_PRICES=1 LAB_FAKE_SECURITY_FAIL=workspace-size-bounded
unset LAB_ALLOW_UNRESTRICTED_API_SERVER
export KATA_TEST_ROOT="$temporary_root"
export KATA_TEST_LOG="$temporary_root/commands.log"
export KATA_TEST_OWNER=owned
export KATA_TEST_EXISTS=false
export KATA_TEST_FAIL=''
export KATA_TEST_CLI=2.80.0
export AZURE_ENV_NAME=offline-env
export AZURE_SUBSCRIPTION_ID=offline-subscription
export AZURE_LOCATION=westus3
: > "$KATA_TEST_LOG"

# Exported functions intercept every cloud command in the child Bash process.
az() {
    printf 'az %s\n' "$*" >> "$KATA_TEST_LOG"
    case "$*" in
        version\ *) printf '{"azure-cli":"%s"}\n' "$KATA_TEST_CLI" ;;
        account\ show\ *) printf '{"name":"offline-lab","id":"%s"}\n' "${KATA_TEST_DEFAULT_SUB:-offline-subscription}" ;;
        account\ list\ *)
            if [[ "${KATA_TEST_MANY:-}" == 1 ]]; then
                jq -n '[range(1; 26) | {name: "Bulk \(.)", id: "bulk-\(.)"}]'
            else
                echo '[{"name":"Offline Lab","id":"offline-subscription"},{"name":"Other Offline","id":"other-subscription"},{"name":"Blocked Offline","id":"blocked-subscription"}]'
            fi ;;
        aks\ show\ *) echo '{"state":"Succeeded","version":"1.35.0","power":"Running"}' ;;
        aks\ nodepool\ list\ *) printf 'Name    Runtime          Vm                 State\nsystem  None             Standard_D4ads_v6  Succeeded\nkata    KataVmIsolation  Standard_D4ads_v6  Succeeded\n' ;;
        aks\ get-versions\ *) echo '{"values":[{"version":"1.35.0"}]}' ;;
        vm\ list-skus\ *)
            if [[ "$*" == *'--size Standard_D2ads_v6 '* ]]; then
                echo '[{"name":"Standard_D2ads_v6","resourceType":"virtualMachines","family":"standardDADSv6Family","restrictions":[],"capabilities":[{"name":"HyperVGenerations","value":"V2"},{"name":"vCPUs","value":"2"}]}]'
            else
                echo '[{"name":"Standard_D4ads_v6","resourceType":"virtualMachines","family":"standardDADSv6Family","restrictions":[],"capabilities":[{"name":"HyperVGenerations","value":"V2"},{"name":"vCPUs","value":"4"}]}]'
            fi ;;
        vm\ list-usage\ *-o\ json*)
            jq -n --argjson free "${KATA_TEST_FREE_CORES:-100}" '[{name:{value:"cores"},currentValue:0,limit:$free},
                {name:{value:"standardDADSv6Family"},currentValue:0,limit:$free}]' ;;
        vm\ list-usage\ *) echo 'offline quota' ;;
        group\ exists\ *)
            if [[ "${KATA_TEST_FORBIDDEN:-}" == 1 ]]; then echo "ERROR: Forbidden" >&2; return 1; fi
            if [[ "${KATA_TEST_BLOCKED:-}" == 1 && " $* " == *" --subscription blocked-subscription "* ]]; then
                echo "ERROR: Forbidden" >&2; return 1
            fi
            echo "$KATA_TEST_EXISTS" ;;
        group\ show\ *)
            jq --arg owner "$KATA_TEST_OWNER" '{tags:{
                kataLabOwner: (if $owner == "owned" then .OwnershipToken else "foreign" end),
                "azd-env-name":.AzdEnvironment}}' "$KATA_TEST_ROOT/.lab/state.json" ;;
        feature\ show\ *) echo "${KATA_TEST_FEATURE:-Registered}" ;;
        feature\ register\ *|provider\ register\ *|aks\ get-credentials\ *|aks\ stop\ *|aks\ start\ *) ;;
        aks\ nodepool\ show\ *)
            echo '{"osSku":"AzureLinux","workloadRuntime":"KataVmIsolation","orchestratorVersion":"1.35.0","nodeImageVersion":"AKSAzureLinux-V3gen2-202611.13.0"}' ;;
        *) echo "Unexpected Azure command: $*" >&2; return 99 ;;
    esac
}
azd() {
    printf 'azd %s\n' "$*" >> "$KATA_TEST_LOG"
    case "$*" in
        --cwd\ *\ env\ set\ KATA_*|--cwd\ *\ env\ set\ AZURE_SUBSCRIPTION_ID\ *|--cwd\ *\ env\ set\ AZURE_LOCATION\ *|--cwd\ *\ up|--cwd\ *\ hooks\ run\ preprovision|--cwd\ *\ provision\ --preview|--cwd\ *\ down\ --environment\ offline-env) ;;
        *) echo "Unexpected azd command: $*" >&2; return 99 ;;
    esac
}
kubectl() {
    printf 'kubectl %s\n' "$*" >> "$KATA_TEST_LOG"
    [[ "$1" == --kubeconfig ]] || return 99
    shift 2
    local namespace='' pod payload
    if [[ "$1" == -n ]]; then namespace="$2"; shift 2; fi
    case "$*" in
        'get runtimeclasses -o json') echo '{"items":[{"metadata":{"name":"kata-vm-isolation-v2"}}]}' ;;
        'get runtimeclass kata-vm-isolation-v2 -o json') echo '{"overhead":{"podFixed":{"memory":"32Mi"}}}' ;;
        'get nodes -l kubernetes.azure.com/agentpool=kata -o json')
            echo '{"items":[{"metadata":{"name":"offline-node","labels":{"kubernetes.azure.com/kata-vm-isolation-v2":"true"}},"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}' ;;
        create\ --dry-run=client\ *)
            # Newer kubectl prints one object per manifest document; older versions print a List.
            if [[ "${KATA_TEST_DRYRUN:-}" == list ]]; then
                echo '{"items":[{"metadata":{"name":"normal"}},{"metadata":{"name":"guest-a"},"spec":{"runtimeClassName":"kata-vm-isolation-v2","nodeSelector":{"kubernetes.azure.com/agentpool":"kata"}}}]}'
            else
                printf '%s\n' '{' '  "metadata": {"name": "normal"}' '}' '{' '  "metadata": {"name": "guest-a"},' \
                    '  "spec": {"runtimeClassName": "kata-vm-isolation-v2", "nodeSelector": {"kubernetes.azure.com/agentpool": "kata"}}' '}'
            fi ;;
        'create -f -')
            payload="$(cat)"
            jq -e '.spec.runtimeClassName == "kata-vm-isolation-v2" and .spec.nodeSelector["kubernetes.io/hostname"] == "offline-node"' <<< "$payload" >/dev/null || return 99
            pod="$(jq -er .metadata.name <<< "$payload")"
            mkdir -p "$KATA_TEST_ROOT/pods/$pod" ;;
        wait\ --for=condition=Ready\ *) ;;
        delete\ pods\ -l\ *) ;;
        delete\ pod\ *) ;;
        apply\ -f\ *namespace.yaml|apply\ -f\ *network-policy.yaml|apply\ -f\ *template-init.yaml|apply\ -f\ *isolation.yaml) ;;
        rollout\ status\ daemonset/kata-lab-template-init\ *) ;;
        exec\ -i\ *)
            shift 2
            pod="$1"
            shift 2
            if [[ "$*" == "python -B -c "* ]]; then
                cat > "$KATA_TEST_ROOT/pods/$pod/scenarios.py"
            elif [[ "$*" == "python -B /workspace/scenarios.py --scenario "* ]]; then
                [[ "$pod" != "$KATA_TEST_FAIL" ]] || return 9
                shift 4
                python3 -B "$KATA_TEST_ROOT/pods/$pod/scenarios.py" --scenario "$1" \
                    --input - --workspace "$KATA_TEST_ROOT/pods/$pod"
            elif [[ "$*" == 'python -B -' ]]; then
                python3 -B - "$KATA_TEST_ROOT/pods/$pod"
            else
                echo "Unexpected exec: $*" >&2; return 99
            fi ;;
        exec\ scenario-*\ --\ cat\ /workspace/report.json|exec\ coding-task\ --\ cat\ /workspace/report.json)
            cat "$KATA_TEST_ROOT/pods/$2/report.json" ;;
        'exec normal -- uname -r') echo host-kernel ;;
        'exec guest-a -- uname -r') echo guest-kernel ;;
        'exec guest-a -- sh -ec echo session-a > /workspace/only-a')
            echo session-a > "$KATA_TEST_ROOT/only-a" ;;
        'exec guest-b -- sh -ec test ! -e /workspace/only-a') [[ -f "$KATA_TEST_ROOT/only-a" ]] ;;
        'get pods -o wide') ;;
        get\ node\ offline-node\ -o\ jsonpath=*) echo 'AKSAzureLinux-V3gen2-202611.13.0' ;;
        get\ pod\ bench-*\ -o\ json)
            ready='10:00:02'
            [[ "$*" != *bench-template-* ]] || ready='10:00:01'
            echo '{"metadata":{"creationTimestamp":"2026-12-04T10:00:00Z"},"spec":{"nodeName":"offline-node"},"status":{"conditions":[{"type":"Ready","status":"True","lastTransitionTime":"2026-12-04T'"$ready"'Z"}],"containerStatuses":[{"imageID":"sha256:offline"}]}}' ;;
        'get daemonsets -o json')
            if jq -e '.TemplateRequested == true' "$KATA_TEST_ROOT/.lab/state.json" >/dev/null; then
                echo '{"items":[{"metadata":{"name":"kata-lab-template-init"},"status":{"desiredNumberScheduled":1,"numberReady":1}}]}'
            else
                echo '{"items":[]}'
            fi ;;
        *) echo "Unexpected Kubernetes command in namespace $namespace: $*" >&2; return 99 ;;
    esac
}
export -f az azd kubectl
lab="$temporary_root/scripts/bash/lab.sh"
jq '.AllowUnrestrictedApiServer=true' "$temporary_root/lab.config.json" > "$temporary_root/lab.config.json.new"
mv -- "$temporary_root/lab.config.json.new" "$temporary_root/lab.config.json"
expect_failure() {
    local expected="$1"
    shift
    if "$@" > "$temporary_root/failure.log" 2>&1; then
        echo "Expected failure: $*" >&2; exit 1
    fi
    grep -q "$expected" "$temporary_root/failure.log" || { cat "$temporary_root/failure.log" >&2; exit 1; }
}

bash "$lab" deploy --dry-run
[[ ! -s "$KATA_TEST_LOG" && ! -f "$temporary_root/.lab/state.json" ]]
bash "$lab" preview
[[ "$(grep -c '^azd ' "$KATA_TEST_LOG")" == 2 ]]
sed -n '1p' "$KATA_TEST_LOG" | grep -q ' hooks run preprovision$'
sed -n '2p' "$KATA_TEST_LOG" | grep -q ' provision --preview$'
: > "$KATA_TEST_LOG"
bash "$lab" preflight
export KATA_TEST_CLI=2.79.0
expect_failure '2.80.0' bash "$lab" preflight
export KATA_TEST_CLI=2.80.0
unset AZURE_SUBSCRIPTION_ID AZURE_LOCATION
: > "$KATA_TEST_LOG"
expect_failure 'Operation not approved' bash "$lab" prepare-provision <<< 'n'
[[ ! -f "$temporary_root/.lab/state.json" ]]
if grep -Eq '^azd |^az feature register ' "$KATA_TEST_LOG"; then
    echo 'Declined bootstrap changed environment settings or registered a feature.' >&2; exit 1
fi
: > "$KATA_TEST_LOG"
KATA_TEST_DEFAULT_SUB=blocked-subscription KATA_TEST_BLOCKED=1 \
    expect_failure 'denies reading resource groups' bash "$lab" prepare-provision --yes
[[ ! -f "$temporary_root/.lab/state.json" ]]
if grep -Eq '^azd |^az feature register ' "$KATA_TEST_LOG"; then
    echo 'Inaccessible default subscription was saved or registered.' >&2; exit 1
fi
subscriptions_out="$(KATA_TEST_BLOCKED=1 bash "$lab" subscriptions --filter offline)"
grep -Eq 'Offline Lab +offline-subscription +True' <<< "$subscriptions_out"
grep -Eq 'Blocked Offline +blocked-subscription +False' <<< "$subscriptions_out"
expect_failure 'No enabled subscription name contains' bash "$lab" subscriptions --filter 'no such name'
KATA_TEST_MANY=1 expect_failure 'Narrow the list' bash "$lab" subscriptions
AZURE_SUBSCRIPTION_ID=offline-subscription AZURE_LOCATION=westus3 KATA_TEST_FORBIDDEN=1 \
    expect_failure 'Cannot read resource groups' bash "$lab" prepare-provision --yes
[[ ! -f "$temporary_root/.lab/state.json" ]]
if grep -q '^az feature register ' "$KATA_TEST_LOG"; then
    echo 'Inaccessible subscription registered a feature.' >&2; exit 1
fi
# doctor is read-only: it reports PASS/WARN/FAIL and never registers, creates, or deletes anything.
jq '.AllowUnrestrictedApiServer=false' "$temporary_root/lab.config.json" > "$temporary_root/lab.config.json.new"
mv -- "$temporary_root/lab.config.json.new" "$temporary_root/lab.config.json"
: > "$KATA_TEST_LOG"
expect_failure 'Doctor found blocking problems' bash "$lab" doctor
doctor_out="$(LAB_ALLOW_UNRESTRICTED_API_SERVER=1 KATA_TEST_FEATURE=NotRegistered bash "$lab" doctor)"
grep -q '^PASS vCPU quota' <<< "$doctor_out"
grep -q '6 needed' <<< "$doctor_out"
grep -q '^WARN preview feature' <<< "$doctor_out"
grep -q '^WARN api server access.*explicit opt-in' <<< "$doctor_out"
if grep -Eq '^az (feature register|provider register|group create)|^azd ' "$KATA_TEST_LOG"; then
    echo 'Doctor changed something.' >&2; exit 1
fi
LAB_ALLOW_UNRESTRICTED_API_SERVER=1 KATA_TEST_FREE_CORES=6 bash "$lab" doctor >/dev/null
LAB_ALLOW_UNRESTRICTED_API_SERVER=1 KATA_TEST_FREE_CORES=5 expect_failure 'Doctor found blocking problems' bash "$lab" doctor
KATA_TEST_CLI=2.79.0 expect_failure 'Doctor found blocking problems' bash "$lab" doctor
while IFS= read -r test_case; do
    ranges="$(jq -c '.ranges' <<< "$test_case")"
    unrestricted="$(jq -r '.allow_unrestricted' <<< "$test_case")"
    valid="$(jq -r '.valid' <<< "$test_case")"
    jq --argjson ranges "$ranges" --argjson unrestricted "$unrestricted" \
        '.ApiServerAuthorizedIpRanges=$ranges | .AllowUnrestrictedApiServer=$unrestricted' \
        "$temporary_root/lab.config.json" > "$temporary_root/lab.config.json.new"
    mv -- "$temporary_root/lab.config.json.new" "$temporary_root/lab.config.json"
    : > "$KATA_TEST_LOG"
    if [[ "$valid" == true ]]; then
        unset AZURE_SUBSCRIPTION_ID AZURE_LOCATION
        bash "$lab" prepare-provision --yes
        jq -e '.Subscription == "offline-subscription" and .Location == "eastus2"' \
            "$temporary_root/.lab/state.json" >/dev/null
        grep -q ' env set AZURE_SUBSCRIPTION_ID offline-subscription ' "$KATA_TEST_LOG"
        grep -q ' env set AZURE_LOCATION eastus2 ' "$KATA_TEST_LOG"
        grep -Fq "env set KATA_API_SERVER_AUTHORIZED_IP_RANGES $ranges" "$KATA_TEST_LOG"
        grep -Fq "env set KATA_ALLOW_UNRESTRICTED_API_SERVER $unrestricted" "$KATA_TEST_LOG"
        export AZURE_SUBSCRIPTION_ID=offline-subscription
        export AZURE_LOCATION=eastus2
        bash "$lab" finalize-cleanup
    else
        expected="$(jq -r '.expected_error' <<< "$test_case")"
        expect_failure "$expected" bash "$lab" prepare-provision --yes
        [[ ! -s "$KATA_TEST_LOG" && ! -f "$temporary_root/.lab/state.json" ]]
    fi
done < <(jq -c '.cases[]' "$temporary_root/demo/api-access-contract.json")
jq '.ApiServerAuthorizedIpRanges=["auto"]' "$temporary_root/lab.config.json" > "$temporary_root/lab.config.json.new"
mv -- "$temporary_root/lab.config.json.new" "$temporary_root/lab.config.json"
export AZURE_SUBSCRIPTION_ID=offline-subscription
export AZURE_LOCATION=eastus2
: > "$KATA_TEST_LOG"
curl() { printf '198.51.100.7\n'; }
export -f curl
bash "$lab" prepare-provision --yes
grep -Fq 'env set KATA_API_SERVER_AUTHORIZED_IP_RANGES ["198.51.100.7/32"]' "$KATA_TEST_LOG"
jq -e '.CreatedUtc | test("^[0-9]{4}-")' "$temporary_root/.lab/state.json" >/dev/null
curl() { printf 'not-an-ip\n'; }
export -f curl
expect_failure 'Could not detect' bash "$lab" prepare-provision --yes
unset -f curl
bash "$lab" finalize-cleanup
jq '.ApiServerAuthorizedIpRanges=["203.0.113.10/32"]' "$temporary_root/lab.config.json" > "$temporary_root/lab.config.json.new"
mv -- "$temporary_root/lab.config.json.new" "$temporary_root/lab.config.json"
unset AZURE_SUBSCRIPTION_ID
export AZURE_LOCATION=westus3
: > "$KATA_TEST_LOG"
bash "$lab" prepare-provision --yes
grep -Fq 'env set KATA_API_SERVER_AUTHORIZED_IP_RANGES ["203.0.113.10/32"]' "$KATA_TEST_LOG"
if grep -q ' env set AZURE_LOCATION ' "$KATA_TEST_LOG"; then
    echo 'Bootstrap overwrote an explicitly configured region.' >&2; exit 1
fi
export AZURE_SUBSCRIPTION_ID=offline-subscription
bash "$lab" finalize-cleanup
: > "$KATA_TEST_LOG"
bash "$lab" prepare-provision --yes
jq -e '.Location == "westus3" and .AzdEnvironment == "offline-env"' "$temporary_root/.lab/state.json" >/dev/null
[[ "$(grep -c ' env set KATA_' "$KATA_TEST_LOG")" == 8 ]]
grep -q ' env set KATA_SYSTEM_VM_SIZE Standard_D2ads_v6 ' "$KATA_TEST_LOG"
if grep -Eq '^az (aks create|aks nodepool add|group create)' "$KATA_TEST_LOG"; then
    echo 'Infrastructure was provisioned outside azd.' >&2; exit 1
fi
export KATA_TEST_EXISTS=true
owner="$(jq -r .OwnershipToken "$temporary_root/.lab/state.json")"
(
    unset AZURE_SUBSCRIPTION_ID AZURE_LOCATION
    bash "$lab" prepare-provision --yes
)
[[ "$(jq -r .OwnershipToken "$temporary_root/.lab/state.json")" == "$owner" ]]
export KATA_TEST_OWNER=foreign
expect_failure 'Ownership tags do not match' bash "$lab" guard-down --yes
export KATA_TEST_OWNER=owned
export AZURE_ENV_NAME=wrong-env
expect_failure 'environment does not match' bash "$lab" configure --yes
export AZURE_ENV_NAME=offline-env
bash "$lab" configure
bash "$lab" run-scenarios --yes
python3 - "$temporary_root" <<'PY'
import json
from pathlib import Path
import sys
root = Path(sys.argv[1])
reports = list((root / "results").glob("scenarios-*/*.json"))
assert len(reports) == 10, len(reports)
results = {json.loads(p.read_text())["scenario"]: json.loads(p.read_text())["result"]
           for p in reports if not p.name.endswith("-input.json")}
assert len(results) == 5
assert results["invoice-reconciliation"]["status_counts"]["settled"] == 1
assert results["change-validation"]["decision"] == "blocked"
assert len(list((root / "pods").iterdir())) == 5
PY
bash "$lab" run-scenarios --scenario sales-analysis --yes
export KATA_TEST_FAIL=scenario-invoice-reconciliation
: > "$KATA_TEST_LOG"
expect_failure 'exit 9' bash "$lab" run-scenarios --scenario invoice-reconciliation --yes
if grep -q 'delete pod scenario-invoice-reconciliation' "$KATA_TEST_LOG"; then
    echo 'Failed pod was deleted.' >&2; exit 1
fi
export KATA_TEST_FAIL=''
KATA_TEST_DRYRUN=list bash "$lab" verify --yes
bash "$lab" verify --yes
bash "$lab" run-demo --yes
jq -e '.before_exit_code == 1 and .after_exit_code == 0 and .tests == 2' "$temporary_root/results/coding-task.json" >/dev/null
bash "$lab" benchmark --mode cold --iterations 3 --yes
: > "$KATA_TEST_LOG"
expect_failure 'Operation not approved' bash "$lab" initialize-template <<< 'n'
if grep -q 'apply.*template-init.yaml' "$KATA_TEST_LOG" ||
   jq -e '.TemplateRequested == true' "$temporary_root/.lab/state.json" >/dev/null; then
    echo 'Declining the privileged template step changed host or lab state.' >&2; exit 1
fi
bash "$lab" initialize-template --yes
expect_failure 'use --mode template' bash "$lab" benchmark --mode cold --yes
bash "$lab" benchmark --mode template --iterations 3 --yes
python3 - "$temporary_root" <<'PY'
import csv
from pathlib import Path
import sys
root = Path(sys.argv[1])
for mode, expected in (("cold", 2), ("template", 1)):
    files = list((root / "results").glob(f"{mode}-*.csv"))
    assert len(files) == 1, files
    with files[0].open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 3, rows
    assert [int(r["Iteration"]) for r in rows] == [1, 2, 3]
    assert all(r["Mode"] == mode and float(r["Seconds"]) == expected for r in rows)
    assert all(float(r["ClientSeconds"]) >= 0 for r in rows), rows
PY

# Auto mode, golden results, one-command smoke test, comparison, and status.
auto_out="$(bash "$lab" benchmark --iterations 3 --yes)"
grep -q 'Mode auto selected: template' <<< "$auto_out"
scenario_out="$(bash "$lab" run-scenarios --check --yes)"
for name in invoice-reconciliation incident-triage sales-analysis ticket-routing change-validation; do
    grep -q "^PASS $name\$" <<< "$scenario_out"
done
cp -- "$temporary_root/demo/expected.json" "$temporary_root/expected.backup"
sed -i.bak 's/"decision": "blocked"/"decision": "approved"/' "$temporary_root/demo/expected.json"
expect_failure 'differ from demo/expected.json' bash "$lab" run-scenarios --scenario change-validation --check --yes
cp -- "$temporary_root/expected.backup" "$temporary_root/demo/expected.json"
grep -q '^PASS coding-task$' <<< "$(bash "$lab" run-demo --check --yes)"
jq '.TemplateRequested = false' "$temporary_root/.lab/state.json" > "$temporary_root/state.tmp"
mv -- "$temporary_root/state.tmp" "$temporary_root/.lab/state.json"
grep -q 'Mode auto selected: cold' <<< "$(bash "$lab" benchmark --iterations 3 --yes)"
smoke_out="$(bash "$lab" smoke --include-template --iterations 3 --yes)"
for pattern in '^isolation +PASS' '^scenario: invoice-reconciliation +PASS' '^coding demo +PASS' \
        '^template initialization +PASS' '^benchmark-template +PASS' \
        'Median change cold -> template \(API timestamps\): -50%' 'SMOKE PASSED'; do
    grep -Eq "$pattern" <<< "$smoke_out" || { echo "Smoke output is missing $pattern" >&2; echo "$smoke_out" >&2; exit 1; }
done
ls "$temporary_root"/results/smoke-*/summary.txt >/dev/null
smoke_out="$(bash "$lab" smoke --iterations 3 --yes)"
grep -q 'SMOKE PASSED' <<< "$smoke_out"
latest_summary="$(ls -d "$temporary_root"/results/smoke-* | sort | tail -n 1)/summary.json"
jq -e '.passed == true and (.steps | length) >= 8 and .steps[0].step == "isolation"' "$latest_summary" >/dev/null
bash "$lab" dashboard | grep -q 'Dashboard written to'
for pattern in 'PASSED' 'Invoice reconciliation' 'guest ≠ host'; do
    grep -q "$pattern" "$temporary_root/results/dashboard.html" || { echo "Dashboard is missing $pattern" >&2; exit 1; }
done
if grep -q "$(jq -r .OwnershipToken "$temporary_root/.lab/state.json")" "$temporary_root/results/dashboard.html"; then
    echo 'Dashboard leaked the ownership token.' >&2; exit 1
fi
for pattern in '^sandbox policy +PASS' '^security: workspace-size-bounded +INFO'; do
    grep -Eq "$pattern" <<< "$smoke_out" || { echo "Smoke output is missing $pattern" >&2; exit 1; }
done

# Live-experiment actions (shared Python module against its fake tools).
grep -q 'Sandbox policy: 9 of 9 enforced checks passed' <<< "$(bash "$lab" security --yes)"
grep -q 'enforced checks passed' <<< "$(LAB_ASSUME_YES=1 bash "$lab" security < /dev/null)"
expect_failure 'Operation not approved' bash "$lab" isolation-boundaries <<< 'n'
boundary_out="$(bash "$lab" isolation-boundaries --yes)"
[[ "$(grep -c '^PASS ' <<< "$boundary_out")" == 7 ]]
expect_failure 'Operation not approved' bash "$lab" blast-radius <<< 'n'
grep -q 'DEMONSTRATED' <<< "$(bash "$lab" blast-radius --yes)"
grep -q 'Requested 6 concurrent Kata v2 pods: 3 Ready, 3 not Ready' <<< "$(bash "$lab" concurrency --parallel 6 --yes)"
grep -Eq 'kata-v1 +RuntimeClass overhead 600 MiB; 350 MiB per idle pod' <<< "$(bash "$lab" memory --parallel 2 --yes)"
agent_out="$(bash "$lab" agent-loop --yes)"
grep -q 'PASS injected-ticket' <<< "$agent_out"
grep -q 'not an LLM' <<< "$agent_out"
grep -q 'Would run agent-loop' <<< "$(bash "$lab" agent-loop --provider foundry --dry-run)"
cold_before="$(find "$temporary_root/results" -name 'cold-*-00.csv' | wc -l)"
grep -q 'Fresh pool 1/1' <<< "$(bash "$lab" cold-repeat --iterations 3 --yes)"
[[ "$(find "$temporary_root/results" -name 'cold-*-00.csv' | wc -l)" -eq $((cold_before + 1)) ]]
expect_failure 'Operation not approved' bash "$lab" cold-repeat <<< 'n'
grep -q 'Completed 3 same-node cold/template pairs' <<< "$(bash "$lab" paired-benchmark --repeats 3 --iterations 3 --yes)"
jq -se 'any(.[]; .image_cache == "warm")' "$temporary_root"/results/paired-benchmark-*.json > /dev/null
grep -q 'Completed 1 same-node cold/template pairs' <<< "$(bash "$lab" paired-benchmark --repeats 1 --iterations 3 --cold-image --yes)"
jq -se 'any(.[]; .image_cache == "cold")' "$temporary_root"/results/paired-benchmark-*.json > /dev/null
: > "$KATA_TEST_LOG"
expect_failure 'parallel must be 0..3' bash "$lab" performance-study --parallel 4 --yes
for invalid_seed in -1 2147483648 invalid 99999999999999999999999999; do
    expect_failure 'Seed must be 0..2147483647' bash "$lab" performance-study --seed "$invalid_seed" --yes
done
[[ ! -s "$KATA_TEST_LOG" ]]
bash "$lab" performance-study --dry-run --seed 2147483647
[[ ! -s "$KATA_TEST_LOG" ]]
expect_failure 'Operation not approved' bash "$lab" performance-study <<< 'n'
grep -q '8 fresh billable pools per image per repeat' "$temporary_root/failure.log"
grep -q 'image-reference eviction only, not layer purging; no shared-cache deletions' "$temporary_root/failure.log"
if grep -q '^kubectl .* delete ' "$KATA_TEST_LOG"; then
    echo 'Performance study deleted sessions without approval.' >&2; exit 1
fi
KATA_TEST_OWNER=foreign expect_failure 'Ownership tags do not match' bash "$lab" performance-study --yes
grep -q '8 fresh billable pools per image per repeat' <<< "$(bash "$lab" performance-study --iterations 3 --yes)"
jq -se 'any(.[]; .seed == 0 and .planned_pools == 8 and any(.summary[]; .parallel == 3))' \
    "$temporary_root"/results/performance-study-*.json > /dev/null
study_images="python:3.12-slim@sha256:$(printf 'a%.0s' {1..64}),python:3.13-slim@sha256:$(printf 'b%.0s' {1..64})"
bash "$lab" performance-study --iterations 3 --repeats 2 --parallel 1 --seed 2147483647 --images "$study_images" --yes
jq -se 'any(.[]; .seed == 2147483647 and .planned_pools == 32 and
    ([.trials[].image] | unique | length) == 2 and all(.summary[]; .parallel == 1))' \
    "$temporary_root"/results/performance-study-*.json > /dev/null
grep -q 'PASS memory-exhaustion' <<< "$(bash "$lab" failure-recovery --recovery safe --yes)"
grep -q 'PASS node-replacement' <<< "$(bash "$lab" failure-recovery --recovery node --yes)"
expect_failure 'Operation not approved' bash "$lab" paired-benchmark <<< 'n'
expect_failure 'Operation not approved' bash "$lab" failure-recovery --recovery node <<< 'n'
capacity_out="$(bash "$lab" capacity --regions 'eastus2,nowhere')"
grep -Eq 'eastus2 +yes' <<< "$capacity_out"
grep -q 'VM size not offered' <<< "$capacity_out"
: > "$KATA_TEST_LOG"
bash "$lab" stop --yes
bash "$lab" start --yes
grep -q '^az aks stop ' "$KATA_TEST_LOG"
grep -q '^az aks start ' "$KATA_TEST_LOG"
: > "$KATA_TEST_LOG"
expect_failure 'Operation not approved' bash "$lab" stop <<< 'n'
if grep -q '^az aks stop ' "$KATA_TEST_LOG"; then echo 'Stop ran without approval.' >&2; exit 1; fi
export KATA_TEST_FAIL=scenario-invoice-reconciliation
expect_failure 'SMOKE FAILED' bash "$lab" smoke --iterations 3 --yes
export KATA_TEST_FAIL=''
: > "$KATA_TEST_LOG"
bash "$lab" smoke --dry-run
[[ ! -s "$KATA_TEST_LOG" ]]
compare_out="$(bash "$lab" compare)"
grep -q 'Client-observed medians not compared' <<< "$compare_out"
grep -q 'fewer than 20 samples' <<< "$compare_out"
grep -q 'No local kubeconfig' <<< "$(bash "$lab" status)"
: > "$temporary_root/.lab/kubeconfig"
status_out="$(bash "$lab" status)"
for pattern in 'Cluster: Succeeded' 'VM template: initialized' 'Billing:' 'Latest results:'; do
    grep -q "$pattern" <<< "$status_out" || { echo "Status is missing $pattern" >&2; exit 1; }
done
grep -q 'still running' <<< "$(LAB_MAX_HOURS=0 bash "$lab" status)" || { echo 'Status must warn about an old running lab.' >&2; exit 1; }
if grep -q 'still running' <<< "$status_out"; then echo 'Status warned about a fresh lab.' >&2; exit 1; fi
grep -q 'no lab resources are billing' <<< "$(KATA_TEST_EXISTS=false bash "$lab" status)"
jq '.TemplateRequested = true' "$temporary_root/.lab/state.json" > "$temporary_root/state.tmp"
mv -- "$temporary_root/state.tmp" "$temporary_root/.lab/state.json"
bash "$lab" guard-down --yes
expect_failure 'retaining recovery state' bash "$lab" finalize-cleanup
[[ -f "$temporary_root/.lab/state.json" ]]
bash "$lab" cleanup --yes
export KATA_TEST_EXISTS=false
bash "$lab" finalize-cleanup
[[ ! -f "$temporary_root/.lab/state.json" ]]
export KATA_RESOURCE_GROUP=rg-offline-unique-run KATA_CLUSTER_NAME=aks-offline-unique-run
bash "$lab" prepare-provision --yes
jq -e '.ResourceGroup == "rg-offline-unique-run" and .ClusterName == "aks-offline-unique-run"' \
    "$temporary_root/.lab/state.json" >/dev/null
expect_failure 'differs from the recorded deployment' env KATA_RESOURCE_GROUP=rg-another-run bash "$lab" guard-down --yes
bash "$lab" finalize-cleanup
echo 'Bash offline lifecycle, five workflows, coding demo, isolation commands, benchmark CSVs, safeguards, and failure retention passed.'
