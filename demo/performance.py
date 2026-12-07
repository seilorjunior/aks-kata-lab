"""Controlled startup studies; shared by both shells, with no host-cache purging."""
import csv
from datetime import datetime, timezone
import json
import os
import random
import re
import shlex
import subprocess
import sys
import uuid

from experiments import (COLD_TOLERATION, EVICT_IMAGE, HEALTH_CODE, PHASE_COLUMNS, initialize_pool_template,
                         is_ready, phase_timings, pod_events, temporary_pool)
from labkit import DEMO_DIR, LabError, paired_interval, parse_time, stats, write_result


IMAGE_REF = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]*@sha256:[a-f0-9]{64}")
APP_CODE = """import time
started = time.perf_counter()
import http.server, json
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ready")
    def log_message(self, *args):
        pass
server = http.server.ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
print("STUDY_APP " + json.dumps({"init_seconds": time.perf_counter() - started}), flush=True)
server.serve_forever()
"""
CALIBRATION_CODE = (
    "import json,time,urllib.request; started=time.perf_counter(); "
    "r=urllib.request.urlopen('http://127.0.0.1:8080/',timeout=2); "
    "assert r.status==200; r.read(); "
    "print(json.dumps({'http_seconds':time.perf_counter()-started}))"
)
COLUMNS = ["CommitSHA", "EventSHA", "WorktreeDirty", "RunID", "RunAttempt", "Region", "KubernetesVersion", "VmSize",
           "NodeImage", "Repeats", "Iterations", "Parallel", "Seed", "Images",
           "Trial", "Batch", "Mode", "ImageCache", "Probe", "Image", "ImageID", "Node", "Pod", "Ready",
           "Failure", "Seconds", "ApplicationInitSeconds", "SandboxReadySeconds", "GuestBootSeconds",
           "PullEvidence", "Harness", *PHASE_COLUMNS]


def repository_provenance():
    repo = DEMO_DIR.parent
    revision = None
    dirty = None
    try:
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=False, timeout=5)
        if head.returncode == 0:
            revision = head.stdout.strip() or None
            status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
                                    capture_output=True, text=True, check=False, timeout=5)
            if status.returncode == 0:
                dirty = bool(status.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return {"commit_sha": revision or os.environ.get("GITHUB_SHA") or None,
            "event_sha": os.environ.get("GITHUB_SHA") or None,
            "worktree_dirty": dirty, "run_id": os.environ.get("GITHUB_RUN_ID") or None,
            "run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT") or None}


def study_images(text, default):
    images = text.split(",") if text else [default]
    if not 1 <= len(images) <= 3 or len(set(images)) != len(images):
        raise LabError("Use one to three distinct digest-pinned images.")
    if any(not IMAGE_REF.fullmatch(image) for image in images):
        raise LabError("Study images must be registry references pinned with @sha256:<64 lowercase hex digits>.")
    return images


def trial_plan(images, repeats, seed):
    rng = random.Random(seed)
    trials = []
    for repeat in range(1, repeats + 1):
        blocks = [(image, cache, probe) for image in images for cache in ("warm", "cold")
                  for probe in ("exec", "http")]
        rng.shuffle(blocks)
        for image, cache, probe in blocks:
            modes = ["cold", "template"]
            rng.shuffle(modes)
            for mode in modes:
                trials.append({"repeat": repeat, "image": image, "cache": cache, "probe": probe, "mode": mode})
    return trials


def workload(lab, name, node, image, probe, batch):
    pod = lab.build_pod(name, node=node, tolerations=[COLD_TOLERATION],
                        labels={"study-batch": batch},
                        command=["python", "-B", "-u", "-c", APP_CODE])
    container = pod["spec"]["containers"][0]
    container["image"] = image
    container["readinessProbe"] = {
        **({"exec": {"command": ["python", "-B", "-c", HEALTH_CODE]}} if probe == "exec" else
           {"httpGet": {"path": "/", "port": 8080}}),
        "periodSeconds": 1, "timeoutSeconds": 3, "failureThreshold": 120}
    return pod


def canonical_image(image):
    repository, digest = image.split("@", 1)
    if ":" in repository.rsplit("/", 1)[-1]:
        repository = repository.rsplit(":", 1)[0]
    parts = repository.split("/")
    if len(parts) == 1 or ("." not in parts[0] and ":" not in parts[0] and parts[0] != "localhost"):
        repository = "docker.io/" + repository
    if repository.startswith("docker.io/") and repository.count("/") == 1:
        repository = repository.replace("docker.io/", "docker.io/library/", 1)
    return repository + "@" + digest


