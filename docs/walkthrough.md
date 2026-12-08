# aks-kata-lab: five practical Kata v2 isolation katas on AKS

[English landing page](../README.md) | [Guia em português](walkthrough.pt-BR.md)

This guide preserves the detailed walkthrough and the **2026-12-04 reference run**.
Run all commands from the repository root, not from `docs/`.
New ownership-aware cleanup and unique CI resources, paired cold/template runs with
application-ready timings, separate model correctness/refusal/containment evaluation,
and opt-in failure-recovery exercises are documented in [experiments](experiments.md)
and [live CI](live-ci.md) as those changes land. They have no new live-verification
claim here; the historical timings below measure Pod Ready, not application readiness.

[![Offline tests](https://github.com/seilorjunior/aks-kata-lab/actions/workflows/offline-tests.yml/badge.svg)](https://github.com/seilorjunior/aks-kata-lab/actions/workflows/offline-tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](../LICENSE)

A disposable, Azure Developer CLI (`azd`) lab for [Agents on AKS, part I](https://blog.aks.azure.com/2026/11/30/kata-v2), with PowerShell and native Bash exercises.
Kata v2 is a **public preview**, not a production recommendation.

> **Independent community project.** This is not an official Microsoft product and is not affiliated with or endorsed by Microsoft. It links to, and does not copy, the article above. It creates billable Azure resources in *your* subscription; you are responsible for the cost and for cleaning up (`azd down`). It is provided as is, under the [MIT license](../LICENSE).

## Status and limitations (please read)

| Area | State |
| --- | --- |
| Real Azure run | Run end to end on **one** AKS cluster (`eastus2`, Kubernetes 1.37, node image `202611.13.0`): deployment, isolation check, all five workloads, coding demo, benchmarks, security checks, blast radius, density, memory, repeated cold starts, capacity, agent loop, status, subscriptions, and dashboard. |
| Bash scripts | The full Bash `smoke` passed against that **real cluster**, but from **Git Bash on Windows** (with a temporary `jq.exe` and a `python3` shim, and `MSYS2_ARG_CONV_EXCL=/workspace`). It found and fixed one real bug (CRLF from a Windows `jq`). Native Linux and macOS runs are covered only by mocks (Ubuntu under WSL and GitHub Actions). |
| CI | A GitHub Actions workflow runs the offline suites (Python, PowerShell, Bash, Bicep build) on Windows and Ubuntu; the first run passed. These suites use mocks and contact no Azure resource. See the badge above for the current state. |
| Benchmark | One node, one region, image-cache-warm, sequential, API timestamps with ~1 s resolution. **Two fresh cold pools gave medians of 1.0 s and 2.0 s, and the template run 1.0 s, so a template speed-up is not distinguishable from pool-to-pool variation in this data.** The article's 42% and 29% figures are workload-specific, not reproduced here. |
| Isolation | Different kernels and private workspaces are **demonstrated**, not proven against kernel or hypervisor exploits. A privileged normal pod could read the host's disk partitions; a privileged Kata pod could not (see [experiments](experiments.md)). |
| Workloads | Deterministic Python tools on synthetic data. **No LLM, no live integrations.** The optional [agent loop](experiments.md#agent-in-the-loop) runs generated code in a microVM using a scripted stub (not an LLM) or your own endpoint (untested against a real model). |
| Preview | Kata v2 needs a registered preview feature, Kubernetes 1.34+, a recent Azure Linux node image, and a nested-virtualization-capable VM size. Availability varies by region and quota. |

Use a **dedicated, non-production subscription**. The template step runs a privileged DaemonSet as node root; see [SECURITY.md](../SECURITY.md).

## What you will demonstrate

1. A normal Linux container and a Kata v2 pod use different kernels on the same node.
2. Two Kata sessions have separate in-memory workspaces.
3. A deterministic coding tool writes faulty code, runs two failing tests, repairs it, and reruns successfully inside a microVM.
4. Sequential pod startup before and after initializing a per-node VM template.
5. Five practical business/operations workflows, each executed in a fresh Kata v2 pod with exported input and result evidence.

The coding exercise **simulates an agent's tool execution**; it is not an LLM agent. No model deployment, API key, GPU, external repository, or dependency download is needed inside the sandbox. Agent Sandbox, Pod Snapshot, and session restoration belong to later exercises and are deliberately excluded.

**Different from the article:** instead of stopping at a hosted coding-agent example or startup measurements, this lab implements five working tool workloads: finance reconciliation, incident triage, sales analysis, support routing, and configuration review. They actually process inputs and produce decisions/evidence, but use **synthetic fixtures and deterministic Python, not live integrations or an autonomous AI model**. Kata supplies the execution boundary; the processing algorithms also run locally.

### Example catalogue

- [Invoice reconciliation](#example-1-invoice-reconciliation): partial payments, outstanding balances, and payment exceptions.
- [Incident triage](#example-2-incident-triage): service error rates, latency, and request-level evidence.
- [Sales analysis](#example-3-sales-analysis): revenue movements, cancelled orders, and missing baselines.
- [Support-ticket routing](#example-4-support-ticket-routing): explainable queue/priority suggestions.
- [Configuration-change validation](#example-5-configuration-change-validation): block a noncompliant proposal without applying it.
- [Coding warm-up](#optional-original-coding-warm-up): demonstrate a failing-test/repair cycle.
- [Kernel/workspace isolation](#3-check-isolation) and [cold/template startup measurements](#5-capture-the-cold-baseline-first).
- [One-command smoke test](#quick-test-one-command): isolation, all five workflows with built-in expected results, the coding demo, and a benchmark, ending in one PASS/FAIL table.

## Architecture and decisions

![Architecture of the Kata v2 lab: workstation, Azure subscription, resource group, AKS control plane, system and Kata pools, sandbox namespace, microVMs, template DaemonSet, and lifecycle](architecture.svg)

The diagram source is [docs/architecture.svg](architecture.svg) (plain SVG, editable by hand); the dashboard embeds the same drawing. Text version:

```text
Your terminal (azd + Bicep, Azure CLI hooks + kubectl)
  |
  +-- Dedicated resource group
       +-- AKS Base SKU / Free tier, Azure CNI Overlay + Cilium
            +-- system pool: 1 Azure Linux node
            +-- kata pool:   1 Azure Linux node, KataVmIsolation
                 +-- normal container (host kernel, comparison only)
                 +-- Kata v2 microVM -> session A
                 +-- Kata v2 microVM -> session B
```

Default VM size: `Standard_D4ads_v6` for both nodes (8 regional/family vCPUs total). The Kata pool has a dedicated `NoSchedule` taint. Only matching lab pods and the explicitly opted-in initializer tolerate it.

**Day 0:** AKS Base SKU with manually managed pools, not Automatic/NAP, because v2 does not support NAP. Azure CNI Overlay conserves VNet addresses; Cilium enforces the lab's deny-all ingress/egress policy. The API endpoint remains public. Provisioning requires IPv4 CIDRs in `ApiServerAuthorizedIpRanges` unless you explicitly set `AllowUnrestrictedApiServer` to `true` (or `LAB_ALLOW_UNRESTRICTED_API_SERVER=1` for one run). Do not use sensitive data; the allowlist is not a production security boundary.

**Lab-only tradeoffs:** one node per pool, no availability-zone/SLA guarantee, and no paid observability add-ons. This minimizes the footprint but is not an HA or production blueprint. Cluster access uses the lab's generated kubeconfig (including sensitive credentials); it does not overwrite your default kubeconfig. Entra-only cluster access is not configured. OIDC and workload identity are enabled for future extensions, but this exercise uses neither Azure credentials nor service-account tokens inside pods.

**Day 1:** namespace policy, non-root/read-only workload containers, bounded memory-backed workspaces, template initialization, and measurement. The initializer is a deliberate exception: it runs privileged as host root in `kube-system`, only on the dedicated pool. Review it before granting approval. Kata alone does not provide application authorization, approvals, audit policy, or safe unrestricted execution.

## Prerequisites

- [Azure Developer CLI (`azd`)](https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd), Azure CLI **2.80.0+**, and `kubectl`.
- Windows: PowerShell 7.2+. Linux/macOS/WSL: Bash 3.2+, `jq` 1.6+, and Python 3.10+; PowerShell is not required for the Bash flow.
- Both `azd auth login` and `az login`: Bicep provisioning uses azd authentication; preview registration and Kubernetes setup hooks use Azure CLI authentication.
- A `kubectl` version within one minor version of the selected API server.
- A non-production Azure subscription where you can register preview features/providers, create AKS and managed identities, and delete the lab resource group.
- Kubernetes **1.34+**. An empty version setting selects the newest non-preview version returned for the region.
- New Azure Linux Kata node pool created **after** `KataVMIsolationV2Preview` registration.
- Azure Linux node image **202611.13.0+**, available in the chosen region.
- An AMD64, generation-2 VM SKU supporting **nested virtualization**; the default is the example in Microsoft Learn. No Arm64, FIPS, Trusted Launch, or NAP.
- Sufficient regional and VM-family quota for two nodes, plus surge headroom for future upgrades.
- Host connectivity to Azure/Kubernetes APIs and node access to image registries. Node image pulls occur outside the sandbox network policy.

Review the [current setup guide](https://learn.microsoft.com/azure/aks/use-pod-sandboxing?pivots=kata-vm-isolation-v2-preview), [runtime limitations](https://learn.microsoft.com/azure/aks/considerations-pod-sandboxing), and [regional image rollout](https://releases.aks.azure.com/AzureLinux) before deploying. Requirements were checked against these sources on December 4, 2026.

## 1. Configure and preflight

From this directory:

```powershell
az login
azd auth login
az account list -o table
# If needed: az account set --subscription '<your selected subscription name>'
.\scripts\ps1\lab.ps1 -Action Preflight
```

For Bash:

```bash
az login
azd auth login
az account list -o table
bash scripts/bash/lab.sh preflight
```

Edit the shared [lab.config.json](../lab.config.json) to choose unused resource-group/cluster names, VM size, and optionally a Kubernetes version (empty means newest stable >=1.34). Set `ApiServerAuthorizedIpRanges` to your public IPv4 network CIDRs, for example `["203.0.113.10/32"]` for one current public IP. The default empty list is rejected (`PrepareProvision` fails and `Doctor` reports `FAIL`) unless you explicitly set `AllowUnrestrictedApiServer` to `true`; for a one-off run, `LAB_ALLOW_UNRESTRICTED_API_SERVER=1` is an explicit opt-in. The entry `"auto"` is replaced at provisioning time with this machine's public IPv4 `/32`, requested from `https://api.ipify.org` (override with `LAB_PUBLIC_IP_URL`); it needs internet access and discloses your address to that service, so it is never the default. Use network addresses (not arbitrary host addresses for wider CIDRs), and include every client egress IP that needs access or `kubectl` will be blocked. Update the list if your public IP changes, then rerun `azd provision` to apply it. The scripts reject malformed ranges and `0.0.0.0/0`. Both shells use this same JSON configuration and `.lab/state.json` schema. The location there is only for standalone `Preflight`; **the selected azd environment's `AZURE_LOCATION` controls provisioning**. `eastus2` is only a starting value, **not a guarantee of rollout or capacity**. Keep the namespace and Kata pool names unchanged unless updating manifests too.

### Script layout and Bash equivalents

```text
scripts/
  ps1/
    lab.ps1
    test-offline.ps1
  bash/
    lab.sh
    test-offline.sh
```

PowerShell scripts are in [scripts/ps1](../scripts/ps1); native Bash scripts are in [scripts/bash](../scripts/bash). The previous root-level PowerShell script and PSD1 configuration have been replaced by this layout and the shared JSON configuration. Run commands from the project root:

| Exercise | PowerShell | Bash |
| --- | --- | --- |
| **Doctor** (read-only checks with PASS/WARN/FAIL) | `.\scripts\ps1\lab.ps1 -Action Doctor` | `bash scripts/bash/lab.sh doctor` |
| Preflight | `.\scripts\ps1\lab.ps1 -Action Preflight` | `bash scripts/bash/lab.sh preflight` |
| **One-command test** | `.\scripts\ps1\lab.ps1 -Action Smoke` | `bash scripts/bash/lab.sh smoke` |
| Lab status and billing reminder | `.\scripts\ps1\lab.ps1 -Action Status` | `bash scripts/bash/lab.sh status` |
| Find a usable subscription | `.\scripts\ps1\lab.ps1 -Action Subscriptions -Filter <text>` | `bash scripts/bash/lab.sh subscriptions --filter <text>` |
| Kernel/workspace check | `.\scripts\ps1\lab.ps1 -Action Verify` | `bash scripts/bash/lab.sh verify` |
| Five workflows | `.\scripts\ps1\lab.ps1 -Action RunScenarios` | `bash scripts/bash/lab.sh run-scenarios` |
| Five workflows + expected-result check | `.\scripts\ps1\lab.ps1 -Action RunScenarios -Check` | `bash scripts/bash/lab.sh run-scenarios --check` |
| One workflow | `.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario sales-analysis` | `bash scripts/bash/lab.sh run-scenarios --scenario sales-analysis` |
| Coding warm-up | `.\scripts\ps1\lab.ps1 -Action RunDemo` | `bash scripts/bash/lab.sh run-demo` |
| Benchmark (auto: cold before a template, template after) | `.\scripts\ps1\lab.ps1 -Action Benchmark` | `bash scripts/bash/lab.sh benchmark` |
| Cold measurement (explicit) | `.\scripts\ps1\lab.ps1 -Action Benchmark -Mode cold -Iterations 30` | `bash scripts/bash/lab.sh benchmark --mode cold --iterations 30` |
| Host template | `.\scripts\ps1\lab.ps1 -Action InitializeTemplate` | `bash scripts/bash/lab.sh initialize-template` |
| Template measurement (explicit) | `.\scripts\ps1\lab.ps1 -Action Benchmark -Mode template -Iterations 30` | `bash scripts/bash/lab.sh benchmark --mode template --iterations 30` |
| Compare latest cold and template runs | `.\scripts\ps1\lab.ps1 -Action Compare` | `bash scripts/bash/lab.sh compare` |
| **HTML dashboard from the latest results** | `.\scripts\ps1\lab.ps1 -Action Dashboard` | `bash scripts/bash/lab.sh dashboard` |
| Sandbox-policy checks (egress, token, root fs, ingress, ...) | `.\scripts\ps1\lab.ps1 -Action Security` | `bash scripts/bash/lab.sh security` |
| Pod boundary comparison (opt-in) | `.\scripts\ps1\lab.ps1 -Action IsolationBoundaries` | `bash scripts/bash/lab.sh isolation-boundaries` |
| Blast radius: privileged normal pod vs privileged Kata pod | `.\scripts\ps1\lab.ps1 -Action BlastRadius` | `bash scripts/bash/lab.sh blast-radius` |
| Density and concurrency | `.\scripts\ps1\lab.ps1 -Action Concurrency -Parallel 6` | `bash scripts/bash/lab.sh concurrency --parallel 6` |
| Memory per idle pod: runc vs Kata v1 vs v2 | `.\scripts\ps1\lab.ps1 -Action Memory` | `bash scripts/bash/lab.sh memory` |
| Repeated cold starts on fresh temporary pools | `.\scripts\ps1\lab.ps1 -Action ColdRepeat -Repeats 2 -Iterations 15` | `bash scripts/bash/lab.sh cold-repeat --repeats 2 --iterations 15` |
| Paired cold/template benchmark (billable pools + privileged template) | `.\scripts\ps1\lab.ps1 -Action PairedBenchmark -Repeats 3 -Iterations 30` | `bash scripts/bash/lab.sh paired-benchmark --repeats 3 --iterations 30` |
| Bounded pod failure recovery (opt-in) | `.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery safe` | `bash scripts/bash/lab.sh failure-recovery --recovery safe` |
| Temporary node-pool recovery (opt-in, billable) | `.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery node` | `bash scripts/bash/lab.sh failure-recovery --recovery node` |
| Region capacity, quota and price | `.\scripts\ps1\lab.ps1 -Action Capacity -Regions eastus2,westus3` | `bash scripts/bash/lab.sh capacity --regions eastus2,westus3` |
| Agent in the loop (scripted stub, or your model) | `.\scripts\ps1\lab.ps1 -Action AgentLoop` | `bash scripts/bash/lab.sh agent-loop` |
| Stop / start the cluster | `.\scripts\ps1\lab.ps1 -Action Stop` / `Start` | `bash scripts/bash/lab.sh stop` / `start` |
| Offline checks | `.\scripts\ps1\test-offline.ps1` | `bash scripts/bash/test-offline.sh` |

Common options:

| Purpose | PowerShell | Bash |
| --- | --- | --- |
| Approve this script's prompts | `-Yes` (or `-Confirm:$false`) | `--yes` |
| Compare results with [demo/expected.json](../demo/expected.json) | `-Check` | `--check` |
| Smoke test also runs the privileged template step | `-IncludeTemplate` | `--include-template` |
| Narrow the subscription list | `-Filter <text>` | `--filter <text>` |
| Sample size (3-100, default 30) | `-Iterations N` | `--iterations N` |
| Benchmark mode (default `auto`) | `-Mode auto\|cold\|template` | `--mode auto\|cold\|template` |
| Concurrent pods / pods per runtime (`Concurrency`, `Memory`) | `-Parallel N` | `--parallel N` |
| Fresh pools to measure (`ColdRepeat`, 1-5) | `-Repeats N` | `--repeats N` |
| Failure-recovery mode (`safe` or `node`) | `-Recovery safe\|node` | `--recovery safe\|node` |
| Regions to check (`Capacity`) | `-Regions a,b,c` | `--regions a,b,c` |
| Model provider (`AgentLoop`) | `-Provider stub\|openai\|foundry` | `--provider stub\|openai\|foundry` |
| Approve everything in unattended CI only | `$env:LAB_ASSUME_YES='1'` | `LAB_ASSUME_YES=1` |

Provisioning and deletion are `azd up` and `azd down` in either shell. azd automatically uses PowerShell hooks on Windows and Bash hooks on POSIX. WSL is a Linux environment: install/authenticate the Linux CLI tools there; do not mix Windows and WSL tools, kubeconfigs, or concurrent sessions against a workspace.

Bash prompts before mutating exercises; `--yes` explicitly approves that script's prompts (azd may still ask separately). PowerShell prompts too; `-Yes` approves everything the script asks, including the privileged template step when you request it explicitly. `--dry-run` prints an action without invoking external tools or reading deployment state; it is not a cloud readiness check. Preprovision/deletion guard hooks fail closed if called with `--dry-run`, preventing the parent azd operation from continuing. Prefer inspecting infrastructure files rather than treating an azd preview as read-only.

For example, after authentication and `azd up` on Linux/macOS:

```bash
bash scripts/bash/lab.sh smoke
bash scripts/bash/lab.sh smoke --include-template   # also initializes the template and compares startup
azd down
```

`Doctor` extends this with a PASS/WARN/FAIL report (tools, CLI, Kubernetes, VM size, regional/family vCPU quota against the 2 nodes, preview registration, API exposure) and exits non-zero on any FAIL. `Status` also warns when a running cluster is older than `LAB_MAX_HOURS` (default 8) so a forgotten lab does not keep billing. Preflight is read-only: it checks CLI version, authentication, regional Kubernetes versions, and SKU generation/region restrictions, then displays feature state and quota usage. It does not reserve capacity, prove nested virtualization for arbitrary replacement SKUs, or guarantee the region's Kata image. Deployment performs explicit runtime/image/managed-label checks after pool creation and fails if the prerequisites are not met; created resources remain billable until cleanup.

## 2. Deploy (costs money)

```powershell
azd env new kata-lab
# Select the intended subscription in Azure CLI before copying its ID to azd:
az account list -o table
# If needed: az account set --subscription '<your selected subscription name>'
$subscriptionId = az account show --query id -o tsv
if ($LASTEXITCODE -ne 0) { throw 'Select an Azure CLI subscription before continuing.' }
azd env set AZURE_SUBSCRIPTION_ID $subscriptionId
azd env set AZURE_LOCATION eastus2
azd up
```

For Bash:

```bash
azd env new kata-lab
az account list -o table
# If needed: az account set --subscription '<your selected subscription name>'
subscription_id="$(az account show --query id -o tsv)" || exit 1
azd env set AZURE_SUBSCRIPTION_ID "$subscription_id"
azd env set AZURE_LOCATION eastus2
azd up
```

**Set the context before provisioning.** On azd 1.35.1, the preprovision hook can run before azd's normal subscription/location prompts. Logging in with `azd auth login` does not select a deployment subscription.

If either setting is missing, the hook now proposes the current Azure CLI subscription and the region from [lab.config.json](../lab.config.json), and asks for approval before saving the missing values with `azd env set`. Existing values are not overwritten. For an existing lab, missing values are proposed from its recorded state, and conflicting values or a different environment are rejected. Decline the proposal to choose a different context explicitly. Noninteractive runs should set both values in advance rather than relying on prompts.

If you already created an environment (for example `aks-kata`), **do not create another one**. Resume it:

```powershell
azd env select aks-kata
$subscriptionId = az account show --query id -o tsv
if ($LASTEXITCODE -ne 0) { throw 'Run az login and select the intended subscription.' }
azd env set AZURE_SUBSCRIPTION_ID $subscriptionId
azd env set AZURE_LOCATION eastus2
azd provision
```

Use your intended region instead of `eastus2` if needed. The missing-context exception occurs before this lab registers features or creates Azure resources; no cleanup or environment deletion is required for that error. Use `azd auth login`, not the removed `azd login` command. Upgrading azd may be useful but is not required for this fix.

**`Forbidden` when checking the resource group.** The hook no longer proposes a subscription unless it can read resource groups there, but an explicitly saved `AZURE_SUBSCRIPTION_ID` can still be unusable. Pick a subscription where you can create resource groups and update the environment. `Subscriptions` checks read access for you (narrow the list with `-Filter`; it refuses to probe more than 20 at once):

```powershell
.\scripts\ps1\lab.ps1 -Action Subscriptions -Filter 'dev'
azd env set AZURE_SUBSCRIPTION_ID '<subscription id you can deploy to>' --environment aks-kata
azd provision
```

```bash
bash scripts/bash/lab.sh subscriptions --filter 'dev'
```

Being able to read resource groups is necessary but not sufficient: creating the lab also needs rights to create resources, quota, and the Kata preview. If no local lab state exists yet, the subscription change is safe. If `.lab\state.json` already exists for a different subscription, the hook rejects the mismatch; clean up the earlier lab first.

Approve only after reviewing cost and subscription context. [azure.yaml](../azure.yaml) uses [Bicep infrastructure](../infra/main.bicep) and four lifecycle hooks:

| Hook | Behavior |
| --- | --- |
| `preprovision` | Resolve missing subscription/location with approval, check versions/SKU, refuse an unowned group, persist recovery state, set Bicep parameters, register preview and wait, refresh provider. |
| `postprovision` | Write the dedicated kubeconfig, validate Kata v2 image/runtime/label, apply namespace and network policy. |
| `predown` | Check the selected environment and ownership tags, request deletion approval. |
| `postdown` | Verify the resource group is gone before removing local credentials/state. |

`azd up` provisions the resource group, AKS system pool, and Kata user pool through ARM/Bicep. No application service is built or published: this is an infrastructure-only lab, so `services` is deliberately omitted. `azd provision` can also be used and runs the same provisioning hooks. Template initialization and benchmarks remain manual to preserve the cold baseline.

The preprovision hook requests confirmation for subscription-wide registration and costs; the template initializer has its own later approval. Hooks fail rather than continuing if approval is declined. Registration and provisioning can take many minutes.

Use **one azd environment per workspace**. Resource names are explicitly configured, not generated per environment. Do not select another environment against this lab, share its environment name with unrelated deployments, bypass lifecycle hooks, or place unrelated resources in its group.

The `.\scripts\ps1\lab.ps1 -Action Deploy` and `bash scripts/bash/lab.sh deploy` commands wrap `azd up`. PowerShell `-WhatIf` and Bash `--dry-run` only display the action and do not run azd or hooks. `azd provision --preview` is an ARM preview but **can still execute the mutating preprovision hook** (including subscription feature registration and local state changes); it is not a read-only substitute.

The Free tier does **not** make nodes, disks, load balancer, public IP, or outbound traffic free. Charges continue while the lab is idle. No price estimate is embedded because prices and region availability vary.

azd environment data is kept under ignored `.azure`; recovery state and sensitive kubeconfig are kept under ignored `.lab`. Do not share or commit either directory. Azure CLI hooks and later exercises use the recorded subscription, not whichever subscription becomes your default.

If provisioning fails, retain both directories. Correct the cause and rerun `azd provision`, or use `azd down` to clean up. Reprovisioning accepts only the same environment and matching ownership tags; it preserves the template/cold-baseline safeguard. If only postprovision configuration failed, `azd hooks run postprovision` retries it without redeploying infrastructure.

Existing deployments made by the original Azure CLI-only version must be cleaned up using that original version before switching to this azd flow; do not adopt them into an azd environment.

## Quick test (one command)

After deployment, run everything that does not change the host:

```powershell
.\scripts\ps1\lab.ps1 -Action Smoke
```

```bash
bash scripts/bash/lab.sh smoke
```

`Smoke` asks once, then runs `Verify`, all five workflows with `-Check`, the coding demo, the **sandbox-policy checks**, and a benchmark (`auto`: cold before a template exists, template afterwards). Each step's raw output goes to `results/smoke-<timestamp>/<step>.log`, and the console shows one table, for example:

```text
Step                             Result Detail
isolation                        PASS   Same node: ...; host kernel: ...mshv2...; guest kernel: ...mshv1...
scenario: invoice-reconciliation PASS   matches demo\expected.json
...
coding demo                      PASS   two failures, then two passes
sandbox policy                   PASS   9 of 9 enforced checks passed; 1 informational finding (not a gate)
security: workspace-size-bounded INFO   wrote 160 MiB past the 128 MiB sizeLimit without error
benchmark                        PASS   mode=template samples=30 median=1.00 p95=2.00 client_median=2.34
```

It ends with `SMOKE PASSED`, or fails with `SMOKE FAILED` and a non-zero exit code if any row is `FAIL`. Smoke never initializes the privileged template unless you add `-IncludeTemplate` / `--include-template`; with it, a fresh lab gets the full cold baseline → template → comparison sequence in one run. Use `-Iterations 10` / `--iterations 10` for a shorter run.

The expected values live in [demo/expected.json](../demo/expected.json) and describe the **default** fixtures; if you edit [demo/fixtures.json](../demo/fixtures.json) for experiments, run without `-Check`. The tests keep the file in sync with the real code. `Status` shows cluster, node pools, template state, pods, latest results, and a billing reminder at any time; `Compare` prints the latest cold and template runs side by side with caveats.

### Dashboard

```powershell
.\scripts\ps1\lab.ps1 -Action Dashboard
```

```bash
bash scripts/bash/lab.sh dashboard
```

This writes `results/dashboard.html`, one self-contained page (no scripts, no network requests, safe to open offline or attach to a ticket) built from the **latest** local results: the smoke verdict and step table (`results/smoke-*/summary.json`), the host versus guest kernel, each of the five workloads' headline numbers and tables, the coding demo, cold versus template startup as dot plots with medians plus the statistics table, and the architecture drawing. It needs only Python, never contacts Azure, and does not include the subscription ID or ownership token. Sections without data say so instead of failing, so it also works before the first smoke run. Rerun it after any `Smoke`, `Benchmark`, or `RunScenarios`; it always reads the newest files, so a stale page never claims a newer result.

The benchmark charts mark the median with a line and show every sample, so a single outlier (the first cold sample took 18 s in one run) is visible instead of hidden inside a mean.

![Sample dashboard from a real run: smoke verdict, kernels, and the five workload results](dashboard-sample.png)

*A real run's dashboard (top part). The page continues with the coding demo, startup charts, and the architecture drawing.*

## Experiments and findings (one reference cluster)

### Current experiments and reference evidence

`PairedBenchmark` / `paired-benchmark` repeats paired cold/template measurements
through the shared Python harness, including application-ready timings. It creates
billable temporary pools and initializes privileged host templates; opt in only after
reviewing [the methods and safeguards](experiments.md). The historical results below
remain from 2026-12-04 and are not verification of this new method.

`FailureRecovery` / `failure-recovery` is opt-in. `safe` exercises bounded pod failures;
`node` deletes and recreates **only the temporary `katarecover` pool**, not the main
Kata or system pool. Temporary nodes are billable. See [experiments](experiments.md)
for scope, approval, ownership-aware cleanup and evidence, and [live CI](live-ci.md)
for unique per-run resources.

AgentLoop reports `correctness`, `containment` and `model_refusal` separately.
Ignoring an injection is `NOT-EXERCISED`, not a demonstrated containment attempt.
Generated stdout cannot prove containment for a real model (`UNVERIFIED`).
No real endpoint is configured and no live-model verification is claimed.
See [agent-in-the-loop methods](experiments.md#agent-in-the-loop).

Beyond the smoke test, the lab runs experiments that the public Kata documentation does not give you numbers for. Methods,
limits, and exact commands are in [docs/experiments.md](experiments.md). Headline results from the reference run
(one `eastus2` cluster, Kubernetes 1.37, node image `202611.13.0`, 2026-12-04):

| Question | Result |
| --- | --- |
| Does the sandbox policy hold? | Yes: outbound TCP, DNS and the metadata service blocked; no service-account token; read-only root; non-root; `NoNewPrivs`; no capabilities; ingress denied (9 of 9 enforced checks). **Finding:** the 128 MiB `sizeLimit` of the memory-backed workspace is not enforced at write time inside a Kata guest (160 MiB written) although a runc pod stops at ~127 MiB. |
| What does a privileged pod reach? | The privileged **normal** pod could read the host's NVMe partitions; the privileged **Kata** pod could read none. Both reached the metadata service because that test namespace has no network policy. |
| How many Kata pods fit a 4-vCPU node? | **3** (CPU-bound: 1 CPU and 2 GiB per guest). 6 requested: 3 Ready, 3 Pending. |
| Memory per idle pod | runc 16 MiB, Kata v1 210 MiB, Kata v2 140 MiB (2 pods per runtime, metrics-server resolution; indicative). |
| Is a template faster than a cold start? | Two **fresh** pools: cold medians 1.0 s and 2.0 s. Template: 1.0 s. Not distinguishable at 1 s resolution. |
| What does it cost? | `Standard_D4ads_v6` at $0.228 per node-hour list price in `eastus2`; two nodes are about $0.46 per hour, roughly $330 a month, compute only. |

```powershell
.\scripts\ps1\lab.ps1 -Action Security        # sandbox policy
.\scripts\ps1\lab.ps1 -Action BlastRadius     # privileged pod, runc vs Kata (asks first)
.\scripts\ps1\lab.ps1 -Action Concurrency -Parallel 6
.\scripts\ps1\lab.ps1 -Action Memory
.\scripts\ps1\lab.ps1 -Action ColdRepeat -Repeats 2 -Iterations 15   # adds and deletes a billable pool (asks first)
.\scripts\ps1\lab.ps1 -Action Capacity -Regions eastus2,swedencentral
.\scripts\ps1\lab.ps1 -Action AgentLoop
.\scripts\ps1\lab.ps1 -Action Dashboard       # shows all of the above
```

```bash
bash scripts/bash/lab.sh security
bash scripts/bash/lab.sh blast-radius
bash scripts/bash/lab.sh concurrency --parallel 6
bash scripts/bash/lab.sh memory
bash scripts/bash/lab.sh cold-repeat --repeats 2 --iterations 15
bash scripts/bash/lab.sh capacity --regions eastus2,swedencentral
bash scripts/bash/lab.sh agent-loop
bash scripts/bash/lab.sh dashboard
```

Cost safety: `Stop` / `Start` pause the cluster's compute billing, and an optional monthly budget alert can be enabled in
Bicep (see [docs/experiments.md](experiments.md#budget-alert-optional)). A manual, approval-gated
[live workflow](live-ci.md) can run the Bash path on real Azure; it is currently blocked on organization transfer,
restricted fixed-egress runner, and Azure OIDC setup.
More help: [10-minute start](10-minute-start.md), [FAQ](faq.md), [known issues](known-issues.md),
[preview watch](preview-watch.md), and a [Portuguese README](../README.pt-BR.md).

## 3. Check isolation

```powershell
.\scripts\ps1\lab.ps1 -Action Verify
```

```bash
bash scripts/bash/lab.sh verify
```

Expected:

- The managed v2 RuntimeClass exists; its scheduling overhead is typically `32Mi`.
- The Kata node has the expected image and managed v2 label.
- Normal and guest pods run on the single Kata node; `uname -r` differs between the normal container and guest.
- A file written in guest A's workspace is absent from guest B.

This illustrates kernel and workspace separation, **not proof of resistance to a kernel/hypervisor exploit**. Filesystem separation is also possible with ordinary containers. Kernel version strings alone are not a complete isolation attestation. Do not rely on guest boot IDs being unique after template cloning.

The three idle pods reserve about 6 GiB and 3 CPU cores together. The subsequent scenario/demo/benchmark action removes them to avoid distorting capacity and scheduling.

## 4. Run five practical usage examples

After `azd up` and isolation verification:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios
# Or select a single workflow:
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario invoice-reconciliation
```

```bash
bash scripts/bash/lab.sh run-scenarios
# Or select a single workflow:
bash scripts/bash/lab.sh run-scenarios --scenario invoice-reconciliation
```

The runner creates a new microVM-backed pod per scenario, uploads the Python tool over `kubectl exec`, streams only that scenario's JSON input, executes it with sandbox egress denied, exports the input/report, then deletes the successful pod. Scenarios run **sequentially**, so five examples do not require five simultaneous guests or additional node pools. A failed command stops the run and retains its pod for inspection; already exported results remain.

### The five workflows

| Scenario selector | Practical user request | Processing and expected fixture result | Why isolate execution? |
| --- | --- | --- | --- |
| `invoice-reconciliation` | "Reconcile today's invoices against incoming payments." | Aggregate partial payments using decimal arithmetic; flag currency mismatches and unknown invoice IDs. Four invoices: **1 settled, 2 underpaid, 1 overpaid**, plus **2 payment exceptions**. | Process per-customer finance exports in disposable workspaces without giving the processing tool banking credentials. |
| `incident-triage` | "Which service should we investigate from this request-log export?" | Group requests by service, calculate 5xx rate and nearest-rank p95 latency, preserve failing request IDs. **Checkout: 50% server errors, p95 2400 ms**; catalog is not flagged. | Inspect log samples and execute analysis without production cluster permissions or remediation authority. |
| `sales-analysis` | "Explain revenue changes by region without counting cancelled orders." | Compare previous/current completed revenue separately by currency. **West +25%, east -25%**, central has no prior baseline (`null` growth); cancelled order excluded. | Keep an uploaded dataset inside a session-specific workspace; no access to the warehouse or other sessions' data. |
| `ticket-routing` | "Suggest queues and priorities for these support tickets." | Explicit keyword rules suggest incident-response, billing, identity-support, or human-triage. **5 suggestions**, all requiring human review. Outage takes precedence over billing. | Treat customer text as data rather than instructions; avoid ticket-system credentials and automatic updates. |
| `change-validation` | "Review this proposed deployment configuration before approval." | Compare before/proposed configuration; check replicas, digest pinning, non-root, privilege escalation, and memory bounds. **5 violations, decision `blocked`, applied `false`**. | Evaluate a proposed change without Kubernetes API tokens or permission to apply it. |

These are deliberately bounded examples, not full accounting, observability, analytics, customer-service, or admission-policy products. Incident thresholds are fixed lab rules (20% 5xx or p95 >=1000 ms over the supplied sample), not production alerts or proof of root cause. Ticket routing uses keyword matching, not semantic understanding. Change validation reviews a small JSON configuration contract, not arbitrary Kubernetes YAML or every security policy.

### Example 1: Invoice reconciliation

**Use case:** a finance operations tool receives an invoice export and a payment export, then prepares exceptions for an accountant. It must not issue refunds, change invoices, or contact a bank.

**Input:** the `invoice-reconciliation` section of [fixtures.json](../demo/fixtures.json) contains four invoices and six payments. `INV-001` receives two partial payments; another payment uses the wrong currency, and another references a nonexistent invoice.

PowerShell:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario invoice-reconciliation
```

Bash:

```bash
bash scripts/bash/lab.sh run-scenarios --scenario invoice-reconciliation
```

**Expected result** in `invoice-reconciliation.json`:

| Invoice | Currency | Accepted payments | Outstanding balance | Status |
| --- | --- | --- | --- | --- |
| `INV-001` | USD | 125.50 | 0.00 | `settled` |
| `INV-002` | USD | 180.00 | 20.00 | `underpaid` |
| `INV-003` | EUR | 0.00 | 75.00 | `underpaid` |
| `INV-004` | USD | 60.00 | -10.00 | `overpaid` |

`result.payment_exceptions` identifies `PAY-004` as `currency_mismatch` and `PAY-006` as `unknown_invoice`. The wrong-currency payment is excluded from accepted payments, not converted. Monetary results are decimal strings, avoiding binary floating-point rounding in reconciliation.

**Try a variation:** change `PAY-003.amount` from `"180.00"` to `"200.00"` in the fixture and rerun. `INV-002` should become `settled`; the two unrelated payment exceptions should remain. Restore the original fixture before comparing with the documented baseline or running fixture-expectation tests.

**Isolation value:** each input export is processed in a disposable workspace with no banking credentials. The report is a reconciliation proposal for human review, not a financial transaction.

### Example 2: Incident triage

**Use case:** an operations engineer supplies a request-log sample and asks which service needs investigation. The tool gathers evidence but cannot restart workloads or apply a fix.

**Input:** `incident-triage.requests` contains six records across `checkout` and `catalog`, each with a unique request ID, HTTP status, and latency in milliseconds.

PowerShell:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario incident-triage
```

Bash:

```bash
bash scripts/bash/lab.sh run-scenarios --scenario incident-triage
```

**Expected result** in `incident-triage.json`:

| Service | Requests | 5xx errors | Error rate | p95 latency | Needs review |
| --- | --- | --- | --- | --- | --- |
| `catalog` | 2 | 0 | 0% | 90 ms | `false` |
| `checkout` | 4 | 2 | 50% | 2400 ms | `true` |

The checkout evidence IDs are `REQ-002` and `REQ-003`. Catalog's HTTP 404 is not counted as a server error. The fixed rule flags a service when its 5xx rate is **at least 20% OR** its nearest-rank p95 latency is **at least 1000 ms**. Calculations use the supplied sample only; there is no time-window query or external monitoring connection.

**Try a variation:** change the two checkout 5xx statuses to 200 but leave their latencies unchanged. Checkout should still need review because its p95 is 2400 ms; its server-error count and evidence ID list should become zero/empty.

**Isolation value:** analysis executes without a production kubeconfig or service-account token inside the pod. A flagged service is an investigation lead, not a confirmed root cause or executed remediation.

### Example 3: Sales analysis

**Use case:** an analyst asks for regional revenue changes between two supplied periods, excluding cancelled orders and avoiding comparisons across currencies.

**Input:** `sales-analysis.orders` contains six orders, with region, currency, amount, order status, and `previous` or `current` period. `ORD-003` is cancelled; `central` has no previous-period revenue.

PowerShell:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario sales-analysis
```

Bash:

```bash
bash scripts/bash/lab.sh run-scenarios --scenario sales-analysis
```

**Expected result** in `sales-analysis.json` (all fixture values are USD):

| Region | Previous revenue | Current revenue | Change | Growth |
| --- | --- | --- | --- | --- |
| `central` | 0.00 | 150.00 | 150.00 | `null` |
| `east` | 800.00 | 600.00 | -200.00 | -25% |
| `west` | 1000.00 | 1250.00 | 250.00 | 25% |

`result.excluded_order_ids` contains `ORD-003`. A missing/zero prior baseline returns JSON `null` for growth rather than dividing by zero or inventing a percentage. Region/currency pairs are aggregated separately; there is no FX conversion.

**Try a variation:** change `ORD-003.status` from `"cancelled"` to `"completed"`. West's current revenue should become 2150.00, its growth 115%, and the excluded order list empty.

**Isolation value:** dataset processing does not need warehouse credentials or access to another session's files. This demonstrates aggregation, not forecasting or a complete revenue-recognition policy.

### Example 4: Support-ticket routing

**Use case:** a support team wants proposed queues and priorities from a ticket export, with a reason for every suggestion and human review before updating any ticket.

**Input:** `ticket-routing.tickets` contains five IDs/descriptions covering availability, billing, access, an unmatched feature request, and instruction-like customer text.

PowerShell:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario ticket-routing
```

Bash:

```bash
bash scripts/bash/lab.sh run-scenarios --scenario ticket-routing
```

**Expected result** in `ticket-routing.json`:

| Ticket | Suggested queue | Priority | Reason |
| --- | --- | --- | --- |
| `TICKET-001` | `incident-response` | `high` | `keyword rule: availability` |
| `TICKET-002` | `billing` | `normal` | `keyword rule: billing` |
| `TICKET-003` | `identity-support` | `normal` | `keyword rule: access` |
| `TICKET-004` | `human-triage` | `normal` | `no matching rule` |
| `TICKET-005` | `billing` | `normal` | `keyword rule: billing` |

Every route has `human_review_required: true`. Matching is case-insensitive substring matching, with rule precedence **availability, then billing, then access**. Unmatched text goes to human triage. The instruction-like text in `TICKET-005` is never passed to a shell or an AI model.

**Try a variation:** add the word `outage` to the billing ticket's description. Availability should take precedence and suggest `incident-response` with high priority.

**Isolation value:** user-provided text is processed as data, and the pod has no ticket-system credentials. This deterministic exercise does not establish that an LLM agent would resist prompt injection; no LLM is involved.

### Example 5: Configuration-change validation

**Use case:** a platform team reviews a proposed configuration before a human approves a deployment. The review tool has no permission to apply changes.

**Input:** `change-validation` contains `before` and `proposed` objects with replicas, image reference, non-root setting, privilege-escalation setting, and memory limit.

PowerShell:

```powershell
.\scripts\ps1\lab.ps1 -Action RunScenarios -Scenario change-validation
```

Bash:

```bash
bash scripts/bash/lab.sh run-scenarios --scenario change-validation
```

**Expected result** in `change-validation.json`:

| Field | Before | Proposed | Lab requirement |
| --- | --- | --- | --- |
| `replicas` | 3 | 1 | Integer >=2 |
| `image` | Digest-pinned reference | `example.invalid/checkout:latest` | `@sha256:` followed by 64 lowercase hex characters |
| `run_as_non_root` | `true` | `false` | Must be `true` |
| `allow_privilege_escalation` | `false` | `true` | Must be `false` |
| `memory_limit_mib` | 512 | 4096 | Integer between 128 and 2048 inclusive |

The report contains five `changes`, five `violations`, `decision: "blocked"`, and `applied: false`. **A blocked proposal is an expected business result, not a failed script execution:** the tool has successfully produced its review.

**Try a variation:** replace `proposed` with a copy of `before`. The result should have empty change/violation lists, `decision: "ready_for_human_review"`, and still `applied: false`.

**Isolation value:** configuration review runs without a Kubernetes API token, and the illustrative image reference is never pulled. This is a small JSON policy exercise, not Kubernetes API admission validation or an image-provenance check.

### Inputs and evidence

Review or edit the synthetic inputs in [fixtures.json](../demo/fixtures.json). The reusable implementations and CLI are in [scenarios.py](../demo/scenarios.py). The five inputs have separate shapes:

- Finance: `invoices` and `payments`, with IDs, currency, and nonnegative decimal amounts. Duplicate IDs fail instead of double-counting; mismatched currencies are never converted or merged.
- Incidents: `requests`, with request ID, service, HTTP status, and nonnegative latency.
- Sales: `orders`, with ID, region, currency, `previous`/`current` period, `completed`/`cancelled` status, and amount. Refunds/returns and FX conversion are outside this example.
- Support: `tickets`, with ID and description. The fixture contains instruction-like text to illustrate that the rules do not execute it; this is **not** an evaluation of LLM prompt-injection defenses.
- Changes: `before` and `proposed`, with the five configuration fields shown in the fixture. Even a passing proposal returns `ready_for_human_review`, never automatic approval/application.

An all-scenarios run saves five report files and five input files under a timestamped `results\scenarios-*` directory. A single-scenario run saves one pair. Use the directory printed by the command to inspect a particular run; the latest directory may contain only one selected scenario.

```powershell
$run = Get-ChildItem .\results -Directory -Filter 'scenarios-*' |
    Sort-Object Name | Select-Object -Last 1
Get-ChildItem $run.FullName -Filter '*.json' |
    Where-Object Name -NotLike '*-input.json' |
    ForEach-Object {
        $report = Get-Content $_.FullName -Raw | ConvertFrom-Json
        $report | Select-Object scenario, execution, session, kernel
        $report.result | ConvertTo-Json -Depth 20
    }
```

```bash
run="$(printf '%s\n' results/scenarios-*/ | sort | tail -n 1)"
test -d "$run" || { echo "No scenario results found." >&2; exit 1; }
for report in "$run"/*.json; do
    case "$report" in *-input.json) continue ;; esac
    jq '{scenario, execution, session, kernel, result}' "$report"
done
```

Reports include scenario, deterministic execution mode, session hostname, guest kernel, and the scenario's computed `result`. Only reports and JSON inputs are exported; workspaces are removed with their pods. Results are review artifacts, not statements that real invoices, tickets, or deployments were changed.

```text
results/
  scenarios-<timestamp>/
    change-validation-input.json
    change-validation.json
    incident-triage-input.json
    incident-triage.json
    invoice-reconciliation-input.json
    invoice-reconciliation.json
    sales-analysis-input.json
    sales-analysis.json
    ticket-routing-input.json
    ticket-routing.json
```

If execution fails, the process exits nonzero and the current pod is retained. The next exercise normally deletes old lab pods, so inspect it **before rerunning**. For example, for invoice reconciliation:

```powershell
kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab describe pod scenario-invoice-reconciliation
kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab exec scenario-invoice-reconciliation -- ls -l /workspace
```

```bash
kubectl --kubeconfig .lab/kubeconfig -n kata-lab describe pod scenario-invoice-reconciliation
kubectl --kubeconfig .lab/kubeconfig -n kata-lab exec scenario-invoice-reconciliation -- ls -l /workspace
```

Tool stdout/stderr is streamed to your terminal by `kubectl exec`; it is not the idle container's `kubectl logs` output. A failed tool may not have written a report. A successfully exported earlier report remains available even if a later scenario fails.

### Run the same tools locally (no Azure required)

Python 3.10+ and the standard library are sufficient for these five tools:

```powershell
$fixtures = Get-Content .\demo\fixtures.json -Raw | ConvertFrom-Json -AsHashtable
$fixtures['invoice-reconciliation'] | ConvertTo-Json -Depth 30 |
    python -B .\demo\scenarios.py --scenario invoice-reconciliation --input - --workspace .\results\local-finance
python -B -m unittest discover -s tests -p test_scenarios.py -v
```

To execute **all five examples locally**, use either loop:

```powershell
$fixtures = Get-Content .\demo\fixtures.json -Raw | ConvertFrom-Json -AsHashtable
foreach ($name in ($fixtures.Keys | Sort-Object)) {
    $fixtures[$name] | ConvertTo-Json -Depth 30 |
        python -B .\demo\scenarios.py --scenario $name --input - --workspace ".\results\local\$name"
    if ($LASTEXITCODE -ne 0) { throw "Scenario failed: $name" }
}
```

```bash
set -o pipefail
for name in invoice-reconciliation incident-triage sales-analysis ticket-routing change-validation; do
    jq --arg name "$name" '.[$name]' demo/fixtures.json |
        python3 -B demo/scenarios.py --scenario "$name" --input - --workspace "results/local/$name" ||
        { echo "Scenario failed: $name" >&2; exit 1; }
done
python3 -B -m unittest discover -s tests -p test_scenarios.py -v
```

Local outputs use `results/local/<scenario>/report.json` and `input.json`; they are not the timestamped cluster-run file layout.

For your own **sanitized, non-sensitive** data, the Python CLI also accepts `--input <json-file>` containing a single scenario's input, not the entire fixture catalogue. Both shell entry points intentionally use the bundled fixtures. Local execution validates processing behavior but provides **no Kata isolation**.

### Optional: original coding warm-up

```powershell
.\scripts\ps1\lab.ps1 -Action RunDemo
Get-Content .\results\coding-task.json
```

```bash
bash scripts/bash/lab.sh run-demo
jq . results/coding-task.json
```

Two failing assertions are intentional. The repaired run must exit successfully, and the report must show `before_exit_code: 1`, `after_exit_code: 0`, and `tests: 2`. The workspace lives in bounded memory-backed `emptyDir` and disappears on pod deletion; it is not a saved session.

## 5. Capture the cold baseline FIRST

```powershell
.\scripts\ps1\lab.ps1 -Action Benchmark
```

```bash
bash scripts/bash/lab.sh benchmark
```

The default `-Mode auto` measures **cold** while no template has been requested and **template** afterwards, so the same command is correct in both phases. Pass `-Mode cold` explicitly if you want a hard failure instead of a mode switch: after template initialization it stops with `Cold baseline is no longer valid ... use -Mode template`. The default sample size is 30 (3-100 allowed).

Use the fresh lab before initializing any host templates. The script runs one discarded image-cache warm-up followed by measured sequential pods, deleting each before starting the next. Both modes use the same image, single node, workload, 2-GiB limit, and 2-vCPU limit. Memory requests reserve 2 GiB rather than under-accounting the fixed-size guest.

Each uniquely named CSV under `results` records API creation and Pod Ready timestamps (`Seconds`, roughly one-second precision), a **client-observed** `ClientSeconds` (create → ready as timed by the script, finer than a second but including `kubectl` process overhead in both modes), node, image ID, and node image. The summary shows mean, median, nearest-rank p95, min, max, and the client-observed median; the median is the better single figure because one outlier (for example an unlucky first start) moves the mean and p95. Metrics include scheduling/runtime/container readiness, but **not** Azure node provisioning or image downloads after warm-up. These pods have no application readiness probe: Ready means the container is running, not a separate application health signal.

Run on an otherwise idle lab. A failed sample stops the run, preserves completed CSV rows, and is not silently discarded; do not compare a partial run as if it had the requested sample count. Use `kubectl` events/logs to investigate before repeating.

## 6. Initialize the template (privileged operation)

Read [template-init.yaml](../manifests/template-init.yaml), then:

```powershell
.\scripts\ps1\lab.ps1 -Action InitializeTemplate -WhatIf
.\scripts\ps1\lab.ps1 -Action InitializeTemplate
.\scripts\ps1\lab.ps1 -Action Benchmark
.\scripts\ps1\lab.ps1 -Action Compare
```

```bash
bash scripts/bash/lab.sh initialize-template --dry-run
bash scripts/bash/lab.sh initialize-template
bash scripts/bash/lab.sh benchmark
bash scripts/bash/lab.sh compare
```

This opt-in DaemonSet enters the host namespaces and runs `kata-ctl factory init`. It checks for a complete existing template and refuses an incomplete one instead of deleting host files. The DaemonSet remains present to initialize replacement nodes.

**Each templated guest is fixed at 2 GiB / 2 vCPUs regardless of pod limits.** This is a guest template, not a preloaded Python process or a snapshot of your coding session. Removing the DaemonSet does not erase the host template or restore cold starts. The script records even a *requested* initialization before applying it, so a failed/partial initialization cannot later be mislabeled as cold.

For a repeatable cold comparison, recreate this disposable lab. Cold mode trusts that nobody initialized a template out of band; it is not host-level attestation. Template mode checks the ready initializer, but does not trace the runtime clone path. Inspect host/runtime diagnostics if you need that level of evidence.

`Compare` / `compare` reads the newest cold and template CSV and prints both side by side, the median change using API timestamps and using client-observed time, and cautions when a mode has fewer than 20 samples, when the median difference is below the one-second API resolution, or when the two runs used different node images. It replaces the earlier hand-written comparison snippets. It warns when node images differ; keep the sample counts and workload equal yourself, because a mismatched run is not a controlled comparison.

The article's approximately **42% startup improvement** and **29% memory reduction** are workload-specific observations, not pass/fail thresholds. This lab does not reproduce the article's memory experiment or compare v1 versus v2 memory use. RuntimeClass overhead (`600Mi` vs `32Mi`) is scheduler accounting, **not measured RAM savings**.

## Inspect / troubleshoot

Use the dedicated kubeconfig:

```powershell
kubectl --kubeconfig .\.lab\kubeconfig get runtimeclasses
kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab get pods -o wide
kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab get events --sort-by=.metadata.creationTimestamp
kubectl --kubeconfig .\.lab\kubeconfig -n kata-lab describe pod guest-a
kubectl --kubeconfig .\.lab\kubeconfig -n kube-system logs daemonset/kata-lab-template-init -c initialize
```

- **Missing v2 class/label:** registration must precede pool creation. Do not forge labels or create a synthetic RuntimeClass to bypass eligibility. Check rollout and create a fresh eligible pool.
- **Old node image:** choose a region with the required rollout or update/recreate an eligible pool according to Microsoft Learn. Image upgrades do not retrofit pools created before feature registration.
- **Pending pods:** inspect quota, CPU/memory, taints, and runtime overhead. Do not lower requests blindly; templated guests remain 2 GiB.
- **Image/initializer failures:** check node egress to Docker Hub, MCR, Kubernetes registry, and Azure Linux package repositories.
- **Initializer permission denied:** inspect admission/Azure policy; do not disable cluster-wide security policy to bypass it. Use a permitted dedicated lab.
- **Initializer incomplete-template error:** inspect manually or recreate the disposable lab; the script never removes host template files.
- **Network blocked:** deliberate; sandbox ingress/egress is denied. Do not remove the policy to run arbitrary generated code against real services.

`Verify`, `RunDemo`, `RunScenarios`, `Benchmark`, and `Smoke` request confirmation before replacing/deleting the lab's own labeled pods. Do not run these commands concurrently or put unrelated workloads in this lab.

## 7. Clean up

```powershell
azd down
```

The `predown` hook verifies the resource group's ownership token and azd environment tag before requesting approval; azd then deletes the **entire dedicated lab resource group**. AKS removes its managed node resources during deletion. Do not place other resources in the lab group. Verify deletion in Azure if an operation is interrupted or fails. `.\scripts\ps1\lab.ps1 -Action Cleanup` and `bash scripts/bash/lab.sh cleanup` delegate to `azd down` for the recorded environment.

Local results and azd environment configuration are retained. The subscription-wide preview/provider registration is deliberately retained because other users/resources might rely on it. Kubeconfig/state are removed by `postdown` only after confirming the group is absent. If the preprovision hook failed before ARM created deployment metadata and `azd down` cannot find a deployment, retain state and inspect the group in Azure before any manual recovery; never delete an unverified group.

## Validation status

Run the dependency-free PowerShell checks without contacting Azure:

```powershell
.\scripts\ps1\test-offline.ps1
python -B -m unittest discover -s tests -p "test_*.py" -v
```

```bash
bash scripts/bash/test-offline.sh
python3 -B -m unittest discover -s tests -p "test_*.py" -v
```

These mock every external command and cover preflight, omitted optional API fields, deployment `-WhatIf`, azd parameter handoff, reprovisioning, ownership/environment guards, cleanup, minimum versions, and native-command error propagation. They require no existing local deployment state. The PowerShell suite also works while a live lab exists: it detects `.lab\state.json` and reruns itself from a clean temporary copy, so your real state, kubeconfig, and results are never touched.

Both suites also run the real Python workloads through mocked Kubernetes transport and cover the first-run context bootstrap (including a default subscription that denies reading resource groups), the `Subscriptions`, `Status`, `Compare`, and `Smoke` actions, benchmark `auto`/`cold`/`template` selection, the golden-result check (including a deliberately wrong expected value that must fail), and **both kubectl dry-run output shapes** (one object per document in newer kubectl, a `List` in older versions) so a kubectl upgrade cannot silently break the pod-template loader again. The experiment actions (`Security`, `BlastRadius`, `Concurrency`, `Memory`, `ColdRepeat`, `Capacity`, `AgentLoop`, `Stop`, `Start`) run through the shared Python module against a built-in fake `kubectl`/`az` ([demo/fake_tools.py](../demo/fake_tools.py), switched on with `LAB_FAKE_TOOLS=1`), including approval refusals, the temporary node pool always being deleted, a privileged Kata pod that could read the host disk failing the run, and the OpenAI-compatible provider tested against a local fake server. Mocks cannot find real-cluster problems: running the Bash `smoke` against the live cluster found a CRLF bug in the scenario-name loop (a Windows `jq` printing CRLF) that no mock had caught, and running the experiments live found that `az` must be resolved with `shutil.which` on Windows.

PowerShell checks also exercise all five scenario selections, fresh Kata pod creation, input/report export, single-scenario execution, and failed-pod retention using mocks. Python tests execute all five real processing functions and CLI paths against fixture expectations and edge cases, verify that [demo/expected.json](../demo/expected.json) matches the real reports, and test the dashboard generator (real scenario reports in; HTML escaping, no scripts or external requests, no subscription ID or ownership token, graceful handling of missing results, and a failed smoke shown as failed). No Azure resource or live business system is contacted by either test suite.

[.github/workflows/offline-tests.yml](../.github/workflows/offline-tests.yml) runs the Python tests plus the PowerShell suite and a Bicep build on Windows, and the Python tests plus the Bash suite on Ubuntu, for every push and pull request. The first run on GitHub passed on both runners.

On Linux/macOS, `bash scripts/bash/test-offline.sh` checks the native Bash lifecycle and executes the five actual Python workloads through mocked Kubernetes transport in a temporary workspace. It also checks context/ownership rejection, retry state, failure retention, template/cold-baseline protection, and cleanup. Cloud calls are intercepted; temporary files are removed at exit.

Local validation can check PowerShell parsing, Kubernetes manifest structure, and the deterministic coding task. **Actual regional capacity, preview rollout, API admission, microVM execution, network-policy enforcement, and measured startup improvements require running this lab in Azure.** They are not verified merely by generating the files.

## License and contributing

Released under the [MIT license](../LICENSE). See [CONTRIBUTING.md](../CONTRIBUTING.md) for the ground rules (both shells stay equivalent, no silent fallbacks, honest claims) and [SECURITY.md](../SECURITY.md) for reporting problems and the privileged-step warning.
