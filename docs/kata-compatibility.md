# Kata v2 compatibility: lab observations

This is an evidence ledger, not a support matrix or a production guarantee. Kata v2 is a public preview.
The historical observations below are from **one** disposable AKS cluster on 2026-12-04: `eastus2`,
Kubernetes 1.37, Azure Linux node image `202611.13.0`, and `Standard_D4ads_v6`. Recheck the
[AKS limitations](https://learn.microsoft.com/azure/aks/considerations-pod-sandboxing) and
[preview setup](https://learn.microsoft.com/azure/aks/use-pod-sandboxing?pivots=kata-vm-isolation-v2-preview)
for current support. An untested feature is not necessarily unsupported.

| Area | Historical observation | Evidence and limits |
| --- | --- | --- |
| Runtime and kernels | Kata v2 pods ran and reported a different kernel from the normal pod on the same node. | [Isolation walkthrough](walkthrough.md#3-check-isolation); kernel strings do not attest exploit resistance. |
| Memory-backed workspace | Separate workspaces were observed. A Kata guest wrote 160 MiB past a declared 128 MiB `emptyDir.sizeLimit`; the normal pod stopped at about 127 MiB. | [Known issue](known-issues.md#14-the-workspace-sizelimit-is-not-enforced-in-a-kata-v2-guest); one configuration, write-time behavior only. |
| Other volumes | **Not tested here.** | No conclusions about PVCs, CSI, projected volumes, or hostPath. |
| Namespace network policy | The guest's outbound probes and ingress from a normal pod were blocked under the lab's deny-all policy. | [Sandbox-policy checks](experiments.md#sandbox-policy-checks); this does not establish Kata itself blocks network traffic. |
| Metadata service without policy | Both privileged pods reached the metadata endpoint in the unprotected experiment namespace. | [Blast radius](experiments.md#blast-radius); no metadata content read. |
| CPU and memory requests | Three of six concurrent guests became Ready; remaining pods reported insufficient CPU on one node. | [Density experiment](experiments.md#density-and-concurrency); scheduling outcome, not a general capacity limit. |
| Memory limits and eviction | **Not verified as a hard workspace quota.** | The workspace test above exceeded its declared volume limit. OOM and eviction behavior require separate live evidence. |
| RuntimeClass overhead | Kata v2 reported 32 MiB scheduler overhead on this cluster. | [Memory experiment](experiments.md#memory-per-idle-pod); accounting is not measured memory usage. |
| Privileged pods | The privileged normal pod read host partitions; the privileged Kata pod did not read those same partitions. | [Blast radius](experiments.md#blast-radius); not proof against a guest escape. |
| Cold/template startup | Historical medians were not distinguishable at API timestamp resolution. | [Repeated cold starts](experiments.md#repeated-cold-starts-on-fresh-pools); the newer paired application-ready harness has not been run live. |
| Process, workspace and network comparison | The new bidirectional boundary probe is **not yet verified on Azure**. | [Method and commands](experiments.md#pod-boundary-comparison); offline fakes are not live evidence. |

When adding an observation, record the UTC date, region, Kubernetes version, node image, VM size, runtime,
manifest/configuration, exact command, sanitized result location, and whether it is live or mocked. Retain
failed and inconclusive results. Never publish kubeconfigs, ownership state, credentials, or customer data.