def cache_control(lab, node, image, name, evict):
    """Verify CRI image-reference presence/absence without deleting shared content/layers."""
    ref = shlex.quote(image)
    script = "set -eu; crictl images -o json >/dev/null; " + (f"crictl rmi {ref}; " if evict else "")
    script += "echo STUDY_CACHE_JSON; crictl images -o json"
    command = ["nsenter", "--target=1", "--mount", "--uts", "--ipc", "--net", "--pid",
               "--root=/proc/1/root", "--wd=/", "--", "/bin/bash", "-ec", script]
    pod = {"apiVersion": "v1", "kind": "Pod",
           "metadata": {"name": name, "namespace": "kube-system",
                        "annotations": {"kata-lab/workload-image": image, "kata-lab/cache-evict": str(evict).lower()},
                        "labels": {"app.kubernetes.io/part-of": "kata-v2-lab"}},
           "spec": {"restartPolicy": "Never", "hostPID": True, "automountServiceAccountToken": False,
                    "nodeSelector": {"kubernetes.io/hostname": node}, "tolerations": [COLD_TOLERATION],
                    "containers": [{"name": "cache-check", "image": EVICT_IMAGE, "command": command,
                                    "securityContext": {"privileged": True, "runAsUser": 0}}]}}
    try:
        lab.create(pod)
        lab.kubectl("wait", "--for=jsonpath={.status.phase}=Succeeded", f"pod/{name}", "--timeout=180s",
                    ns="kube-system", timeout=240)
        output = lab.kubectl("logs", name, ns="kube-system").stdout
        _, found, text = output.partition("STUDY_CACHE_JSON\n")
        if not found:
            raise LabError("Cache verification produced no CRI evidence.")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise LabError("Cache verification returned invalid CRI evidence.") from error
        images = data.get("images") if isinstance(data, dict) else None
        if not isinstance(images, list) or any(not isinstance(item, dict) for item in images):
            raise LabError("Cache verification returned an invalid CRI image list.")
        expected = canonical_image(image)
        present = any(canonical_image(digest) == expected for item in images
                      for digest in (item.get("repoDigests") or []) if IMAGE_REF.fullmatch(digest))
        if present == evict:
            raise LabError("Workload image-reference eviction/presence could not be verified.")
        return {"reference": "absent" if evict else "present", "shared_layers": "not purged; may be cached"}
    finally:
        lab.delete([name], namespace="kube-system")


def pull_evidence(events):
    pulled = [e for e in events if e.get("reason") == "Pulled"]
    pulling = [e for e in events if e.get("reason") == "Pulling"]
    if (len(pulled) != 1 or len(pulling) > 1 or
            any(e.get("count", 1) != 1 for e in pulled + pulling)):
        return "unknown"
    if "already present on machine" in pulled[0].get("message", "") and not pulling:
        return "cached"
    return "pull-observed" if pulling else "unknown"


def sandbox_ready_seconds(pod):
    conditions = {c["type"]: c for c in pod.get("status", {}).get("conditions", []) if c.get("status") == "True"}
    if not all(key in conditions for key in ("PodScheduled", "PodReadyToStartContainers")):
        return None
    elapsed = (parse_time(conditions["PodReadyToStartContainers"]["lastTransitionTime"]) -
               parse_time(conditions["PodScheduled"]["lastTransitionTime"])).total_seconds()
    return elapsed if elapsed >= 0 else None


def pressure(lab, node):
    data = json.loads(lab.kubectl("get", "node", node, "-o", "json", ns=None).stdout)
    top = lab.kubectl("top", "node", node, "--no-headers", ns=None, check=False)
    return {"conditions": {c["type"]: c["status"] for c in data["status"]["conditions"]},
            "metrics": top.stdout.strip() if top.returncode == 0 else None,
            "metrics_error": (top.stderr or top.stdout).strip() if top.returncode else None}


def app_init_seconds(output):
    entries = [line.removeprefix("STUDY_APP ") for line in output.splitlines() if line.startswith("STUDY_APP ")]
    if len(entries) != 1:
        raise LabError("Study server did not emit exactly one application initialization marker.")
    try:
        value = json.loads(entries[0])["init_seconds"]
    except (json.JSONDecodeError, KeyError) as error:
        raise LabError("Study server emitted invalid application timing evidence.") from error
    if not isinstance(value, (int, float)) or not 0 <= value < float("inf"):
        raise LabError("Study server emitted an invalid application duration.")
    return value


