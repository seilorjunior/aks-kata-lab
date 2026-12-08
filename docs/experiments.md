# Experiments, methods, and what they found

These actions go beyond the smoke test. Each one runs through the shared, unit-tested Python module
[demo/experiments.py](../demo/experiments.py), so PowerShell and Bash behave identically. Both shells handle the
approval prompt, the recorded lab state, and the runtime/ownership checks first; the Python code then talks to
`kubectl` and `az`. Results are written to `results/<experiment>-<timestamp>.json` and appear on the
[dashboard](../README.md#dashboard).
For standalone synthetic multi-agent examples and their evaluation metrics, see
[agent-evaluation.md](agent-evaluation.md); that suite uses fake read-only tools and no cluster.

**Reference run:** one disposable cluster in `eastus2`, Kubernetes 1.37, Azure Linux Kata node image
`202611.13.0`, two `Standard_D4ads_v6` nodes, run on 2026-12-04. Historical findings below apply to that one
cluster, not a general claim; newer exercises explicitly marked offline-only have no live results yet.
Kata v2 is a public preview and behavior may change; see [preview-watch.md](preview-watch.md).

| Experiment | PowerShell | Bash | Changes anything? |
| --- | --- | --- | --- |
| [Sandbox-policy checks](#sandbox-policy-checks) | `-Action Security` | `security` | Replaces the lab's disposable pods |
| [Pod boundary comparison](#pod-boundary-comparison) | `-Action IsolationBoundaries` | `isolation-boundaries` | Replaces disposable lab pods |
| [Blast radius](#blast-radius) | `-Action BlastRadius` | `blast-radius` | Runs **privileged** pods in a separate namespace (asks first) |
| [Density and concurrency](#density-and-concurrency) | `-Action Concurrency -Parallel 6` | `concurrency --parallel 6` | Replaces disposable pods |
| [Memory per idle pod](#memory-per-idle-pod) | `-Action Memory` | `memory` | Replaces disposable pods |
| [Repeated cold starts](#repeated-cold-starts-on-fresh-pools) | `-Action ColdRepeat -Repeats 2` | `cold-repeat --repeats 2` | Adds and deletes a **billable** node pool (asks first) |
| [Paired application-ready measurements](#paired-application-ready-measurements) | `-Action PairedBenchmark -Repeats 3` | `paired-benchmark --repeats 3` | **Billable** fresh pools and privileged template initialization |
| [Randomized performance study](#randomized-performance-study) | `-Action PerformanceStudy -Repeats 3` | `performance-study --repeats 3` | **24 billable pools per image** at three repeats; privileged template/cache helpers |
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

### Randomized performance study

`PerformanceStudy` / `performance-study` adds a separate, versioned `python-study-v1` harness.
It is **offline-tested only**; do not interpret synthetic samples as performance measurements.
The existing paired benchmark and its output format remain available.

```powershell
.\scripts\ps1\lab.ps1 -Action PerformanceStudy -Repeats 3 -Iterations 30 -Parallel 3 -Seed 0
```

```bash
bash scripts/bash/lab.sh performance-study --repeats 3 --iterations 30 --parallel 3 --seed 0
```

**Cost and privileges:** each image needs **8 fresh pools per repeat**, one at a time:
guest cold/template x workload-image-cache warm/cold x exec/HTTP readiness.
The command above therefore creates and deletes **24 billable pools** for the default image.
It measures sequential submissions and bounded bursts on each pool; `Iterations` is the sample count
**per load level**, not per pool overall. Three parallel pods keep the existing 1-CPU/2-GiB requests,
2-CPU/2-GiB limits, managed runtime, non-root security context and deny-all namespace policies.
Do not run another exercise concurrently. Existing ownership, cost and privileged-step approvals apply.
A pre-existing `katastudy` pool is refused, and owned pools are removed and their absence verified.
The study must not use a different current kubectl context when the lab's recorded kubeconfig/state is missing.

#### What the study controls

- Each guest treatment gets a **different fresh node**, rather than always measuring cold then template on one node.
  Blocks and treatment order are randomized with a recorded seed; every repeat covers the full matrix.
  Node UIDs must be unique. At least three independent pool pairs are needed for the descriptive bootstrap interval.
  The interval resamples repeat-block pool-median differences, never individual pods. Failure, incomplete blocks,
  unverified cache evidence, or changing node/container images suppress it. Separate fresh pools add host variance;
  randomized order reduces systematic order bias, but does not remove all environmental effects.
- A discarded application warm-up precedes samples in each trial. Before **every batch**, a short-lived privileged
  host-runtime helper checks the CRI image listing. Warm batches require the workload digest to be present;
  cold batches remove only the workload image reference and verify it is absent from that listing.
  Only helpers on the temporary node run privileged. No shared layer/content directory is deleted.
- A cold batch must also have a workload `Pulling`/`Pulled` event pair; a warm batch must have explicit cached-image
  events for every sample. Missing/ambiguous evidence makes the study's evidence check fail, without discarding data.
  Cold bursts share the initial cache state: some pods may reuse an image pulled by another pod in that burst.
  **Reference absence plus a pull event does not prove a full network download.** Shared layers, the base node image,
  registry caches and runtime behavior can still affect pulls. Fully layer-cold claims require additional supported
  transfer/content evidence; the study deliberately does not purge a shared runtime store to manufacture that claim.
- Both probe arms run the same small standard-library Python HTTP server, listening on the pod interface.
  The exec arm starts Python for each readiness check; the HTTP arm uses a kubelet HTTP GET instead.
  No Service, ingress, host networking, public endpoint or NetworkPolicy exception is added.
  HTTP-probe compatibility with this managed preview still needs a live check; failure stops the study with partial
  evidence instead of silently falling back to exec. Every Ready sample gets an additional local HTTP verification,
  **after** the recorded batch readiness duration.

#### Image and registry comparison

Use `-Images` / `--images` with one to three **distinct digest-pinned, Python-compatible** images to replace the
default image list. References are kept separate in reports; the study never silently substitutes an image.
For example, compare the lab's slim image with this smaller Alpine candidate:

```powershell
$images = 'python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e,python:3.15-alpine@sha256:0f9552bb28711333da16915ec146f5e6bb44a7fdac9ced15dc17c2e0206346dd'
.\scripts\ps1\lab.ps1 -Action PerformanceStudy -Images $images -Repeats 3 -Iterations 30 -Parallel 3
```

```bash
images='python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e,python:3.15-alpine@sha256:0f9552bb28711333da16915ec146f5e6bb44a7fdac9ced15dc17c2e0206346dd'
bash scripts/bash/lab.sh performance-study --images "$images" --repeats 3 --iterations 30 --parallel 3
```

This two-image example requires **48 pool lifecycles**, not 24.
The Alpine tag's index digest was checked against the public Docker Hub tag API on 2026-12-07;
its listed Linux amd64 compressed image size was 19,670,553 bytes. This is registry metadata,
**not** proof of live AKS compatibility, a measured download size, or faster application readiness.
Alpine uses musl rather than glibc: test the actual application's native dependencies before adopting it.
To test registry locality, provide an approved same-region registry copy pinned to a verified digest,
with pull permissions already configured. The study does not provision registries, copy private code/images,
change identities, or grant access automatically. Do not compare images that accidentally change application behavior.

#### Evidence and interpretation

Raw CSV rows and a JSON report are retained, including partial runs. The dashboard adds the study summary and
calibration tables. The report records the checked-out commit SHA, event SHA when available, worktree dirty state
(including untracked files), GitHub run
ID/attempt, region, AKS Kubernetes version, VM size and node image. JSON records the exact image list, repeat count,
iterations, parallelism, seed and comparison method; CSV rows repeat the run metadata so a standalone CSV remains
traceable. An unavailable Git identity is recorded as unknown rather than guessed.

Reports distinguish:

- Pod creation-to-Ready p50/p95, failures, independent pool-median counts and descriptive phase statistics.
- Batch submission duration and client-observed ready duration; submission is bounded but uses sequential kubectl
  create calls, not simultaneous API requests. Throughput is successful pods divided by that client duration,
  so it includes client/API overhead. A zero-duration batch has unavailable throughput and is omitted from throughput
  summaries. The final smaller batch is recorded with its actual requested size.
- Application import/server-bind duration from an application-local monotonic clock (`ApplicationInitSeconds`).
  It excludes interpreter startup, guest boot and the subsequent readiness-probe interval.
- Five post-start calibration execs per trial, each reporting in-guest HTTP time and outer exec round-trip time.
  Their difference includes kubectl/API/exec, Python startup and serialization; it is **not pure probe CPU overhead**
  and is not subtracted from startup timings. The HTTP probe arm avoids launching Python on every readiness check.
- Before/after node CPU/memory snapshots and pressure conditions. Missing metrics-server is recorded explicitly.
  Snapshots are coarse observations, not peak memory or continuous contention traces.
- `SandboxReadySeconds`, when `PodReadyToStartContainers` and scheduling timestamps are available. This covers
  sandbox/network setup and is **not guest boot alone**. `GuestBootSeconds` remains blank and the JSON explicitly
  reports guest boot as unmeasured: no verified managed-runtime guest-only tracing source is wired into the lab.
  Do not enable unsupported host runtime tracing/configuration or weaken isolation just to fill that column.
  See [Kubernetes pod conditions](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/#pod-conditions)
  and [the managed runtime's documented controls](https://learn.microsoft.com/azure/aks/use-pod-sandboxing).

Optimize only the dominant measured component: smaller/local images for pull-heavy runs, the HTTP probe arm when
exec overhead is material and live compatibility is established, and preinitialized guests only when independent
pool evidence supports their benefit. Do not lower guest resources, skip readiness checks or weaken policy to
produce a faster number. No performance gain is asserted until live evidence has been collected.

## Failure recovery

```powershell
.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery safe
.\scripts\ps1\lab.ps1 -Action FailureRecovery -Recovery node -WhatIf
```

```bash
bash scripts/bash/lab.sh failure-recovery --recovery safe
bash scripts/bash/lab.sh failure-recovery --recovery node --dry-run
```

**New, offline-validated; not yet verified on Azure.** They are opt-in in the protected
[live workflow](live-ci.md): boundary and safe-recovery probes do not create extra pools; node recovery requires a
separate `live-azure-node-recovery` environment approval.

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
- **`foundry`:** invokes two Foundry prompt agents, one per task, with Microsoft Entra authentication. They write code;
  the workstation sends that code to the same isolated Kata pods. The pods receive neither Foundry credentials nor
  network access. The Foundry integration has not been validated against a live service.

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
Endpoint redirects are refused so an authentication header cannot follow a redirect to another host. Each real-model
run is capped at exactly two requests, 512 completion tokens per request and 64 KiB per response, with no retries.
Those are request-side limits plus response-size enforcement; providers that do not report token usage cannot be
independently checked for actual token consumption.
Exact numeric outputs are checked (four top-level configuration keys, and the actual word count of the bundled ticket);
nonempty wrong output and nonzero exit codes fail. Refused tasks remain `NOT-RUN` and cause a nonzero action result,
not a fabricated successful task. Model-call errors retain partial reports and propagate failure.
For Azure, use the separate **Protected real-model evaluation** manual workflow. It requires the `live-model-evaluation`
environment to have required reviewers and its own Azure federated credential subject. Store `LAB_LLM_API_KEY` only as
an environment secret there; set `LAB_LLM_ENDPOINT`, `LAB_LLM_AUTH`, and `LAB_LLM_MODEL` as environment variables.
The key is exposed only to endpoint validation and the model step, never to the build, provisioning or artifact steps.
The endpoint receives the bundled synthetic tasks only. No credentials were available during this implementation's
validation; the local fake server exercises protocol/auth/refusal/error and judgment paths, not a real model.

The `openai` run is blocked until `LAB_LLM_ENDPOINT` and `LAB_LLM_API_KEY` are provided; no credentials were
configured during the local validation. The fake server does not represent a real-model evaluation.

For the separate offline-first multi-agent evaluation, including its **Azure AI Foundry chat-completions** option,
synthetic-only tool boundary, environment configuration, cost limits, and troubleshooting, see
[agent-evaluation.md](agent-evaluation.md). That provider is a local chat-completions loop, not Foundry's managed
Agent Service, and it does not connect to AKS.

### Foundry prompt agents

This opt-in path requires a deployed lab, an **existing dedicated** Foundry project and compatible deployed model,
the `Foundry User` role (or equivalent) on the project, and Azure CLI authentication. It does not create the Foundry
project or model. The two agents, `kata-v2-config-agent` and `kata-v2-ticket-agent`, receive only the bundled
synthetic tasks and have no tools configured. The Foundry call originates on the workstation, not in the sandbox;
the generated program is executed only in a fresh Kata pod. Do not send sensitive data. Foundry service retention
and model charges apply separately from AKS charges.

The explicit agent deployment command creates both agents or a new version of a lab-owned agent when its model,
instructions or tools differ. An existing agent without the lab's ownership metadata is never changed or invoked.
An interrupted deployment can leave one agent created; retry the command. Do not share the project with unrelated
workloads: metadata is a collision guard, not an authorization boundary.

PowerShell:

```powershell
python -m pip install -r requirements-foundry.txt
az login
$env:AZURE_AI_PROJECT_ENDPOINT = "https://<account>.services.ai.azure.com/api/projects/<project>"
$env:AZURE_AI_MODEL_DEPLOYMENT_NAME = "<deployed-model-name>"
python .\demo\agent_loop.py deploy-foundry
.\scripts\ps1\lab.ps1 -Action AgentLoop -Provider foundry
```

Bash:

```bash
python3 -m pip install -r requirements-foundry.txt
az login
export AZURE_AI_PROJECT_ENDPOINT="https://<account>.services.ai.azure.com/api/projects/<project>"
export AZURE_AI_MODEL_DEPLOYMENT_NAME="<deployed-model-name>"
python3 demo/agent_loop.py deploy-foundry
bash scripts/bash/lab.sh agent-loop --provider foundry
```

The invocation checks ownership, instructions and absence of tools, and pins the verified agent version. The report
identifies each agent but does not certify real-model containment or resistance to prompt injection. `azd down` deletes
the AKS lab resource group, **not** a Foundry project in a separate group; its agents and model deployment remain.
Foundry SDK requests do not follow redirects, so an endpoint must be the final HTTPS project URL.

## Stop and start

`Stop` runs `az aks stop`; compute billing stops while disks and the public IP keep billing. `Start` runs
`az aks start` and refreshes the dedicated kubeconfig. Both ask first and check the ownership tags.

## Budget alert (optional)

[infra/aks.bicep](../infra/aks.bicep) can create a monthly budget with notifications at 80% actual and 100% forecast spend.
Set both before provisioning: `azd env set KATA_BUDGET_AMOUNT 50` and `azd env set KATA_BUDGET_EMAIL you@example.com`
(keep the address out of the repo). Unset values become empty strings and the budget is skipped. The template compiles,
but the budget resource has **not been deployed** in the reference run. A negative amount or a positive amount without
an email now fails Bicep validation instead of silently omitting the budget.
Notifications are not a hard spending cap and do not stop or delete resources.

## Unattended runs

`LAB_ASSUME_YES=1` approves every prompt of the lab scripts; it exists for the manual [live workflow](live-ci.md) and must
never be set on a machine you use for anything else.
