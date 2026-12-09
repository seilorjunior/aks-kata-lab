# aks-kata-lab: Kata v2 isolation lab on AKS

[Português](README.pt-BR.md) | [Detailed English walkthrough](docs/walkthrough.md)

[![Offline tests](https://github.com/seilorjunior/aks-kata-lab/actions/workflows/offline-tests.yml/badge.svg)](https://github.com/seilorjunior/aks-kata-lab/actions/workflows/offline-tests.yml)
[License: MIT](LICENSE)

A disposable Azure Developer CLI (`azd`) lab for [Agents on AKS, part I](https://blog.aks.azure.com/2026/11/30/kata-v2), with PowerShell and native Bash exercises. **Kata v2 is public preview, not a production recommendation.**

> Independent community project, not an official Microsoft product or endorsed by Microsoft. This lab creates billable resources in your subscription. Use a dedicated, non-production subscription and clean up with `azd down`. Review [SECURITY.md](SECURITY.md) before approving privileged exercises.

## What you can try

Check host/guest kernel separation and private workspaces, run five deterministic Python tools in fresh microVMs, demonstrate a failing-test/repair cycle, and compare cold/template startup. Inputs are synthetic; the five workflows use **no LLM or live integrations**.

| Workflow | Default fixture result | Walkthrough |
| --- | --- | --- |
| Invoice reconciliation | 1 settled, 2 underpaid, 1 overpaid; 2 payment exceptions | [Inputs, commands and variations](docs/walkthrough.md#example-1-invoice-reconciliation) |
| Incident triage | Checkout: 50% 5xx, p95 2400 ms | [Inputs, commands and variations](docs/walkthrough.md#example-2-incident-triage) |
| Sales analysis | West +25%, east -25%; central has no baseline | [Inputs, commands and variations](docs/walkthrough.md#example-3-sales-analysis) |
| Support routing | 5 keyword-based suggestions, all requiring human review | [Inputs, commands and variations](docs/walkthrough.md#example-4-support-ticket-routing) |
| Configuration review | 5 violations; `blocked`, `applied: false` | [Inputs, commands and variations](docs/walkthrough.md#example-5-configuration-change-validation) |

You can [run all five tools locally without Azure](docs/walkthrough.md#run-the-same-tools-locally-no-azure-required). Local execution checks processing behavior, not Kata isolation. The [coding warm-up](docs/walkthrough.md#optional-original-coding-warm-up) simulates agent tool execution, not an LLM agent.

The optional [Foundry agent integration](docs/experiments.md#foundry-prompt-agents) uses two prompt agents in an existing Foundry project; generated code runs in Kata pods. It requires a deployed model and incurs separate model charges.

## Architecture and decisions

![Kata lab architecture: workstation, dedicated resource group, AKS system and Kata pools, microVMs and template initializer](docs/architecture.svg)

- `azd` and Bicep create AKS Base SKU / Free tier with Azure CNI Overlay and Cilium.
- One Azure Linux system node defaults to `Standard_D2ads_v6` and the dedicated, tainted Kata node to `Standard_D4ads_v6` (6 regional/family vCPUs total). The Kata node keeps enough CPU for the three-pod isolation exercise.
- Normal comparison pods use the host kernel; Kata sessions use microVMs with private memory-backed workspaces. Namespace policy denies sandbox ingress/egress.
- Workloads run non-root with read-only roots and no service-account tokens. The optional template initializer is a **privileged host-root DaemonSet**.
- The lab defaults to a public API endpoint without IP restrictions. Authentication and authorization still apply. Use this setting only for a disposable lab. Kubeconfig contains sensitive credentials. One node per pool is not HA, and Kata alone does not supply authorization or approval controls.

[Full architecture and tradeoffs](docs/walkthrough.md#architecture-and-decisions). Do not use sensitive data or commit `.azure/` or `.lab/`.

## Prerequisites

- Azure CLI **2.80.0+**, Bicep CLI **0.45.6+** (the repo enables experimental Bicep assertions for fail-fast input checks), [azd](https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd), and `kubectl` within one minor version of the server. Update Bicep with `az bicep upgrade`.
- Windows: PowerShell 7.2+ and Python 3.10+. Linux/macOS/WSL: Bash 3.2+, `jq` 1.6+, Python 3.10+.
- Subscription permissions to register preview/providers, create AKS/identities, and delete the dedicated group; regional/family quota for both nodes.
- Kubernetes **1.34+**, registered `KataVMIsolationV2Preview` **before** creating a new Azure Linux Kata pool, node image **202611.13.0+**, and a nested-virtualization-capable AMD64 Gen2 size. No Arm64, FIPS, Trusted Launch or NAP.

Requirements were checked on **2026-12-04**. Recheck [official setup](https://learn.microsoft.com/azure/aks/use-pod-sandboxing?pivots=kata-vm-isolation-v2-preview), [limitations](https://learn.microsoft.com/azure/aks/considerations-pod-sandboxing) and [image rollout](https://releases.aks.azure.com/AzureLinux); region and quota do not guarantee capacity. [Full prerequisites](docs/walkthrough.md#prerequisites).

## Quick start (creates billable resources)

Run from the repository root. [lab.config.json](lab.config.json) supplies default resource-group/cluster names and VM sizes; change the names if they are already in use, and keep namespace/pool names unless updating manifests. To restrict API access by IP, set `AllowUnrestrictedApiServer` to `false` and set `ApiServerAuthorizedIpRanges` to your public IPv4 CIDR(s), such as `["203.0.113.10/32"]`; `["auto"]` allows only this machine's detected public IPv4 (needs internet; the address is requested from `api.ipify.org`). Use one azd environment per workspace. **For an existing environment, select it instead of creating another.**

PowerShell:

```powershell
az login
azd auth login
az account list -o table
# Select an intended, usable subscription:
az account set --subscription '<subscription id>'
azd env new kata-lab
azd env set AZURE_SUBSCRIPTION_ID '<same subscription id>'
azd env set AZURE_LOCATION eastus2  # choose a region with rollout and capacity
.\scripts\ps1\lab.ps1 -Action Doctor
azd up
.\scripts\ps1\lab.ps1 -Action Smoke
.\scripts\ps1\lab.ps1 -Action Dashboard
azd down
```

Bash:

```bash
az login
azd auth login
az account list -o table
az account set --subscription '<subscription id>'
azd env new kata-lab
azd env set AZURE_SUBSCRIPTION_ID '<same subscription id>'
azd env set AZURE_LOCATION eastus2  # choose a region with rollout and capacity
bash scripts/bash/lab.sh doctor
azd up
bash scripts/bash/lab.sh smoke
bash scripts/bash/lab.sh dashboard
azd down
```

Stop if any command fails; inspect the error before proceeding. `eastus2` is a starting value, not an availability guarantee. Set subscription/location explicitly before provisioning. `Doctor` (a read-only preflight with PASS/WARN/FAIL lines for tools, CLI, Kubernetes, VM size, vCPU quota, preview registration and API exposure) does not reserve capacity; deployment can fail after creating billable resources. Do not mix Windows and WSL tools or kubeconfigs.

For an ARM preview with the same prepared defaults, use `.\scripts\ps1\lab.ps1 -Action Preview` or `bash scripts/bash/lab.sh preview` instead of a bare `azd provision --preview`. Preparation asks for approval and may register the preview feature and write local state; it is **not read-only**, even though ARM preview does not provision the resources.

`Smoke` runs isolation, five fixture checks, coding repair, sandbox-policy checks and a benchmark, producing `SMOKE PASSED` or `SMOKE FAILED` plus logs in `results/smoke-<timestamp>/`. It does **not** initialize the host template unless you request `-IncludeTemplate` / `--include-template`. Measure cold startup first; removing the initializer does not restore cold starts.

For context errors or retries, use [configuration/preflight](docs/walkthrough.md#1-configure-and-preflight), [deployment and recovery](docs/walkthrough.md#2-deploy-costs-money), or the [10-minute start](docs/10-minute-start.md).

## Commands and evidence

| Purpose | PowerShell | Bash |
| --- | --- | --- |
| Status and billing reminder | `.\scripts\ps1\lab.ps1 -Action Status` | `bash scripts/bash/lab.sh status` |
| Find a usable subscription | `.\scripts\ps1\lab.ps1 -Action Subscriptions -Filter 'dev'` | `bash scripts/bash/lab.sh subscriptions --filter 'dev'` |
| Run fixture checks | `.\scripts\ps1\lab.ps1 -Action RunScenarios -Check` | `bash scripts/bash/lab.sh run-scenarios --check` |
| Benchmark (`auto`) | `.\scripts\ps1\lab.ps1 -Action Benchmark` | `bash scripts/bash/lab.sh benchmark` |
| Paired benchmark (billable pools, privileged template) | `.\scripts\ps1\lab.ps1 -Action PairedBenchmark -Repeats 3 -Iterations 30` | `bash scripts/bash/lab.sh paired-benchmark --repeats 3 --iterations 30` |
| Pod boundary comparison (opt-in) | `.\scripts\ps1\lab.ps1 -Action IsolationBoundaries` | `bash scripts/bash/lab.sh isolation-boundaries` |
| Bounded pod failure recovery (opt-in) | `.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery safe` | `bash scripts/bash/lab.sh failure-recovery --recovery safe` |
| Offline checks (no Azure) | `.\scripts\ps1\test-offline.ps1` | `bash scripts/bash/test-offline.sh` |

[Complete command/options table](docs/walkthrough.md#script-layout-and-bash-equivalents), [input/report inspection](docs/walkthrough.md#inputs-and-evidence), [troubleshooting](docs/walkthrough.md#inspect--troubleshoot), and [offline validation scope](docs/walkthrough.md#validation-status).

### Dashboard

The quick-start dashboard command writes `results/dashboard.html` from the latest local results, with no Azure calls or external requests. Missing data stays marked as missing. [Details and reference screenshot](docs/walkthrough.md#dashboard).

## Costs and cleanup

The **2026-12-08** public Linux pay-as-you-go prices in `eastus2` were $0.114/hour for `Standard_D2ads_v6` and $0.228/hour for `Standard_D4ads_v6`: approximately **$0.342/hour** for the two default nodes, compute only. Disks, load balancer, public IP and outbound traffic add charges; AKS Free tier does not make these free. Actual prices and availability vary. Use the [pricing calculator](https://azure.microsoft.com/pricing/calculator/) for current prices.

`Stop` pauses compute billing; disks/IP still cost money. `azd down` deletes the **entire dedicated lab group** after ownership/environment checks and approval. Keep unrelated resources out. Verify deletion if interrupted; retain recovery state until deletion is confirmed. Preview registration and local results remain. [Cleanup and recovery details](docs/walkthrough.md#7-clean-up), [stop/start and budget alert](docs/experiments.md).

## Status and limitations

Reference evidence is from **one cluster on 2026-12-04**: `eastus2`, Kubernetes 1.37, node image `202611.13.0`, two `Standard_D4ads_v6` nodes.

| Area | Evidence and limit |
| --- | --- |
| Runtime coverage | PowerShell end-to-end run and Bash smoke against the real cluster via Git Bash on Windows. Native Linux/macOS cloud runs were not verified; offline suites use mocks. |
| Startup | Historical cold medians **1.0 s and 2.0 s**, template **1.0 s**, API resolution about 1 s. A speed-up is **not distinguishable**. These measure Pod Ready, not application readiness; the article's 42%/29% figures were not reproduced. |
| Isolation/policy | Kernel/workspace separation demonstrated, not exploit resistance. 9/9 enforced policy checks passed; guest workspace `sizeLimit` was not enforced at write time (160 MiB written past 128 MiB). |
| Models | AgentLoop reports `correctness`, `containment` and `model_refusal` separately. Ignoring an injection is `NOT-EXERCISED`; generated stdout cannot prove real-model containment (`UNVERIFIED`). Neither the OpenAI-compatible nor Foundry provider has been validated against a live model. |
| Live CI | Manual, approval-gated workflow; blocked until organization transfer, restricted fixed-egress runner, and Azure OIDC setup are complete. It has not run on GitHub. |

[Detailed reference findings](docs/walkthrough.md#experiments-and-findings-one-reference-cluster). Follow [experiments](docs/experiments.md) for paired cold/template runs with application-ready timings, separate model evaluation and opt-in failure recovery, and [live CI](docs/live-ci.md) for unique CI resources and cleanup. These additions do not extend the historical live-verification claim; consult those guides for their final commands and evidence.

## Documentation

- [English walkthrough](docs/walkthrough.md) and [guia em português](docs/walkthrough.pt-BR.md): detailed instructions retained from both original READMEs.
- [10-minute start](docs/10-minute-start.md): short guided onboarding.
- [Experiments](docs/experiments.md): methods, commands, evidence and limitations.
- [Kata compatibility observations](docs/kata-compatibility.md): versioned findings and unverified areas.
- [Live CI](docs/live-ci.md): manual Azure execution and approval requirements.
- [Troubleshooting tree](docs/troubleshooting.md), [known issues](docs/known-issues.md), [FAQ](docs/faq.md), [preview watch](docs/preview-watch.md), [changelog](CHANGELOG.md).
- [Security](SECURITY.md), [contributing](CONTRIBUTING.md), [MIT license](LICENSE).