def calibrate(lab, name):
    wall, http, residual = [], [], []
    for _ in range(5):
        started = lab.now()
        result = lab.exec(name, "python", "-B", "-c", CALIBRATION_CODE)
        elapsed = lab.now() - started
        try:
            local = json.loads(result.stdout)["http_seconds"]
        except (json.JSONDecodeError, KeyError) as error:
            raise LabError("Probe calibration returned invalid HTTP timing evidence.") from error
        if not isinstance(local, (int, float)) or not 0 <= local <= elapsed:
            raise LabError("Probe calibration duration is outside its client round trip.")
        wall.append(elapsed)
        http.append(local)
        residual.append(elapsed - local)
    return {"exec_roundtrip_seconds": stats(wall), "in_guest_http_seconds": stats(http),
            "non_http_residual_seconds": stats(residual),
            "note": "Residual includes kubectl/API/exec, Python startup and serialization, not pure probe CPU."}


def sample_batch(lab, trial, batch, size, writer, stream):
    identity = f"{trial['id']}-{batch['index']}"
    names = [f"study-{identity}-{i}" for i in range(size)]
    batch.update(requested=size, rows=[], complete=False)
    batch["before"] = pressure(lab, trial["node"])
    if trial["cache"] == "cold":
        batch["cache_check"] = cache_control(lab, trial["node"], trial["image"], f"cache-{identity}", evict=True)
    else:
        batch["cache_check"] = cache_control(lab, trial["node"], trial["image"], f"cache-{identity}", evict=False)
    created = []
    started = lab.now()
    try:
        for name in names:
            created.append(name)
            lab.create(workload(lab, name, trial["node"], trial["image"], trial["probe"], identity))
        batch["submission_seconds"] = lab.now() - started
        try:
            lab.wait_ready(names, timeout=180)
        except LabError as error:
            batch["wait_error"] = str(error)
            print(f"Study batch {identity}: {error}", file=sys.stderr)
        batch["ready_client_seconds"] = lab.now() - started
        for name in names:
            pod = lab.get_pod(name)
            ready = is_ready(pod)
            seconds = None
            init = None
            failure = ""
            if ready:
                ready_time = next(c["lastTransitionTime"] for c in pod["status"]["conditions"]
                                  if c["type"] == "Ready" and c["status"] == "True")
                seconds = (parse_time(ready_time) - parse_time(pod["metadata"]["creationTimestamp"])).total_seconds()
                check = lab.exec(name, "python", "-B", "-c", HEALTH_CODE)
                if check.stdout.strip() != "APPLICATION_READY":
                    raise LabError("Study application health verification failed.")
                init = app_init_seconds(lab.kubectl("logs", name).stdout)
            else:
                failure = "; ".join(c.get("message", c["type"]) for c in pod["status"].get("conditions", [])
                                    if c.get("status") != "True") or pod["status"].get("phase", "unknown")
            events = pod_events(lab, name)
            row = {"Trial": trial["id"], "Batch": batch["index"], "Mode": trial["mode"],
                   "CommitSHA": trial["commit_sha"] or "", "WorktreeDirty": trial["worktree_dirty"],
                   "EventSHA": trial["event_sha"] or "",
                   "RunID": trial["run_id"] or "", "RunAttempt": trial["run_attempt"] or "",
                   "Region": trial["region"],
                   "KubernetesVersion": trial["kubernetes_version"], "VmSize": trial["vm_size"],
                   "NodeImage": trial["node_image"], "Repeats": trial["repeats"],
                   "Iterations": trial["iterations"], "Parallel": trial["parallel"], "Seed": trial["seed"],
                   "Images": json.dumps(trial["images"], separators=(",", ":")),
                   "ImageCache": trial["cache"], "Probe": trial["probe"], "Image": trial["image"],
                   "ImageID": (pod["status"].get("containerStatuses") or [{}])[0].get("imageID", ""),
                   "Node": trial["node"], "Pod": name, "Ready": ready, "Failure": failure, "Seconds": seconds,
                   "ApplicationInitSeconds": init, "SandboxReadySeconds": sandbox_ready_seconds(pod),
                   "GuestBootSeconds": None, "PullEvidence": pull_evidence(events), "Harness": "python-study-v1",
                   **phase_timings(pod, events)}
            writer.writerow(row)
            stream.flush()
            batch["rows"].append(row)
        batch["after"] = pressure(lab, trial["node"])
        if batch["rows"] and batch["rows"][0]["Ready"] and "probe_calibration" not in trial:
            trial["probe_calibration"] = calibrate(lab, names[0])
        evidence = [row["PullEvidence"] for row in batch["rows"]]
        batch["cache_evidence_verified"] = (
            all(item == "cached" for item in evidence) if trial["cache"] == "warm" else
            "pull-observed" in evidence)
        batch["ready"] = sum(row["Ready"] for row in batch["rows"])
        batch["failures"] = size - batch["ready"]
        batch["throughput_pods_per_second"] = (batch["ready"] / batch["ready_client_seconds"]
                                               if batch["ready_client_seconds"] > 0 else None)
        batch["complete"] = True
    finally:
        lab.delete(created)


