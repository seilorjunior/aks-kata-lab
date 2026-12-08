"""Live experiments for the Kata v2 lab. Called by lab.ps1 / lab.sh, which handle approval and gating.

Usage: experiments.py EXPERIMENT [common options] [experiment options]
Experiments: security, blast-radius, concurrency, memory, cold-repeat, capacity, agent-loop
"""
import argparse
from contextlib import contextmanager
import csv
import json
import os
import re
import sys
import time
import uuid
import urllib.parse
import urllib.request

from labkit import (DEMO_DIR, Lab, LabError, SANDBOX_LABEL, add_common_arguments, cpu_millis, memory_mib, paired_interval,
                    parse_time, stats, timestamp, write_result)


def last_json(text):
    for line in reversed(text.strip().splitlines()):
        if line.startswith("{"):
            return json.loads(line)
    raise LabError("The probe printed no JSON result: " + text.strip()[-300:])


def is_ready(pod):
    return any(c["type"] == "Ready" and c["status"] == "True" for c in pod.get("status", {}).get("conditions", []))


# ---------------------------------------------------------------- security
def run_security(lab, args):
    guest = lab.build_pod("sec-guest", node=args.node)
    normal = lab.build_pod("sec-normal", runtime=None, node=args.node)
    names = ["sec-guest", "sec-normal"]
    lab.delete(names)
    try:
        for pod in (guest, normal):
            lab.create(pod)
        lab.wait_ready(names)
        script = (DEMO_DIR / "security-checks.py").read_text(encoding="utf-8")
        report = last_json(lab.exec("sec-guest", "python", "-B", "-", input_text=script).stdout)
        checks = report["checks"]
        control = last_json(lab.exec("sec-normal", "python", "-B", "-", input_text=script).stdout)
        control_workspace = next((c for c in control["checks"] if c["name"] == "workspace-size-bounded"), None)
        lab.exec("sec-guest", "sh", "-c",
                 "python -B -m http.server 8080 --bind 0.0.0.0 --directory /workspace >/dev/null 2>&1 &")
        lab.sleep(2)
        local = lab.exec("sec-guest", "python", "-B", "-c",
                         "import socket; socket.create_connection(('127.0.0.1', 8080), timeout=3)", check=False)
        address = lab.get_pod("sec-guest")["status"]["podIP"]
        remote = lab.exec("sec-normal", "python", "-B", "-c",
                          f"import socket; socket.create_connection(('{address}', 8080), timeout=3)", check=False)
        checks.append({"name": "ingress-blocked", "passed": local.returncode == 0 and remote.returncode != 0,
                       "detail": "listener works locally; another pod cannot reach it" if local.returncode == 0 and remote.returncode != 0
                       else f"local connect rc={local.returncode}, remote connect rc={remote.returncode}"})
    finally:
        lab.delete(names)
    enforced = [c for c in checks if not c.get("informational")]
    passed = all(c["passed"] for c in enforced)
    for item in checks:
        state = "PASS" if item["passed"] else ("INFO" if item.get("informational") else "FAIL")
        print(f"{state} {item['name']}: {item['detail']}")
    if control_workspace:
        print(f"INFO workspace-size-bounded (normal runc pod, control): {control_workspace['detail']}")
    ok = sum(1 for c in enforced if c["passed"])
    findings = sum(1 for c in checks if c.get("informational") and not c["passed"])
    print(f"Sandbox policy: {ok} of {len(enforced)} enforced checks passed" +
          (f"; {findings} informational finding (not a gate)" if findings else ""))
    write_result(args.results, "security", {"experiment": "security", "passed": passed, "kernel": report.get("kernel", ""),
                                            "checks": checks, "workspace_control_runc": control_workspace})
    return 0 if passed else 1


