# FAQ

Short answers. Details are in the [README](../README.md); problems are in [known-issues.md](known-issues.md).

Official documentation: [Pod Sandboxing on AKS](https://learn.microsoft.com/azure/aks/use-pod-sandboxing), [Pod Sandboxing considerations and limitations](https://learn.microsoft.com/azure/aks/considerations-pod-sandboxing), and the source article [Agents on AKS, part I](https://blog.aks.azure.com/2026/11/30/kata-v2). This lab is an independent community project, not an official Microsoft product.

## What is Kata v2 versus v1 in AKS?

Kata v2 is the **public preview** generation of Kata VM isolation on AKS. In this lab:

- Pods select the RuntimeClass `kata-vm-isolation-v2`.
- The managed node label is `kubernetes.azure.com/kata-vm-isolation-v2`.
- The RuntimeClass scheduling overhead is about `32Mi`, compared with `600Mi` for v1. This is **scheduler accounting, not measured RAM**. The `Memory` action does measure idle pods (runc 16 MiB, Kata v1 210 MiB, Kata v2 140 MiB on one cluster), indicative only: see [experiments.md](experiments.md#memory-per-idle-pod).
- Pods start from a per-node VM template, which the lab initializes in the optional template step.
- The node pool is still created with `workloadRuntime: KataVmIsolation` (see [infra/aks.bicep](../infra/aks.bicep)).
- The feature `KataVMIsolationV2Preview` must be registered **before** the pool is created.

Because it is a preview, names and requirements may change; see [preview-watch.md](preview-watch.md).

## When should I NOT use it?

- For any production claim. This lab is a disposable preview exercise, not a production blueprint.
- With Node Auto Provisioning (NAP) or AKS Automatic: v2 does not support NAP, so the lab uses manually managed pools.
- With Arm64, FIPS, or Trusted Launch node pools: not supported for v2.
- If you need GPUs.
- On very small nodes: each Kata pod here requests 1 CPU and 2 GiB, and a templated guest is fixed at 2 GiB and 2 vCPUs.
- If you need strong guarantees against hypervisor or kernel exploits. The lab demonstrates different kernels and separate workspaces; it does not prove resistance to exploits. Kata also does not provide application authorization, approvals, or audit policy.

Check the Microsoft Learn limitations page above for the current list.

## Is this an LLM agent lab?

No. The five workloads (invoice reconciliation, incident triage, sales analysis, support-ticket routing, configuration-change validation) and the coding demo are deterministic Python tools on synthetic data. There is no model, API key, GPU, or live integration in them.

There is an optional `AgentLoop` action (`-Action AgentLoop` / `agent-loop`) that runs a program inside a fresh Kata v2 pod, including a task with an injected instruction. By default it uses a **scripted stub that deliberately obeys the injection**; it is not an LLM and says nothing about any model. You can instead point it at your own OpenAI-compatible endpoint with the environment variables `LAB_LLM_ENDPOINT` and `LAB_LLM_API_KEY` (optionally `LAB_LLM_AUTH` and `LAB_LLM_MODEL`); that path was tested only against a local fake server, not a real model. Prompt-injection resistance of any model is **not evaluated** here. See [experiments.md](experiments.md#agent-in-the-loop).

New reports separate exact task correctness, explicit provider refusal and containment evidence. Ignoring an
injection is not inferred to be a refusal; generated stdout cannot prove real-model containment. Wrong numeric
answers, nonzero exit codes and refusals do not become successful task results. No real-model credentials were
configured during validation of these additions.

## Why 2 GiB per pod?

A templated guest is fixed at 2 GiB of memory and 2 vCPUs regardless of pod limits. The lab pods therefore request 1 CPU and 2 GiB (limit 2 CPU, 2 GiB) so the scheduler does not under-account the guest, and cold and template runs use the same sizing. As a result only about three Kata pods fit on the single 4-vCPU Kata node.

## Why a dedicated tainted pool?

The Kata pool carries the taint `kata-lab=true:NoSchedule`, so only the lab's own pods (and the explicitly opted-in template initializer) tolerate it. This keeps unrelated workloads off the node, keeps the benchmark undisturbed, and limits the blast radius of the one privileged step.

## How much does it cost?

The lab creates two `Standard_D4ads_v6` nodes (one system, one Kata) plus networking such as a load balancer and public IP. They continue to bill, even when idle, until you run `azd down`. The AKS Free tier does not make nodes or networking free. No prices are embedded in the lab scripts because they vary by region and change; the `Capacity` action reads the public retail list price. In the reference run, two nodes in `eastus2` came to about $0.46 per hour at list price (compute only; see [experiments.md](experiments.md#region-capacity-and-price)). Use the [Azure pricing calculator](https://azure.microsoft.com/pricing/calculator/) for your own estimate.

## Is the dashboard safe to share?

`results/dashboard.html` is a single self-contained page with no scripts and no network requests, built only from local result files. It does not include the subscription ID or the ownership token. It does include node names, kernel versions, and your results, so review it before sharing.

## Can I use my own subscription and region?

Yes. Set `AZURE_SUBSCRIPTION_ID` and `AZURE_LOCATION` in the azd environment (`azd env set ...`). `eastus2` in [lab.config.json](../lab.config.json) is only a starting value, not a guarantee of rollout or capacity; the azd environment's `AZURE_LOCATION` controls provisioning. The region needs the Kata v2 node image, quota for the VM size, and the preview feature. Use `Subscriptions -Filter` to find a subscription you can deploy to.

## Which scripts were tested?

The PowerShell path and the full Bash smoke test ran end to end on one real cluster (`eastus2`, Kubernetes 1.37, node image `202611.13.0`); the Bash run was from Git Bash on Windows. Native Linux and macOS Bash were tested only against mocks (Ubuntu under WSL). The manual live workflow ([live-ci.md](live-ci.md)) is written but has not been run on GitHub. Benchmarks use one node and a small sample and are indicative only.

## Is a template really faster?

Not demonstrably in this lab. Two fresh cold pools gave median start times of 1.0 s and 2.0 s, and the template run had a median of 1.0 s, at the 1 s resolution of Kubernetes timestamps. Pool-to-pool variation was as large as the template effect, so the speed-up is **not distinguishable**. An earlier reading of about 50% faster compared a single cold run with a single template run and was too strong. Measure several fresh pools with more samples (`ColdRepeat`) before claiming an improvement. See [experiments.md](experiments.md#repeated-cold-starts-on-fresh-pools).

## How many pods fit a node?

Three on a 4-vCPU node, because each guest requests 1 CPU (and 2 GiB). In the reference run, with 6 requested, 3 were Ready and 3 stayed Pending with `Insufficient cpu`, as predicted. See [experiments.md](experiments.md#density-and-concurrency).

## Does Kata block the metadata service?

No. In the blast-radius experiment, both a privileged normal pod and a privileged Kata pod reached the metadata service in a namespace without a network policy. What blocks it in the sandbox namespace is the deny-all network policy. Kata did confine the privileged pod from the host's disk partitions: the normal pod read the host NVMe partitions, the Kata pod read none. That does not prove the hypervisor cannot be escaped. See [experiments.md](experiments.md#blast-radius).

## How do I pause billing?

Run `.\scripts\ps1\lab.ps1 -Action Stop` or `bash scripts/bash/lab.sh stop`, which runs `az aks stop`. Compute billing stops, but disks and the public IP keep billing. `Start` / `start` brings the cluster back and refreshes the dedicated kubeconfig. To stop all billing, run `azd down`.