def summarize(trials):
    groups = {}
    for trial in trials:
        for load in trial.get("loads", []):
            key = (trial["image"], trial["cache"], trial["probe"], trial["mode"], load["parallel"])
            group = groups.setdefault(key, {"image": key[0], "cache": key[1], "probe": key[2],
                                            "mode": key[3], "parallel": key[4], "pool_medians": [], "rows": [],
                                            "failures": 0, "unverified_cache_batches": 0, "throughputs": []})
            rows = [r for batch in load["batches"] for r in batch.get("rows", [])]
            group["rows"].extend(rows)
            group["failures"] += sum(not r["Ready"] for r in rows)
            group["unverified_cache_batches"] += sum(not b.get("cache_evidence_verified", False) for b in load["batches"])
            group["throughputs"].extend(b["throughput_pods_per_second"] for b in load["batches"]
                                        if b.get("complete") and b.get("throughput_pods_per_second") is not None)
            pool = stats([r["Seconds"] for r in rows if r["Ready"]])
            if pool:
                group["pool_medians"].append(pool["median"])
    result = []
    for group in groups.values():
        rows = group.pop("rows")
        group["ready_seconds"] = stats([r["Seconds"] for r in rows if r["Ready"]])
        group["phases"] = {key: stats([r[key] for r in rows if r[key] is not None]) for key in
                           [*PHASE_COLUMNS, "ApplicationInitSeconds", "SandboxReadySeconds"]}
        group["independent_pool_medians"] = stats(group.pop("pool_medians"))
        group["batch_throughput_pods_per_second"] = stats(group.pop("throughputs"))
        result.append(group)
    return result


def treatment_comparisons(trials, complete):
    blocks = {}
    for trial in trials:
        for load in trial.get("loads", []):
            key = (trial["image"], trial["cache"], trial["probe"], load["parallel"])
            block = blocks.setdefault(key, {})
            block.setdefault(trial["repeat"], {})[trial["mode"]] = (trial, load)
    result = []
    for key, repeats in blocks.items():
        differences = []
        valid = complete
        identities = set()
        node_images = set()
        for modes in repeats.values():
            if set(modes) != {"cold", "template"}:
                valid = False
                continue
            medians = {}
            for mode, (trial, load) in modes.items():
                rows = [r for b in load["batches"] for r in b.get("rows", [])]
                ready = [r["Seconds"] for r in rows if r["Ready"]]
                if (not trial.get("complete") or not rows or len(ready) != len(rows) or
                        not all(b.get("cache_evidence_verified") and not b.get("wait_error") for b in load["batches"])):
                    valid = False
                summary = stats(ready)
                medians[mode] = summary["median"] if summary else None
                identities.update(r["ImageID"] for r in rows)
                node_images.add(trial.get("node_image", ""))
            if all(value is not None for value in medians.values()):
                differences.append(medians["template"] - medians["cold"])
        if len(identities) != 1 or "" in identities or len(node_images) != 1 or "" in node_images:
            valid = False
        interval = paired_interval(differences) if valid else {
            "low": None, "high": None, "reason": "Incomplete, failed, unverified-cache or mismatched-image blocks."}
        result.append({"image": key[0], "cache": key[1], "probe": key[2], "parallel": key[3],
                       "template_minus_cold_pool_median_seconds": stats(differences),
                       "confidence_interval_seconds": interval,
                       "unit": "Independent fresh-pool treatment pair within randomized repeat block, not pods."})
    return result


