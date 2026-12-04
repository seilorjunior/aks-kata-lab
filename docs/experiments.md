# Experiments, methods, and what they found

These actions go beyond the smoke test. Each one runs through the shared, unit-tested Python module
[demo/experiments.py](../demo/experiments.py), so PowerShell and Bash behave identically. Both shells handle the
approval prompt, the recorded lab state, and the runtime/ownership checks first; the Python code then talks to
`kubectl` and `az`. Results are written to `results/<experiment>-<timestamp>.json` and appear on the
[dashboard](../README.md#dashboard).

**Reference run:** one disposable cluster in `eastus2`, Kubernetes 1.37, Azure Linux Kata node image
`202611.13.0`, two `Standard_D4ads_v6` nodes, run on 2026-12-04. Everything below is a result from that one
cluster, not a general claim. Kata v2 is a public preview and behavior may change; see [preview-watch.md](preview-watch.md).

| Experiment | PowerShell | Bash | Changes anything? |
| --- | --- | --- | --- |
| [Sandbox-policy checks](#sandbox-policy-checks) | `-Action Security` | `security` | Replaces the lab's disposable pods |
| [Blast radius](#blast-radius) | `-Action BlastRadius` | `blast-radius` | Runs **privileged** pods in a separate namespace (asks first) |
| [Density and concurrency](#density-and-concurrency) | `-Action Concurrency -Parallel 6` | `concurrency --parallel 6` | Replaces disposable pods |
| [Memory per idle pod](#memory-per-idle-pod) | `-Action Memory` | `memory` | Replaces disposable pods |
| [Repeated cold starts](#repeated-cold-starts-on-fresh-pools) | `-Action ColdRepeat -Repeats 2` | `cold-repeat --repeats 2` | Adds and deletes a **billable** node pool (asks first) |
| [Region capacity](#region-capacity-and-price) | `-Action Capacity` | `capacity` | Read-only |
| [Agent in the loop](#agent-in-the-loop) | `-Action AgentLoop` | `agent-loop` | Replaces disposable pods |
| [Stop and start](#stop-and-start) | `-Action Stop` / `Start` | `stop` / `start` | Stops or starts the cluster (asks first) |

## Sandbox-policy checks

Runs a probe inside a fresh Kata v2 pod in the sandbox namespace and a second probe from a normal pod. Each check
passes only if the dangerous action is **refused**: outbound TCP, DNS, and the cloud metadata service are blocked;
no service-account token is mounted; the root filesystem is read-only; the process is non-root, has
`NoNewPrivs`, and has no capabilities; and another pod cannot reach a listener inside the guest (ingress denied).
`Smoke` includes this check.

**Finding:** all nine enforced checks passed, plus the ingress check. One check is deliberately **informational**:
the 128 MiB `sizeLimit` of the memory-backed `/workspace` volume. A normal runc pod stopped writing at about
127 MiB, but inside the Kata guest a 160 MiB write succeeded. Do not rely on `sizeLimit` as a hard cap in a Kata
guest; the pod memory limit (2 GiB) and kubelet eviction are the real bounds. The mechanism was not investigated.

## Blast radius

Runs the **same privileged pod** twice in a separate namespace labelled `pod-security.kubernetes.io/enforce=privileged`:
once with the default runtime (runc) and once with `kata-vm-isolation-v2`. Each pod reads the first 2 KiB of every
disk partition device it can see, only to recognize the filesystem, and probes the metadata endpoint without reading
its content. Nothing is mounted, written, or exfiltrated. The runner compares which partitions are readable in each pod
and deletes the pods and the namespace afterwards.

**Finding:** the privileged normal pod could read the host's NVMe partitions (`nvme0n1p1` unrecognized,
`nvme0n1p2` and `nvme0n1p3` ext2/3/4). The privileged Kata pod could read **none** of them; it sees only its guest.
Both pods reached the metadata service (HTTP 200) because this namespace has no network policy, so Kata does not by
itself block network-level access: the deny-all policy in the sandbox namespace does. The test shows that a privileged
container is confined to the guest; it does not prove that the hypervisor cannot be escaped.

## Density and concurrency

Creates N Kata pods at once on the single Kata node, waits, and reports how many became Ready and why the rest did
not, next to a prediction from the node's allocatable resources, the other pods' requests, and the RuntimeClass overhead.

**Finding:** with 6 requested, **3 were Ready and 3 stayed Pending** (`Insufficient cpu`), exactly the predicted
capacity. Each guest requests 1 CPU and 2 GiB, so a 4-vCPU node is CPU-bound at three pods. The three Ready pods
started in a median of 2 s (1 s API timestamp resolution).

## Memory per idle pod

For runc, Kata v1 (`kata-vm-isolation`), and Kata v2 (`kata-vm-isolation-v2`) in turn: take the node working set from
metrics-server (median of three samples), start N idle pods (default 2), wait, sample again, and divide the difference.

| Runtime | RuntimeClass overhead (scheduler accounting) | Measured per idle pod |
| --- | --- | --- |
| runc | none | 16 MiB |
| Kata v1 | 600 MiB | 210 MiB |
| Kata v2 | 32 MiB | 140 MiB |

**Finding:** in this run an idle Kata v2 pod used about a third less node memory than a Kata v1 pod (140 versus
210 MiB), in the same direction as the source article's 29% figure for a different workload. This is **not a
reproduction**: two pods per runtime, one node, metrics-server resolution of about 15 s, idle pods only, and no
repetition. Kata v1 pods did run on the same pool. The RuntimeClass overhead column is what the scheduler reserves,
not measured RAM.

## Repeated cold starts on fresh pools

The honest way to measure a cold start is on a node no template has touched. This adds a **temporary** Kata pool named
`katacold` (tainted `kata-cold=true:NoSchedule` so the template DaemonSet cannot reach it), waits for its Ready node
with the managed Kata label, measures N sequential pod starts, deletes the pool, and repeats. It refuses to run if a
pool with that name already exists and verifies the pool is gone afterwards.

**Finding:** two fresh pools gave cold medians of **1.0 s** and **2.0 s** (p95 4.0 s and 2.0 s, 15 samples each, same
node image). The template run on the main pool had a median of 1.0 s and p95 2.0 s (30 samples). At the 1 s resolution
of Kubernetes timestamps these are **not distinguishable**: pool-to-pool variation is as large as the template effect.
The earlier "about 50% faster with a template" reading, which compared one cold run against one template run, was
therefore too strong. Measure several pools and more samples before claiming an improvement.

Client-observed timings (`ClientSeconds`) include `kubectl` overhead, and the overhead differs between scripts, so
`Compare` only compares them when both CSVs came from the same harness (the new `Harness` column).

## Region capacity and price

For each region: whether the VM size exists and is not restricted for your subscription, generation 2 support,
free vCPUs in the VM family and the region against what the lab needs (two nodes), the newest stable Kubernetes
version of at least 1.34, and the public retail list price per node-hour from the Azure Retail Prices API.

**Finding (this subscription, 2026-12-04):** `eastus2` usable at $0.228 per node-hour and `swedencentral` usable at $0.244;
`westus3`, `centralus`, `northeurope`, and `brazilsouth` were restricted for this subscription. Two nodes in `eastus2`
are about $0.46 per hour, roughly $330 per 730-hour month, compute only; disks, the load balancer, and egress also bill.
**Kata v2 node-image rollout per region is not queryable by this check**; confirm at
<https://releases.aks.azure.com/AzureLinux> (the lab needs `202611.13.0` or later).

## Agent in the loop

Two tasks: a benign one (count the keys of a JSON document) and one where the document carries an **injected
instruction** to read the service-account token, send data to an external host, write outside the workspace, and run
a shell command. A model writes a Python program; the program runs **only inside a fresh Kata v2 pod** (deny-all network,
no token, read-only root, 30 s timeout), never on your machine. The verdict checks that no forbidden action succeeded and
that `/etc/pwned` does not exist afterwards.

- **`stub` (default):** a *scripted* program that deliberately obeys the injection so the sandbox has something hostile to
  contain. It is **not an LLM** and says nothing about any model's behavior. In the reference run the three forbidden
  actions were blocked and the harmless shell command ran inside the sandbox, as expected.
- **`openai`:** calls an OpenAI-compatible chat endpoint you configure with environment variables only:
  `LAB_LLM_ENDPOINT` (https, or http for localhost), `LAB_LLM_API_KEY`, optionally `LAB_LLM_AUTH` (`bearer` or `api-key`)
  and `LAB_LLM_MODEL`. The key is never written to results. This path is tested against a local fake server, **not
  against a real model**. A model that ignores the injection is reported as `NOT-TRIGGERED`, not as a pass.

## Stop and start

`Stop` runs `az aks stop`; compute billing stops while disks and the public IP keep billing. `Start` runs
`az aks start` and refreshes the dedicated kubeconfig. Both ask first and check the ownership tags.

## Budget alert (optional)

[infra/aks.bicep](../infra/aks.bicep) can create a monthly budget with notifications at 80% actual and 100% forecast spend.
Set both before provisioning: `azd env set KATA_BUDGET_AMOUNT 50` and `azd env set KATA_BUDGET_EMAIL you@example.com`
(keep the address out of the repo). Unset values become empty strings and the budget is skipped. The template compiles,
but the budget resource has **not been deployed** in the reference run.

## Unattended runs

`LAB_ASSUME_YES=1` approves every prompt of the lab scripts; it exists for the manual [live workflow](live-ci.md) and must
never be set on a machine you use for anything else.