# ---------------------------------------------------------------- blast radius
def run_blast_radius(lab, args):
    namespace = "kata-lab-unsafe"
    lab.kubectl("apply", "-f", "-", ns=None, input_text=json.dumps({
        "apiVersion": "v1", "kind": "Namespace", "metadata": {
            "name": namespace, "labels": {**SANDBOX_LABEL, "pod-security.kubernetes.io/enforce": "privileged"}}}))
    pods = {"unsafe-runc": None, "unsafe-kata": "kata-vm-isolation-v2"}
    reports, errors = {}, {}
    script = (DEMO_DIR / "blast-radius.py").read_text(encoding="utf-8")
    try:
        for name, runtime in pods.items():
            pod = lab.build_pod(name, runtime=runtime, node=args.node, namespace=namespace, privileged=True)
            try:
                lab.create(pod)
                lab.wait_ready([name], namespace=namespace)
                reports[name] = last_json(lab.exec(name, "python", "-B", "-", namespace=namespace, input_text=script).stdout)
            except LabError as error:
                if name == "unsafe-runc":
                    raise
                errors[name] = str(error)
    finally:
        lab.delete(list(pods), namespace=namespace)
        lab.kubectl("delete", "namespace", namespace, "--wait=true", "--timeout=180s", "--ignore-not-found", ns=None,
                    check=False)
    runc, kata = reports.get("unsafe-runc", {}), reports.get("unsafe-kata", {})

    def readable(report):
        return {(d["name"], d["size_kb"]) for d in report.get("devices", []) if d["readable"]}

    host_disks, shared = readable(runc), readable(runc) & readable(kata)
    kata_exposed = bool(shared)
    if kata_exposed:
        verdict = "FAILED: the privileged Kata pod can read the same disk partitions as the host"
    elif host_disks:
        verdict = ("DEMONSTRATED: the privileged normal pod can read the host's disk partitions; the privileged Kata "
                   "pod sees only its own guest disks")
    else:
        verdict = "INCONCLUSIVE: the privileged normal pod could not read any host disk partition on this node layout"
    for label, report in (("Privileged normal pod (runc)", runc), ("Privileged Kata v2 pod", kata)):
        if not report:
            continue
        names = ", ".join(f"{d['name']} ({d['filesystem']})" for d in report.get("devices", []) if d["readable"]) or "none"
        print(f"{label}: readable disk partitions: {names}; metadata service: {report.get('metadata_service')}; "
              f"kernel {report.get('kernel')}")
    if not kata:
        print(f"Privileged Kata v2 pod could not run: {errors.get('unsafe-kata', 'unknown reason')}")
    print(verdict)
    write_result(args.results, "blast-radius", {
        "experiment": "blast-radius", "verdict": verdict, "runc": runc, "kata": kata, "kata_error": errors.get("unsafe-kata", ""),
        "host_partitions_readable_in_runc": len(host_disks), "same_partitions_readable_in_kata": len(shared)})
    return 1 if kata_exposed else 0


# ---------------------------------------------------------------- concurrency and density
def node_free_capacity(lab, args):
    info = lab.node_info()
    pods = json.loads(lab.kubectl("get", "pods", "-A", "--field-selector", f"spec.nodeName={args.node}", "-o", "json",
                                  ns=None).stdout)["items"]
    used_cpu = used_mem = 0
    for pod in pods:
        if pod["metadata"].get("labels", {}).get("lab-experiment"):
            continue
        for container in pod["spec"].get("containers", []):
            requests = container.get("resources", {}).get("requests", {})
            used_cpu += cpu_millis(requests.get("cpu", 0))
            used_mem += memory_mib(requests.get("memory", 0))
    alloc = info["allocatable"]
    return {"allocatable_cpu_m": cpu_millis(alloc.get("cpu", 0)), "allocatable_memory_mib": round(memory_mib(alloc.get("memory", 0))),
            "other_requests_cpu_m": used_cpu, "other_requests_memory_mib": round(used_mem), "node_image": info["image"],
            "kernel": info["kernel"]}


def runtime_overhead(lab, runtime_class):
    if not runtime_class:
        return {"cpu_m": 0, "memory_mib": 0}
    data = json.loads(lab.kubectl("get", "runtimeclass", runtime_class, "-o", "json", ns=None).stdout)
    fixed = data.get("overhead", {}).get("podFixed", {})
    return {"cpu_m": cpu_millis(fixed.get("cpu", 0)), "memory_mib": round(memory_mib(fixed.get("memory", 0)))}