def run_study(lab, args):
    template = lab.pod_template()
    images = study_images(args.images, template["spec"]["containers"][0]["image"])
    plan = trial_plan(images, args.repeats, args.seed)
    identity = uuid.uuid4().hex[:8]
    provenance = repository_provenance()
    args.results.mkdir(parents=True, exist_ok=True)
    report = {"experiment": "performance-study", "harness": "python-study-v1", "complete": False, "passed": False,
              "provenance": provenance,
              "parameters": {"repeats": args.repeats, "iterations": args.iterations, "parallel": args.parallel,
                             "seed": args.seed, "images": images,
                             "comparisons": "95% bootstrap over independent pool-pair median differences"},
              "seed": args.seed, "planned_pools": len(plan), "trials": [], "summary": [], "comparisons": [],
              "environment": {"region": args.location, "vm_size": args.vm_size,
                              "kubernetes_version": None,
                              "runtime": template["spec"]["runtimeClassName"],
                              "resources": template["spec"]["containers"][0]["resources"]},
              "guest_boot": {"status": "unmeasured", "reason": "No verified managed-runtime guest boot trace source. "
                             "SandboxReadySeconds includes sandbox/network setup; it is not pure guest boot."},
              "limitations": "Independent fresh pools with randomized treatment order; image reference eviction does not "
                             "purge shared layers. HTTP probes may be unsupported by this preview; failures are retained. "
                             "API timestamps have limited resolution. Metrics are before/after snapshots, not peak usage. "
                             "No performance winner is inferred from pooled correlated pods."}
    stem = f"performance-study-{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}-{identity}"
    csv_path = args.results / f"{stem}.csv"
    report["csv"] = csv_path.name
    print(f"Performance study: {len(plan)} fresh billable pools (one at a time); {len(images)} image(s).")
    try:
        cluster_version = lab.az("aks", "show", "--resource-group", args.resource_group, "--name", args.cluster,
                                 "--query", "kubernetesVersion", "-o", "tsv").stdout.strip()
        if not cluster_version:
            raise LabError("Could not read the AKS Kubernetes version for benchmark provenance.")
        report["environment"]["kubernetes_version"] = cluster_version
        with csv_path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=COLUMNS)
            writer.writeheader()
            for index, condition in enumerate(plan):
                trial = dict(condition, id=f"{identity}-{index}", loads=[],
                             commit_sha=provenance["commit_sha"], worktree_dirty=provenance["worktree_dirty"],
                             event_sha=provenance["event_sha"], run_id=provenance["run_id"],
                             run_attempt=provenance["run_attempt"],
                             region=args.location, kubernetes_version=cluster_version, vm_size=args.vm_size,
                             repeats=args.repeats, iterations=args.iterations, parallel=args.parallel,
                             seed=args.seed, images=images)
                report["trials"].append(trial)
                with temporary_pool(lab, args, "katastudy") as (node, node_image):
                    trial.update(node=node, node_image=node_image)
                    node_data = json.loads(lab.kubectl("get", "node", node, "-o", "json", ns=None).stdout)
                    uid = node_data["metadata"].get("uid")
                    if not uid or any(t.get("node_uid") == uid for t in report["trials"][:-1]):
                        raise LabError("Fresh study node UID missing or reused.")
                    trial["node_uid"] = uid
                    trial["node_info"] = node_data["status"].get("nodeInfo", {})
                    if trial["mode"] == "template":
                        initialize_pool_template(lab, args, "katastudy")
                    # Discard one successful application warm-up in every trial, then control cache per batch.
                    warmup = f"warmup-{trial['id']}"
                    try:
                        lab.create(workload(lab, warmup, node, trial["image"], trial["probe"], warmup))
                        lab.wait_ready([warmup], timeout=180)
                        pod_events(lab, warmup)
                    finally:
                        lab.delete([warmup])
                    for parallel in sorted({1, args.parallel}):
                        load = {"parallel": parallel, "batches": []}
                        trial["loads"].append(load)
                        for iteration in range(0, args.iterations, parallel):
                            batch = {"index": f"{parallel}-{iteration}"}
                            load["batches"].append(batch)
                            sample_batch(lab, trial, batch, min(parallel, args.iterations - iteration), writer, stream)
                    trial["complete"] = True
        report["complete"] = True
        image_ids = {image: sorted({r["ImageID"] for t in report["trials"] if t["image"] == image
                                   for load in t["loads"] for b in load["batches"] for r in b["rows"]})
                     for image in images}
        report["image_ids"] = image_ids
        report["passed"] = (
            all(len(values) == 1 and values[0] for values in image_ids.values()) and
            all(t.get("complete") and t.get("node_image") for t in report["trials"]) and
            all(b["failures"] == 0 and b["cache_evidence_verified"] and not b.get("wait_error")
                for t in report["trials"] for load in t["loads"] for b in load["batches"]))
        return 0 if report["passed"] else 1
    finally:
        report["summary"] = summarize(report["trials"])
        report["comparisons"] = treatment_comparisons(report["trials"], report["complete"])
        path = write_result(args.results, stem, report, dated=False)
        print(f"Performance study evidence: {path}; complete={report['complete']}, passed={report['passed']}")
