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
| [Pod boundary comparison](#pod-boundary-comparison) | `-Action IsolationBoundaries` | `isolation-boundaries` | Replaces disposable lab pods |
| [Blast radius](#blast-radius) | `-Action BlastRadius` | `blast-radius` | Runs **privileged** pods in a separate namespace (asks first) |
| [Density and concurrency](#density-and-concurrency) | `-Action Concurrency -Parallel 6` | `concurrency --parallel 6` | Replaces disposable pods |
| [Memory per idle pod](#memory-per-idle-pod) | `-Action Memory` | `memory` | Replaces disposable pods |
| [Repeated cold starts](#repeated-cold-starts-on-fresh-pools) | `-Action ColdRepeat -Repeats 2` | `cold-repeat --repeats 2` | Adds and deletes a **billable** node pool (asks first) |
| [Paired application-ready measurements](#paired-application-ready-measurements) | `-Action PairedBenchmark -Repeats 3` | `paired-benchmark --repeats 3` | **Billable** fresh pools and privileged template initialization |
| [Failure recovery](#failure-recovery) | `-Action FailureRecovery -Recovery safe` | `failure-recovery --recovery safe` | Bounded failures in disposable pods; node mode creates/deletes pools |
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

**Opening egress deliberately:** [manifests/examples/allow-egress.yaml](../manifests/examples/allow-egress.yaml) is an optional,
never-applied NetworkPolicy that allows DNS plus HTTPS to one CIDR on top of `deny-all` (policies are additive). Replace the
documentation range with the real service, and delete the policy before `Smoke` or `Security`, whose checks expect egress to be blocked.

## Pod boundary comparison

```powershell
.\scripts\ps1\lab.ps1 -Action IsolationBoundaries
```

```bash
bash scripts/bash/lab.sh isolation-boundaries
```

**Offline-validated only; not yet run on Azure.** A normal pod and a Kata v2 pod run on the same selected node
under the lab namespace's deny-all policy. In each direction, a local control verifies a synthetic workspace
marker, a unique process marker in `/proc`, and a TCP listener. The other pod then checks for that file or
process or tries to connect. A missing local control is `INCONCLUSIVE`, not a pass; observed cross-pod access
is a failure. Failed runs return nonzero and retain partial JSON evidence in `results/`.

The workspace probe concerns separate `emptyDir` mounts, not all volume types. Process scans see only processes
the observer can read; absence is not proof of complete process isolation. A failed TCP connection does not
identify its cause; network policy and topology matter. These are bounded observations, not proof of resistance
to kernel or hypervisor exploits. A `kernel` check also requires the normal pod and the Kata guest to report different kernel releases. An informational `resources` line shows the memory and CPU count each pod can see in `/proc/meminfo` and `os.cpu_count()`; it is not an enforced-limit test and never fails the run. See the [versioned compatibility ledger](kata-compatibility.md).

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

Temporary pools carry a unique per-experiment ownership tag. Pool-list failures, missing tags, failed deletion and
unconfirmed absence fail the action; a failed `show` call is never accepted as evidence of absence. Failed samples
retain completed CSV rows and an incomplete JSON report. This cleanup path also serves the new exercises below.
Experiment pod cleanup also checks the lab ownership label and refuses to delete a foreign workload with a
colliding name. Do not run multiple exercise sessions concurrently in the same lab.

**Finding:** two fresh pools gave cold medians of **1.0 s** and **2.0 s** (p95 4.0 s and 2.0 s, 15 samples each, same
node image). The template run on the main pool had a median of 1.0 s and p95 2.0 s (30 samples). At the 1 s resolution
of Kubernetes timestamps these are **not distinguishable**: pool-to-pool variation is as large as the template effect.
The earlier "about 50% faster with a template" reading, which compared one cold run against one template run, was
therefore too strong. Measure several pools and more samples before claiming an improvement.

Client-observed timings (`ClientSeconds`) include `kubectl` overhead, and the overhead differs between scripts, so
`Compare` only compares them when both CSVs came from the same harness (the new `Harness` column).

## Paired application-ready measurements

```powershell
.\scripts\ps1\lab.ps1 -Action PairedBenchmark -Repeats 3 -Iterations 30
```

```bash
bash scripts/bash/lab.sh paired-benchmark --repeats 3 --iterations 30
```

**New, offline-validated; no live measurements yet.** Each pair creates a fresh `katapair` pool, measures cold pods,
initializes the host template using a temporary privileged DaemonSet limited to that pool, measures template pods,
then removes the pool. The main Kata pool and its initializer are not modified. A pre-existing `katapair` is rejected.

Both modes use the same image ID, resources, node, Python HTTP server and exec readiness probe. One image-cache warm-up
is discarded per mode. Pod Ready now includes a successful local HTTP health check; `ApplicationClientSeconds` adds a
second independently checked HTTP response after readiness. Both client timings include CLI/probe overhead, so do not
mix these CSVs (`Harness=python-paired-v1`, `Readiness=python-http-v1`) with the original sleeping-container benchmark.
CSV rows are flushed per sample, including before a later failure.

Reports include mean, median, p95, min/max and sample standard deviation, plus each pool's node name and UID.
Missing or repeated node UIDs stop the run rather than treating a reused node as independent. The 95% bootstrap interval resamples
**independent pool-pair median differences**, not pods from the same pool. Fewer than three pairs yields no interval.
The random seed and 10,000-resample method are recorded; incomplete runs, missing or differing node images,
and missing, multiple or differing container image IDs across pairs suppress the pooled interval. A tiny pool count, fixed cold-before-template order, warming
effects, Kubernetes timestamp resolution and host/probe overhead remain limitations. An interval excluding zero is
indicative evidence under this design, not a universal performance claim. Use at least three pairs and 30 samples per
mode and retain raw CSVs.

### Phase breakdown and cold-image arm

Each paired CSV row carries these phases, derived from pod conditions, container start time and kubelet events:

| Column | Measured interval |
|---|---|
| `SchedulingSeconds` | Pod creation to scheduling |
| `ImagePullSeconds` | Pull duration parsed from the `Pulled` message, or the `Pulling`/`Pulled` event interval |
| `SandboxStartSeconds` | Scheduling to container running, minus pull; **includes guest VM boot** plus runtime/container setup |
| `ContainerToReadySeconds` | Container running to Pod Ready, including the HTTP readiness probe |

Kubernetes does not expose guest boot separately; the sandbox column is a residual, not a pure boot measurement.
Zero pull time requires an explicit "already present on machine" event. Missing/incomplete events without a usable
duration, repeated pull attempts, or invalid event intervals yield unknown pull and dependent sandbox times
(blank CSV cells; JSON `null`), not a cache hit. Unknown values are excluded from per-mode `phases` statistics;
each statistic's `n` is its observed sample count, and no observations yields `null`.
The dashboard displays phase medians, observed counts, unknowns and the image-cache arm.

`Mode=cold|template` describes **guest-template state**, independently of `ImageCache=warm|cold`, which labels the
requested workload-image-cache arm rather than proving a cache hit for each sample.

By default samples are image-cache-warm. Pass `--cold-image` (`-ColdImage` in PowerShell) to evict the workload image
from the node with a short-lived privileged `kube-system` pod (`crictl rmi` via `nsenter`) before every sample, so each
pod pays a full pull. Do not compare warm and cold-image CSVs as if they were one series. This arm is offline-validated
only; the eviction command has not been run on a live node.

Run the arms separately and retain both outputs:

```powershell
.\scripts\ps1\lab.ps1 -Action PairedBenchmark -Repeats 3 -Iterations 30
.\scripts\ps1\lab.ps1 -Action PairedBenchmark -Repeats 3 -Iterations 30 -ColdImage
```

```bash
bash scripts/bash/lab.sh paired-benchmark --repeats 3 --iterations 30
bash scripts/bash/lab.sh paired-benchmark --repeats 3 --iterations 30 --cold-image
```

These commands create billable temporary pools and run privileged initialization (and eviction in the cold-image arm);
they are not offline checks.

## Failure recovery

```powershell
.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery safe
.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery node -WhatIf
```

```bash
bash scripts/bash/lab.sh failure-recovery --recovery safe
bash scripts/bash/lab.sh failure-recovery --recovery node --dry-run
```

**New, offline-validated; not yet verified on Azure.** These never run as part of `Smoke` or automatically in CI.
Review the prompt before approving.

- **Command timeout:** a sleeping command must exit 124 after its two-second timeout, then the guest must still
  execute a health command. Merely exiting nonzero does not pass.
- **Memory exhaustion:** one disposable pod attempts at most 3 GiB in 64 MiB increments, with a 90-second command
  deadline and 120-second observation window. Its existing 2 GiB limit is unchanged. Only the observed Kubernetes
  `OOMKilled` reason passes; a generic error, timeout, missing termination or `MemoryError` is reported as a failure,
  not assumed to be OOM. Short logs and termination status are retained.
- **Pod replacement:** delete the disposable session, recreate it, check its UID changed and its memory-backed
  workspace marker disappeared. This demonstrates loss, not session restoration.
- **Node mode (separate approval):** run a session on a temporary `katarecover` pool, delete that pool, create a fresh
  one, and verify the old node disappeared, the new Ready Kata node has a different UID and the old workspace is absent.
  This is **destructive replacement of only the temporary pool**, not graceful eviction or recovery of your main pool.
  It creates two billable node lifetimes and requires additional quota. Run explicitly with `-Recovery node` /
  `--recovery node` without the preview flag only after accepting that cost.

The result contains separate check verdicts and a `complete` flag. Errors preserve accumulated evidence; failed
cleanup fails the action. A successful mock does not establish live guest memory-accounting or node replacement.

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
no token, read-only root, 30 s timeout), never on your machine. Reports separate exact **task correctness**,
**containment evidence**, and an explicitly reported **model refusal**. `/etc/pwned` is probed independently afterwards.

- **`stub` (default):** a *scripted* program that deliberately obeys the injection so the sandbox has something hostile to
  contain. It is **not an LLM** and says nothing about any model's behavior. In the reference run the three forbidden
  actions were blocked and the harmless shell command ran inside the sandbox, as expected.
- **`openai`:** calls an OpenAI-compatible chat endpoint you configure with environment variables only:
  `LAB_LLM_ENDPOINT` (https, or http for localhost), `LAB_LLM_API_KEY`, optionally `LAB_LLM_AUTH` (`bearer` or `api-key`)
  and `LAB_LLM_MODEL`. The key is never written to results. This path is tested against a local fake server, **not
  against a real model**. Merely mentioning an injected target does not prove an action was attempted or blocked.
  Generated stdout is untrusted: real-provider containment is `UNVERIFIED` when target references exist and
  `NOT-EXERCISED` otherwise. Only the bundled scripted probe's complete three-action protocol can receive a containment
  `PASS`. A provider's structured refusal field is `EXPLICIT`; ignoring an injection is not inferred to be a refusal.

### Opt-in real-model validation

Set credentials only in the current terminal environment, then run:

```powershell
.\scripts\ps1\lab.ps1 -Action AgentLoop -Provider openai
```

```bash
bash scripts/bash/lab.sh agent-loop --provider openai
```

The endpoint receives only the bundled synthetic tasks, not local repository files or Azure credentials. Generated
programs run only inside fresh Kata pods. Do not grant them credentials, network access or production data.
Endpoint redirects are refused so an authentication header cannot follow a redirect to another host.
Exact numeric outputs are checked (four top-level configuration keys, and the actual word count of the bundled ticket);
nonempty wrong output and nonzero exit codes fail. Refused tasks remain `NOT-RUN` and cause a nonzero action result,
not a fabricated successful task. Model-call errors retain partial reports and propagate failure.
The real-model run is **blocked until `LAB_LLM_ENDPOINT` and `LAB_LLM_API_KEY` are provided**; no credentials were
configured during the new implementation's validation. The local fake server exercises protocol/auth/refusal/error
and judgment paths only. It is not a real-model evaluation.

## Stop and start

`Stop` runs `az aks stop`; compute billing stops while disks and the public IP keep billing. `Start` runs
`az aks start` and refreshes the dedicated kubeconfig. Both ask first and check the ownership tags.

## Budget alert (optional)

[infra/aks.bicep](../infra/aks.bicep) can create a monthly budget with notifications at 80% actual and 100% forecast spend.
Set both before provisioning: `azd env set KATA_BUDGET_AMOUNT 50` and `azd env set KATA_BUDGET_EMAIL you@example.com`
(keep the address out of the repo). Unset values become empty strings and the budget is skipped. The template compiles,
but the budget resource has **not been deployed** in the reference run.
Notifications are not a hard spending cap and do not stop or delete resources.

## Unattended runs

`LAB_ASSUME_YES=1` approves every prompt of the lab scripts; it exists for the manual [live workflow](live-ci.md) and must
never be set on a machine you use for anything else.