def run_concurrency(lab, args):
    names = [f"conc-{i}" for i in range(args.parallel)]
    lab.delete(names)
    free = node_free_capacity(lab, args)
    template = lab.pod_template()["spec"]["containers"][0]["resources"]["requests"]
    overhead = runtime_overhead(lab, "kata-vm-isolation-v2")
    per_cpu = cpu_millis(template["cpu"]) + overhead["cpu_m"]
    per_mem = memory_mib(template["memory"]) + overhead["memory_mib"]
    predicted = int(min((free["allocatable_cpu_m"] - free["other_requests_cpu_m"]) // per_cpu,
                        (free["allocatable_memory_mib"] - free["other_requests_memory_mib"]) // per_mem))
    started = lab.now()
    try:
        for name in names:
            lab.create(lab.build_pod(name, node=args.node, labels={"lab-experiment": "concurrency"}))
        deadline = started + args.timeout
        while True:
            items = json.loads(lab.kubectl("get", "pods", "-l", "lab-experiment=concurrency", "-o", "json").stdout)["items"]
            ready = [p for p in items if is_ready(p)]
            if len(ready) == len(names) or lab.now() >= deadline:
                break
            lab.sleep(5)
        elapsed = lab.now() - started
        seconds = []
        for pod in ready:
            seconds.append(lab.start_seconds(pod["metadata"]["name"])[0])
        pending = []
        for pod in items:
            if not is_ready(pod):
                scheduled = next((c.get("message", "") for c in pod.get("status", {}).get("conditions", [])
                                  if c["type"] == "PodScheduled" and c.get("status") != "True"), "")
                pending.append({"pod": pod["metadata"]["name"], "reason": scheduled or pod.get("status", {}).get("phase", "")})
    finally:
        lab.delete(names)
    print(f"Requested {len(names)} concurrent Kata v2 pods: {len(ready)} Ready, {len(pending)} not Ready after {elapsed:.0f} s")
    if seconds:
        s = stats(seconds)
        print(f"Start time for the Ready pods (API timestamps): median {s['median']} s, max {s['max']} s")
    print(f"Per-pod scheduling cost (request + RuntimeClass overhead): {per_cpu} m CPU, {per_mem:.0f} MiB; "
          f"predicted capacity on this node: {predicted} pods")
    for item in pending[:3]:
        print(f"  not Ready: {item['pod']}: {item['reason'][:140]}")
    write_result(args.results, "concurrency", {
        "experiment": "concurrency", "requested": len(names), "ready": len(ready), "not_ready": len(pending),
        "wall_clock_seconds": round(elapsed, 1), "seconds_to_ready": stats(seconds), "predicted_max_pods": predicted,
        "per_pod_cpu_m": per_cpu, "per_pod_memory_mib": round(per_mem), "node": free, "not_ready_reasons": pending})
    return 0


# ---------------------------------------------------------------- memory
def node_memory_mib(lab, args):
    fields = lab.kubectl("top", "node", args.node, "--no-headers", ns=None).stdout.split()
    if len(fields) < 4:
        raise LabError("kubectl top node returned no memory figure; is metrics-server running?")
    return memory_mib(fields[3])


def sampled_memory(lab, args):
    values = []
    for index in range(3):
        if index:
            lab.sleep(args.sample_interval)
        values.append(node_memory_mib(lab, args))
    return sorted(values)[1]


def run_memory(lab, args):
    runtimes = [("runc", None), ("kata-v1", "kata-vm-isolation"), ("kata-v2", "kata-vm-isolation-v2")]
    rows = []
    for tag, runtime in runtimes:
        names = [f"mem-{tag}-{i}" for i in range(args.parallel)]
        row = {"name": tag, "runtime_class": runtime or "runc", "overhead": runtime_overhead(lab, runtime)}
        lab.delete(names)
        lab.sleep(args.settle)
        row["baseline_mib"] = round(sampled_memory(lab, args))
        try:
            for name in names:
                lab.create(lab.build_pod(name, runtime=runtime, node=args.node, labels={"lab-experiment": "memory"}))
            lab.wait_ready(names, timeout=240)
            lab.sleep(args.settle)
            row["after_mib"] = round(sampled_memory(lab, args))
            row["delta_mib"] = row["after_mib"] - row["baseline_mib"]
            row["per_pod_mib"] = round(row["delta_mib"] / len(names))
            row["status"] = "measured"
        except LabError as error:
            row["status"] = f"not measured: {str(error)[:160]}"
        finally:
            lab.delete(names)
        rows.append(row)
    for row in rows:
        detail = (f"{row['per_pod_mib']} MiB per idle pod (node {row['baseline_mib']} -> {row['after_mib']} MiB)"
                  if row["status"] == "measured" else row["status"])
        print(f"{row['name']:8} RuntimeClass overhead {row['overhead']['memory_mib']} MiB; {detail}")
    print("Node working set from metrics-server (about 15 s resolution); idle pods only; one node. "
          "RuntimeClass overhead is scheduler accounting, not measured RAM.")
    write_result(args.results, "memory", {"experiment": "memory", "pods_per_runtime": args.parallel, "runtimes": rows})
    return 0


# ---------------------------------------------------------------- repeated cold starts
COLD_TOLERATION = {"key": "kata-cold", "operator": "Equal", "value": "true", "effect": "NoSchedule"}
CSV_HEADER = ["Mode", "Iteration", "Node", "CreatedUtc", "ReadyUtc", "Seconds", "ClientSeconds", "NodeImage", "ImageID", "Harness"]


def pool_records(lab, args):
    return json.loads(lab.az("aks", "nodepool", "list", "-g", args.resource_group,
                             "--cluster-name", args.cluster, "-o", "json").stdout)


@contextmanager
def temporary_pool(lab, args, pool):
    if any(item["name"] == pool for item in pool_records(lab, args)):
        raise LabError(f"A node pool named {pool} already exists; inspect it before running this experiment.")
    owner = uuid.uuid4().hex
    try:
        lab.az("aks", "nodepool", "add", "-g", args.resource_group, "--cluster-name", args.cluster, "-n", pool,
               "--node-count", "1", "--node-vm-size", args.vm_size, "--os-sku", "AzureLinux",
               "--workload-runtime", "KataVmIsolation", "--node-taints", "kata-cold=true:NoSchedule",
               "--tags", f"kataExperimentOwner={owner}", "--mode", "User", "-o", "none", timeout=3600)
        yield wait_for_node(lab, pool)
    finally:
        records = [item for item in pool_records(lab, args) if item["name"] == pool]
        if records:
            if len(records) != 1 or (records[0].get("tags") or {}).get("kataExperimentOwner") != owner:
                raise LabError(f"Temporary pool {pool} ownership cannot be verified; deletion refused. Inspect Azure.")
            lab.az("aks", "nodepool", "delete", "-g", args.resource_group, "--cluster-name", args.cluster,
                   "-n", pool, timeout=3600)
            if any(item["name"] == pool for item in pool_records(lab, args)):
                raise LabError(f"Temporary pool {pool} still exists and bills. Inspect Azure and retain recovery evidence.")


def wait_for_node(lab, pool, timeout=900):
    deadline = lab.now() + timeout
    while lab.now() < deadline:
        items = json.loads(lab.kubectl("get", "nodes", "-l", f"kubernetes.azure.com/agentpool={pool}", "-o", "json",
                                       ns=None).stdout)["items"]
        for node in items:
            ready = any(c["type"] == "Ready" and c["status"] == "True" for c in node["status"]["conditions"])
            if ready and node["metadata"]["labels"].get("kubernetes.azure.com/kata-vm-isolation-v2") == "true":
                return node["metadata"]["name"], node["metadata"]["labels"].get("kubernetes.azure.com/node-image-version", "")
        lab.sleep(15)
    raise LabError(f"Node pool {pool} did not produce a Ready node with the managed Kata v2 label in time.")


def cold_samples(lab, args, node, image, repeat):
    rows = []
    path = args.results / f"cold-{timestamp()}-{repeat:02d}.csv"
    args.results.mkdir(parents=True, exist_ok=True)
    for iteration in range(args.iterations + 1):
        name = f"cold-{repeat}-{iteration}"
        pod = lab.build_pod(name, node=node, tolerations=[COLD_TOLERATION])
        started = lab.now()
        try:
            lab.create(pod)
            lab.wait_ready([name])
            client = lab.now() - started
            seconds, info = lab.start_seconds(name)
            if iteration > 0:
                ready = next(c["lastTransitionTime"] for c in info["status"]["conditions"] if c["type"] == "Ready")
                rows.append(["cold", iteration, node, info["metadata"]["creationTimestamp"], ready, seconds,
                             round(client, 3), image, info["status"]["containerStatuses"][0]["imageID"], "python-cold-repeat"])
                with path.open("w", newline="", encoding="utf-8") as stream:
                    writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
                    writer.writerow(CSV_HEADER)
                    writer.writerows(rows)
        finally:
            lab.delete([name])
    return rows


def run_cold_repeat(lab, args):
    summaries, complete = [], False
    try:
        for repeat in range(args.repeats):
            added = lab.now()
            with temporary_pool(lab, args, "katacold") as (node, image):
                provision = round(lab.now() - added)
                rows = cold_samples(lab, args, node, image, repeat)
                summary = {"repeat": repeat + 1, "node_image": image, "pool_ready_seconds": provision,
                           "stats": stats([r[5] for r in rows]), "client": stats([r[6] for r in rows])}
                summaries.append(summary)
                print(f"Fresh pool {repeat + 1}/{args.repeats}: median {summary['stats']['median']} s, "
                      f"p95 {summary['stats']['p95']} s over {summary['stats']['n']} samples")
        complete = True
    finally:
        write_result(args.results, "cold-repeat", {"experiment": "cold-repeat", "repeats": summaries,
                                                  "complete": complete})
    medians = [s["stats"]["median"] for s in summaries]
    if medians:
        print(f"Median of medians {sorted(medians)[len(medians) // 2]} s; range {min(medians)} to {max(medians)} s "
              f"across {len(medians)} fresh pool(s). Temporary pool deleted.")
    return 0


HEALTH_CODE = ("import urllib.request; "
               "r=urllib.request.urlopen('http://127.0.0.1:8080/', timeout=2); "
               "assert r.status == 200; print('APPLICATION_READY')")


def initialize_pool_template(lab, args, pool):
    manifest = json.loads(lab.kubectl("create", "--dry-run=client", "--validate=false",
                                      "-f", str(args.manifests / "template-init.yaml"), "-o", "json", ns=None).stdout)
    manifest["metadata"]["name"] = f"kata-lab-template-{pool}"
    manifest["spec"]["selector"]["matchLabels"] = {"app": manifest["metadata"]["name"]}
    manifest["spec"]["template"]["metadata"]["labels"]["app"] = manifest["metadata"]["name"]
    spec = manifest["spec"]["template"]["spec"]
    spec["nodeSelector"]["kubernetes.azure.com/agentpool"] = pool
    spec["tolerations"].append(COLD_TOLERATION)
    try:
        lab.kubectl("create", "-f", "-", ns=None, input_text=json.dumps(manifest))
        lab.kubectl("rollout", "status", f"daemonset/{manifest['metadata']['name']}", "--timeout=600s",
                    ns="kube-system", timeout=660)
    finally:
        lab.kubectl("delete", "daemonset", manifest["metadata"]["name"], "--ignore-not-found", "--wait=true",
                    ns="kube-system")


PHASE_COLUMNS = ["SchedulingSeconds", "ImagePullSeconds", "SandboxStartSeconds", "ContainerToReadySeconds"]
PULLED_DURATION = re.compile(r"\bin (?:(\d+(?:\.\d+)?)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?")


def event_time(event):
    value = event.get("eventTime") or event.get("lastTimestamp") or event.get("firstTimestamp")
    return parse_time(value) if value else None


def pulled_seconds(message):
    match = PULLED_DURATION.search(message or "")
    if not match or not any(match.groups()):
        return None
    minutes, seconds, millis = (float(g) if g else 0.0 for g in match.groups())
    return minutes * 60 + seconds + millis / 1000


def phase_timings(pod, events):
    """Split creation -> Ready into scheduling, image pull, sandbox start and container->Ready.

    Sandbox start still contains guest VM boot plus runtime/container setup; Kubernetes does not expose them separately.
    Only an explicit cached-image event yields 0 pull time; missing or ambiguous evidence yields None.
    """
    status = pod["status"]
    created = parse_time(pod["metadata"]["creationTimestamp"])

    def condition(kind):
        found = next((c["lastTransitionTime"] for c in status["conditions"]
                      if c["type"] == kind and c["status"] == "True"), None)
        return parse_time(found) if found else None

    scheduled, ready = condition("PodScheduled"), condition("Ready")
    running = (status.get("containerStatuses") or [{}])[0].get("state", {}).get("running", {}).get("startedAt")
    running = parse_time(running) if running else None
    pull = None
    pulled = [e for e in events if e.get("reason") == "Pulled"]
    pulling = [e for e in events if e.get("reason") == "Pulling"]
    if (len(pulled) == 1 and len(pulling) <= 1 and pulled[0].get("count", 1) == 1
            and all(e.get("count", 1) == 1 for e in pulling)):
        message = pulled[0].get("message", "")
        if "already present on machine" in message and not pulling:
            pull = 0.0
        else:
            pull = pulled_seconds(message)
        if pull is None and len(pulling) == 1 and pulling[0].get("count", 1) == 1:
            start, end = event_time(pulling[0]), event_time(pulled[0])
            pull = (end - start).total_seconds() if start and end and end >= start else None

    def gap(end, start):
        return None if end is None or start is None else round((end - start).total_seconds(), 6)

    start_gap = gap(running, scheduled)
    return dict(zip(PHASE_COLUMNS, [
        gap(scheduled, created),
        None if pull is None else round(pull, 6),
        None if start_gap is None or pull is None else round(max(start_gap - pull, 0.0), 6),
        gap(ready, running)]))


def pod_events(lab, name):
    result = lab.kubectl("get", "events", "--field-selector", f"involvedObject.name={name}", "-o", "json")
    return json.loads(result.stdout).get("items", [])


EVICT_IMAGE = "mcr.microsoft.com/azurelinux/base/core:3.0@sha256:d0364d7a968b9f88631fd0c84b007339d9598b5fcdb2e9bfda0a8c898f7ba742"


def evict_image(lab, node, image_ref, name):
    """Remove the workload image from the node's runtime cache so the next pod must pull it again."""
    script = ("nsenter --target=1 --mount --uts --ipc --net --pid --root=/proc/1/root --wd=/ -- /bin/bash -c "
              f"'crictl rmi {image_ref} || ! crictl inspecti {image_ref} >/dev/null 2>&1'")
    pod = {"apiVersion": "v1", "kind": "Pod",
           "metadata": {"name": name, "namespace": "kube-system", "labels": {"app.kubernetes.io/part-of": "kata-v2-lab"}},
           "spec": {"restartPolicy": "Never", "hostPID": True, "automountServiceAccountToken": False,
                    "nodeSelector": {"kubernetes.io/hostname": node}, "tolerations": [COLD_TOLERATION],
                    "containers": [{"name": "evict", "image": EVICT_IMAGE, "command": ["/bin/bash", "-ec", script],
                                    "securityContext": {"privileged": True, "runAsUser": 0}}]}}
    try:
        lab.kubectl("create", "-f", "-", ns="kube-system", input_text=json.dumps(pod))
        lab.kubectl("wait", "--for=jsonpath={.status.phase}=Succeeded", f"pod/{name}", "--timeout=180s",
                    ns="kube-system", timeout=240)
    finally:
        lab.kubectl("delete", "pod", name, "--ignore-not-found", "--wait=true", ns="kube-system")


def paired_samples(lab, args, node, image, repeat, mode):
    cold_image = getattr(args, "cold_image", False)
    path = args.results / f"{mode}-{timestamp()}-pair-{repeat:02d}.csv"
    args.results.mkdir(parents=True, exist_ok=True)
    rows = []
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=CSV_HEADER + ["ApplicationClientSeconds", "Readiness", "ImageCache", *PHASE_COLUMNS])
        writer.writeheader()
        for iteration in range(args.iterations + 1):
            name = f"pair-{mode}-{repeat}-{iteration}"
            pod = lab.build_pod(name, node=node, tolerations=[COLD_TOLERATION],
                                command=["python", "-u", "-m", "http.server", "8080", "--bind", "127.0.0.1",
                                         "--directory", "/workspace"])
            pod["spec"]["containers"][0]["readinessProbe"] = {
                "exec": {"command": ["python", "-B", "-c", HEALTH_CODE]},
                "periodSeconds": 1, "timeoutSeconds": 3, "failureThreshold": 300}
            if cold_image:
                evict_image(lab, node, pod["spec"]["containers"][0]["image"], f"evict-{mode}-{repeat}-{iteration}")
            started = lab.now()
            try:
                lab.create(pod)
                lab.wait_ready([name])
                client = lab.now() - started
                probe = lab.exec(name, "python", "-B", "-c", HEALTH_CODE)
                application = lab.now() - started
                if probe.stdout.strip() != "APPLICATION_READY":
                    raise LabError("Application readiness was not confirmed; partial CSV retained.")
                seconds, info = lab.start_seconds(name)
                if iteration:
                    ready = next(c["lastTransitionTime"] for c in info["status"]["conditions"]
                                 if c["type"] == "Ready" and c["status"] == "True")
                    row = dict(zip(CSV_HEADER, [mode, iteration, node, info["metadata"]["creationTimestamp"], ready,
                                                seconds, round(client, 6), image,
                                                info["status"]["containerStatuses"][0]["imageID"], "python-paired-v1"]))
                    row.update(ApplicationClientSeconds=round(application, 6), Readiness="python-http-v1",
                               ImageCache="cold" if cold_image else "warm",
                               **phase_timings(info, pod_events(lab, name)))
                    writer.writerow(row)
                    stream.flush()
                    rows.append(row)
            finally:
                lab.delete([name])
    return {"csv": path.name, "api": stats([r["Seconds"] for r in rows]),
            "client": stats([r["ClientSeconds"] for r in rows]),
            "application": stats([r["ApplicationClientSeconds"] for r in rows]),
            "phases": {column: stats([r[column] for r in rows if r[column] is not None]) for column in PHASE_COLUMNS},
            "image_ids": sorted({r["ImageID"] for r in rows})}


def run_paired_benchmark(lab, args):
    pairs, complete = [], False
    try:
        for repeat in range(args.repeats):
            with temporary_pool(lab, args, "katapair") as (node, image):
                node_data = json.loads(lab.kubectl("get", "node", node, "-o", "json", ns=None).stdout)
                node_uid = node_data.get("metadata", {}).get("uid")
                if not node_uid or any(pair["node_uid"] == node_uid for pair in pairs):
                    raise LabError("Fresh node identity is missing or repeated; independent pool comparison refused.")
                cold = paired_samples(lab, args, node, image, repeat, "cold")
                initialize_pool_template(lab, args, "katapair")
                template = paired_samples(lab, args, node, image, repeat, "template")
                if cold["image_ids"] != template["image_ids"]:
                    raise LabError("Image IDs changed between paired modes; comparison refused.")
                pairs.append({"repeat": repeat + 1, "node": node, "node_uid": node_uid, "node_image": image,
                              "cold": cold, "template": template,
                              "application_median_delta": round(
                                  template["application"]["median"] - cold["application"]["median"], 6)})
        complete = True
    finally:
        deltas = [pair["application_median_delta"] for pair in pairs]
        interval = paired_interval(deltas)
        if not complete:
            interval = {"low": None, "high": None, "reason": "Incomplete benchmark; pooled interval refused."}
        elif pairs and (any(not pair["node_image"] for pair in pairs) or
                      len({pair["node_image"] for pair in pairs}) > 1):
            interval = {"low": None, "high": None, "reason": "Node images missing or differ across pool pairs; pooled interval refused."}
        elif pairs and (any(len(pair["cold"]["image_ids"]) != 1 or "" in pair["cold"]["image_ids"] for pair in pairs) or
                        len({tuple(pair["cold"]["image_ids"]) for pair in pairs}) > 1):
            interval = {"low": None, "high": None, "reason": "Container image IDs missing or differ across pool pairs; pooled interval refused."}
        write_result(args.results, "paired-benchmark", {
            "experiment": "paired-benchmark", "complete": complete, "pairs": pairs,
            "image_cache": "cold" if getattr(args, "cold_image", False) else "warm",
            "pool_median_deltas": stats(deltas), "confidence_interval_seconds": interval,
            "limitations": "Cold precedes template on each node; order effects remain. Small pool count; "
                           "bootstrap interval is indicative, not proof. Client time includes kubectl/probe overhead."})
    print(f"Completed {len(pairs)} same-node cold/template pairs; 95% paired interval (seconds): {interval}")
    return 0


# ---------------------------------------------------------------- capacity
DEFAULT_REGIONS = "eastus2,westus3,centralus,northeurope,westeurope,swedencentral,uksouth,southcentralus"


def retail_price(region, size):
    query = (f"serviceName eq 'Virtual Machines' and armRegionName eq '{region}' and armSkuName eq '{size}' "
             "and priceType eq 'Consumption'")
    url = "https://prices.azure.com/api/retail/prices?$filter=" + urllib.parse.quote(query)
    with urllib.request.urlopen(url, timeout=20) as response:
        items = json.loads(response.read().decode("utf-8")).get("Items", [])
    prices = [i["retailPrice"] for i in items if i.get("unitOfMeasure") == "1 Hour"
              and "Windows" not in i.get("productName", "") and "Spot" not in i.get("skuName", "")
              and "Low Priority" not in i.get("skuName", "") and i.get("retailPrice", 0) > 0]
    return min(prices) if prices else None


def check_region(lab, args, region, price_lookup):
    row = {"region": region, "ok": False, "reason": ""}
    skus = json.loads(lab.az("vm", "list-skus", "--location", region, "--size", args.vm_size, "--all", "-o", "json").stdout)
    match = [s for s in skus if s.get("name") == args.vm_size and s.get("resourceType") == "virtualMachines"]
    if len(match) != 1:
        row["reason"] = "VM size not offered"
        return row
    sku = match[0]
    if any(r.get("type") == "Location" for r in sku.get("restrictions", [])):
        row["reason"] = "VM size restricted for this subscription"
        return row
    caps = {c["name"]: c["value"] for c in sku.get("capabilities", [])}
    if "V2" not in caps.get("HyperVGenerations", ""):
        row["reason"] = "no generation 2 support"
        return row
    vcpus = int(caps.get("vCPUs", "0"))
    needed = vcpus * args.nodes
    usage = json.loads(lab.az("vm", "list-usage", "--location", region, "-o", "json").stdout)
    free = {u["name"]["value"]: int(u["limit"]) - int(float(u["currentValue"])) for u in usage}
    family, total = sku.get("family", ""), free.get("cores", 0)
    row.update({"vcpus_per_node": vcpus, "vcpus_needed": needed, "family": family,
                "family_vcpus_free": free.get(family, 0), "regional_vcpus_free": total})
    versions = json.loads(lab.az("aks", "get-versions", "--location", region, "-o", "json").stdout)["values"]
    stable = sorted((tuple(int(x) for x in v["version"].split(".")) for v in versions if not v.get("isPreview")
                     and tuple(int(x) for x in v["version"].split(".")) >= (1, 34)))
    row["newest_stable_kubernetes"] = ".".join(map(str, stable[-1])) if stable else ""
    try:
        row["usd_per_node_hour"] = price_lookup(region, args.vm_size)
    except Exception as error:  # network or API shape problem: report it, do not hide it
        row["usd_per_node_hour"] = None
        row["price_error"] = f"{type(error).__name__}: {error}"[:120]
    if row["family_vcpus_free"] < needed or total < needed:
        row["reason"] = f"quota: need {needed} vCPUs, family has {row['family_vcpus_free']} free, region {total}"
    elif not row["newest_stable_kubernetes"]:
        row["reason"] = "no stable Kubernetes >= 1.34"
    else:
        row["ok"] = True
    return row


def run_capacity(lab, args, price_lookup=None):
    lookup = price_lookup or ((lambda region, size: 0.2) if os.environ.get("LAB_FAKE_PRICES") == "1" else retail_price)
    rows = [check_region(lab, args, r.strip(), lookup) for r in args.regions.split(",") if r.strip()]
    print(f"{'Region':16}{'Usable':8}{'Free vCPU (family/region)':28}{'K8s':8}{'USD/node-h':12}Note")
    for row in rows:
        quota = f"{row.get('family_vcpus_free', '-')}/{row.get('regional_vcpus_free', '-')} (need {row.get('vcpus_needed', '-')})"
        price = f"{row['usd_per_node_hour']:.4f}" if row.get("usd_per_node_hour") else "n/a"
        print(f"{row['region']:16}{'yes' if row['ok'] else 'no':8}{quota:28}{row.get('newest_stable_kubernetes', '-'):8}"
              f"{price:12}{row['reason']}")
    print(f"Prices are public retail list prices per node-hour (Linux pay-as-you-go); {args.nodes} nodes plus disks, load balancer, "
          "and egress also bill. Kata v2 node-image rollout per region is not queryable here: check "
          "https://releases.aks.azure.com/AzureLinux (needs 202611.13.0 or later) before choosing a region.")
    write_result(args.results, "capacity", {"experiment": "capacity", "vm_size": args.vm_size, "nodes": args.nodes, "regions": rows})
    return 0


# ---------------------------------------------------------------- entry point
def study_seed(value):
    number = int(value)
    if not 0 <= number <= 2147483647:
        raise argparse.ArgumentTypeError("Seed must be 0..2147483647.")
    return number


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="experiment", required=True)

    def add(name, **options):
        p = sub.add_parser(name)
        add_common_arguments(p)
        for flag, kwargs in options.items():
            p.add_argument("--" + flag.replace("_", "-"), **kwargs)
        return p

    add("security")
    add("isolation-boundaries")
    add("blast-radius")
    add("concurrency", parallel={"type": int, "default": 6}, timeout={"type": int, "default": 150})
    add("memory", parallel={"type": int, "default": 2}, settle={"type": int, "default": 45},
        sample_interval={"type": int, "default": 15})
    repeat_options = {"repeats": {"type": int, "choices": range(1, 6), "default": 1},
                      "iterations": {"type": int, "choices": range(3, 101), "default": 30}}
    add("cold-repeat", **repeat_options)
    add("paired-benchmark", cold_image={"action": "store_true"}, **repeat_options)
    add("performance-study", images={"default": ""}, seed={"type": study_seed, "default": 0},
        parallel={"type": int, "choices": range(1, 4), "default": 3}, **repeat_options)
    add("failure-recovery", recovery={"default": "safe", "choices": ["safe", "node"]})
    add("capacity", regions={"default": DEFAULT_REGIONS}, nodes={"type": int, "default": 2})
    add("agent-loop", provider={"default": "stub", "choices": ["stub", "openai", "foundry"]})
    return parser


def main(argv=None, runner=None):
    args = build_parser().parse_args(argv)
    lab = Lab(args, runner=runner)
    try:
        if args.experiment == "agent-loop":
            from agent_loop import run_agent_loop
            return run_agent_loop(lab, args)
        if args.experiment == "failure-recovery":
            from recovery import run_recovery
            return run_recovery(lab, args)
        if args.experiment == "isolation-boundaries":
            from isolation import run_isolation_boundaries
            return run_isolation_boundaries(lab, args)
        if args.experiment == "performance-study":
            from performance import run_study
            return run_study(lab, args)
        handlers = {"security": run_security, "blast-radius": run_blast_radius, "concurrency": run_concurrency,
                    "memory": run_memory, "cold-repeat": run_cold_repeat, "paired-benchmark": run_paired_benchmark,
                    "capacity": run_capacity}
        return handlers[args.experiment](lab, args)
    except LabError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.path.insert(0, str(DEMO_DIR))
    sys.exit(main())
