# 10-minute start

A short path from nothing to a passing smoke test and back to zero cost. The full guide is the [README](../README.md); problems are collected in [known-issues.md](known-issues.md).

Kata v2 on AKS is a **public preview**. This lab creates billable Azure resources in your subscription. Use a dedicated, non-production subscription.

The commands below are about 10 minutes of your attention. `azd up` itself takes several minutes (preview registration, AKS and two node pools), and `azd down` takes a few more.

## 1. Prerequisites

- Azure CLI **2.80.0 or later**
- Azure Developer CLI (`azd`)
- `kubectl` (within one minor version of the cluster's API server)
- Python 3 (3.10+)
- PowerShell **7.2+** on Windows, or Bash with `jq` on Linux, macOS, or WSL
- A non-production subscription where you can register preview features, create AKS clusters, and delete the lab resource group, with vCPU quota for a `Standard_D2ads_v6` system node and `Standard_D4ads_v6` Kata node (6 vCPUs) in your region

On Windows, `python3` may be the Microsoft Store stub that does not run; use `python` (see [known-issues.md](known-issues.md)). Do not mix Windows and WSL tools or kubeconfigs.

The AKS API endpoint is public without IP restrictions by default; use this only for a disposable lab. To restrict it, set `AllowUnrestrictedApiServer` to `false` and `ApiServerAuthorizedIpRanges` to your public IPv4 CIDR, for example `["203.0.113.10/32"]`, in [lab.config.json](../lab.config.json).

## 2. Sign in

```powershell
az login
azd auth login
```

`azd login` was removed; the command is `azd auth login`. Both logins are needed: Bicep provisioning uses azd authentication, while the preview-registration and Kubernetes hooks use Azure CLI authentication.

## 3. Create an environment and pick a subscription

```powershell
azd env new kata-lab
az account list -o table
```

The Azure CLI default subscription may be one you cannot create resources in. To find one you can use, list candidates and let the lab check read access for you:

```powershell
.\scripts\ps1\lab.ps1 -Action Subscriptions -Filter 'dev'
```

```bash
bash scripts/bash/lab.sh subscriptions --filter 'dev'
```

Then set the context explicitly (recommended), choosing your own region (`eastus2` is only a starting value):

```powershell
azd env set AZURE_SUBSCRIPTION_ID '<subscription id you can deploy to>'
azd env set AZURE_LOCATION eastus2
```

If you skip this, the preprovision hook proposes the current Azure CLI subscription (only if it can read resource groups) and the region from [lab.config.json](../lab.config.json), and asks for your approval before saving them.

## 4. Deploy (costs money)

```powershell
azd up
```

What the hooks do (see [azure.yaml](../azure.yaml)):

| Hook | Behavior |
| --- | --- |
| `preprovision` | Resolves missing subscription/location with approval, checks versions and VM size, registers the Kata v2 preview feature and waits, refreshes the provider. |
| `postprovision` | Writes a dedicated kubeconfig under `.lab`, validates the Kata v2 node image, RuntimeClass, and node label, then applies the namespace and network policy. |
| `predown` | Checks the environment and ownership tags and asks approval before deletion. |
| `postdown` | Confirms the resource group is gone before removing local credentials and state. |

Expect prompts for approval, and several minutes of waiting. Two AKS nodes plus networking bill until you run `azd down`; the Free tier does not make nodes free.

## 5. Run the smoke test

```powershell
.\scripts\ps1\lab.ps1 -Action Smoke
```

```bash
bash scripts/bash/lab.sh smoke
```

Smoke asks once, then runs the kernel/workspace isolation check, the sandbox-policy check (`Security`: network, DNS, metadata service, token, read-only root, non-root, no capabilities, ingress), the five workloads with the built-in expected results, the coding demo, and a benchmark. It ends with `SMOKE PASSED` or `SMOKE FAILED` and a table with one row per step. Raw output is saved under `results/smoke-<timestamp>/`.

Optional: add `-IncludeTemplate` (PowerShell) or `--include-template` (Bash) to also run the privileged template initializer and compare cold and template startup in one run. This step runs a privileged DaemonSet as root on the dedicated Kata node; read [manifests/template-init.yaml](../manifests/template-init.yaml) and [SECURITY.md](../SECURITY.md) first. Use `-Iterations 10` / `--iterations 10` for a shorter run.

## 6. Build the dashboard

```powershell
.\scripts\ps1\lab.ps1 -Action Dashboard
```

```bash
bash scripts/bash/lab.sh dashboard
```

This writes `results/dashboard.html`, a self-contained page built from your latest local results. It needs only Python and does not contact Azure. It contains no subscription ID or ownership token, but review it before sharing.

## 7. Clean up

```powershell
azd down
```

`azd down` deletes the entire dedicated lab resource group after your approval. The subscription-wide preview registration is intentionally kept. Verify in Azure that the group is gone if the command is interrupted.

## Honest caveats

- Kata v2 is a public preview; availability varies by region and quota.
- The PowerShell path and the full Bash smoke test ran end to end on one real cluster (`eastus2`, Kubernetes 1.37, node image `202611.13.0`); the Bash run was from Git Bash on Windows. Native Linux and macOS Bash were tested only against mocks.
- The five workloads are deterministic Python tools on synthetic data. There is no LLM.
- Isolation is demonstrated (different kernels, separate workspaces), not proven against kernel or hypervisor exploits.
- Benchmarks use one node and a small sample and are indicative only; a template speed-up was not distinguishable from pool-to-pool variation.

## Next

- Full guide: [README](../README.md)
- Experiments (sandbox policy, blast radius, density, memory, repeated cold starts, region capacity and price, agent loop, stop/start): [experiments.md](experiments.md)
- Manual live end-to-end workflow (blocked on organization, fixed-egress runner, and Azure OIDC setup): [live-ci.md](live-ci.md)
- Common problems: [known-issues.md](known-issues.md), [faq.md](faq.md)
- What may change at general availability: [preview-watch.md](preview-watch.md)
