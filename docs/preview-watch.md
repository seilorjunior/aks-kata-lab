# Preview watch

Kata v2 on AKS is a public preview. Names, versions, and limits below may change at general availability. Requirements were last checked on **2026-12-04** against Microsoft Learn.

Sources to re-check:

- Setup: <https://learn.microsoft.com/azure/aks/use-pod-sandboxing> (the Kata VM isolation v2 preview pivot)
- Limitations: <https://learn.microsoft.com/azure/aks/considerations-pod-sandboxing>
- Source article: <https://blog.aks.azure.com/2026/11/30/kata-v2>
- Regional node image rollout: <https://releases.aks.azure.com/AzureLinux>
- This lab's own checks: `.\scripts\ps1\lab.ps1 -Action Preflight` / `bash scripts/bash/lab.sh preflight` (read-only; does not reserve capacity)

## What to re-verify

| Item | Value used by the lab | Where used in this repo | How to re-verify |
| --- | --- | --- | --- |
| Preview feature | `KataVMIsolationV2Preview` in the `Microsoft.ContainerService` namespace; must be registered before pool creation | `scripts\ps1\lab.ps1` and `scripts\bash\lab.sh` (Preflight and the preprovision hook) | Setup page on Microsoft Learn; `az feature show --namespace Microsoft.ContainerService --name KataVMIsolationV2Preview` |
| RuntimeClass | `kata-vm-isolation-v2` | `manifests\isolation.yaml`, `scripts\ps1\lab.ps1`, `scripts\bash\lab.sh` (pod specs and the postprovision check) | `kubectl get runtimeclass kata-vm-isolation-v2 -o yaml` on a provisioned cluster; setup page |
| RuntimeClass handler | Managed by AKS; not set anywhere in this repo | not used directly; the lab only selects the RuntimeClass by name | `kubectl get runtimeclass kata-vm-isolation-v2 -o yaml` |
| Node label | `kubernetes.azure.com/kata-vm-isolation-v2=true` | `manifests\template-init.yaml` (nodeSelector), postprovision validation in both lab scripts | `kubectl get nodes --show-labels`; setup page |
| Node pool runtime | `workloadRuntime: KataVmIsolation` | `infra\aks.bicep` | AKS REST/Bicep reference for `agentPools`; setup page |
| Azure CLI | 2.80.0 or later | `scripts\ps1\lab.ps1`, `scripts\bash\lab.sh` (version check), README prerequisites | Setup page; `az version` |
| Kubernetes | 1.34 or later (empty `KubernetesVersion` selects the newest non-preview version in the region) | `lab.config.json`, version checks in both lab scripts | Setup page; `az aks get-versions -l <region>` |
| Node image | Azure Linux 202611.13.0 or later | postprovision validation in both lab scripts | [releases.aks.azure.com/AzureLinux](https://releases.aks.azure.com/AzureLinux) for your region; setup page |
| VM size | `Standard_D4ads_v6` (AMD64, generation 2, nested virtualization) for both pools | `lab.config.json`, `infra\main.parameters.json` (via `KATA_VM_SIZE`), `infra\aks.bicep` | Setup page for supported sizes; `az vm list-skus`; Preflight |
| Template initialization | `kata-ctl --config <config> factory init`, run on the host through `nsenter`; config path `/usr/share/defaults/kata-containers/configuration-clh-azure-runtime-rs-v2.toml`; template directory `/run/vc/vm/template` (expects `memory`, `state.json`, `config.json`) | `manifests\template-init.yaml` | Setup page / article section on VM templates; run the DaemonSet on a test node and read `kubectl -n kube-system logs daemonset/kata-lab-template-init -c initialize` |
| ARM API version | `Microsoft.ContainerService/managedClusters@2025-10-01` and `.../agentPools@2025-10-01` | `infra\aks.bicep` | AKS ARM/Bicep reference; `az bicep build --file infra\main.bicep` |
| Guest sizing | Template guest fixed at 2 GiB / 2 vCPUs; pods request 1 CPU and 2 GiB | `manifests\isolation.yaml`, scripts, README | Setup page / article |
| RuntimeClass overhead | About `32Mi` (v1: `600Mi`); scheduler accounting only | README, `Verify` output | `kubectl get runtimeclass kata-vm-isolation-v2 -o yaml` |
| Kata v1 RuntimeClass | `kata-vm-isolation` must still exist so the `Memory` action can compare runc, Kata v1, and Kata v2 | `demo\experiments.py` (`Memory`) | `kubectl get runtimeclass kata-vm-isolation -o yaml`; rerun `Memory` after any change |
| Temporary pool flag | `az aks nodepool add ... --workload-runtime KataVmIsolation` (plus `--node-taints kata-cold=true:NoSchedule`), used to create the temporary `katacold` pool | `demo\experiments.py` (`ColdRepeat`) | `az aks nodepool add --help`; setup page |
| Stop and start | `az aks stop` and `az aks start` | `scripts\ps1\lab.ps1`, `scripts\bash\lab.sh` (`Stop` / `Start` actions) | `az aks stop --help`; AKS documentation on stopping a cluster |

The feature is a subscription-wide preview registration; the lab keeps it after `azd down` because other resources in the subscription may rely on it.

## Unsupported combinations (as of the check date)

These are the limits the lab assumes; confirm each on the limitations page before changing the infrastructure:

- Node Auto Provisioning and AKS Automatic. The lab uses an AKS Base SKU cluster with manually managed pools (`infra\aks.bicep`).
- Arm64 node pools.
- FIPS-enabled node pools.
- Trusted Launch.
- VM sizes without nested virtualization, or non-generation-2 sizes.
- Node pools created before `KataVMIsolationV2Preview` was registered; image upgrades do not retrofit them.

## How to re-check after a change

1. Read the Microsoft Learn pages and the article above and compare against the table.
2. Run Preflight in your target region.
3. If a name or version changed, update every location listed in the table together (both lab scripts, manifests, `infra\aks.bicep`, `lab.config.json`, README, and the offline tests) so PowerShell and Bash stay equivalent, then run the offline suites (`.\scripts\ps1\test-offline.ps1`, `bash scripts/bash/test-offline.sh`, and the Python tests).
4. Offline suites use mocks. Only a run in Azure verifies regional capacity, preview rollout, admission, and microVM behavior.

Workload and initializer image references now include immutable registry manifest digests. GitHub Actions references
are pinned to full upstream commit SHAs. Review automated update proposals against this table and rerun the suites;
pinning does not establish new preview compatibility. The initializer still installs `util-linux` from the Azure Linux
package repository at runtime, and AKS node-image rollout remains externally managed.

See also [known-issues.md](known-issues.md), [faq.md](faq.md), and the [README](../README.md).
