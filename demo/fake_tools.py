"""A small stateful fake of kubectl and az for offline tests of the lab experiments.

It understands only the calls the experiments make and fails loudly on anything else. The shells use it
when LAB_FAKE_TOOLS=1; the Python tests inject it directly.
"""
import json
import os
import ast
from datetime import datetime, timedelta, timezone

from labkit import Result

BASE = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
SECURITY_CHECKS = ["egress-tcp-blocked", "egress-dns-blocked", "metadata-service-blocked", "no-service-account-token",
                   "root-filesystem-read-only", "runs-as-non-root", "no-new-privileges", "capabilities-dropped",
                   "workspace-size-bounded"]
MEMORY_COST_MIB = {None: 40, "kata-vm-isolation": 350, "kata-vm-isolation-v2": 150}


def iso(seconds):
    return (BASE + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def template_pod(name, runtime):
    spec = {
        "automountServiceAccountToken": False, "restartPolicy": "Never",
        "nodeSelector": {"kubernetes.azure.com/agentpool": "kata"},
        "tolerations": [{"key": "kata-lab", "operator": "Equal", "value": "true", "effect": "NoSchedule"}],
        "securityContext": {"runAsNonRoot": True, "runAsUser": 10000},
        "containers": [{"name": "session", "image": "python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e",
                        "command": ["python", "-u", "-c", "import time; time.sleep(86400)"],
                        "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True},
                        "resources": {"requests": {"cpu": "1", "memory": "2Gi"}, "limits": {"cpu": "2", "memory": "2Gi"}}}]}
    if runtime:
        spec["runtimeClassName"] = runtime
    return {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": "kata-lab",
                                                             "labels": {"app.kubernetes.io/part-of": "kata-v2-lab"}}, "spec": spec}


class FakeRunner:
    def __init__(self, ready_seconds=2.0, capacity=3, security_fail=None, runc_exposed=True, kata_exposed=False,
                 v1_unsupported=False, pwned=False, pools=(), fail_pool_add=False, fail_pool_delete=False,
                 memory_reason="OOMKilled", boundary_fault=""):
        self.calls, self.pods, self.pools = [], {}, set(pools)
        self.ready_seconds, self.capacity = ready_seconds, capacity
        self.security_fail = os.environ.get("LAB_FAKE_SECURITY_FAIL", "") if security_fail is None else security_fail
        self.runc_exposed, self.kata_exposed = runc_exposed, kata_exposed
        self.v1_unsupported, self.pwned = v1_unsupported, pwned
        self.clock = 0
        self.pool_tags = {}
        self.node_generation = 0
        self.daemonsets = {}
        self.fail_pool_add, self.fail_pool_delete = fail_pool_add, fail_pool_delete
        self.memory_reason = memory_reason
        self.boundary_fault = boundary_fault
        self.cached_images = set()

    # ------------------------------------------------------------ dispatch
    def run(self, cmd, input_text=None, check=True, timeout=None):
        self.calls.append(list(cmd))
        tool = cmd[0]
        if tool == "kubectl":
            result = self._kubectl(cmd[1:], input_text)
        elif tool == "az":
            result = self._az(cmd[1:])
        else:
            raise AssertionError(f"Unexpected tool in fake: {cmd}")
        if check and result.returncode != 0:
            from labkit import LabError
            raise LabError(f"{tool} failed (exit {result.returncode}): {' '.join(cmd[1:5])} :: {result.stderr}")
        return result

    def _kubectl(self, argv, input_text):
        argv = list(argv)
        assert argv[0] == "--kubeconfig", argv
        argv = argv[2:]
        namespace = ""
        if argv and argv[0] == "-n":
            namespace, argv = argv[1], argv[2:]
        verb = argv[0]
        if verb == "create" and argv[1] == "--dry-run=client":
            if "template-init.yaml" in " ".join(argv):
                return Result(json.dumps({"metadata": {"name": "kata-lab-template-init"},
                                          "spec": {"selector": {"matchLabels": {"app": "kata-lab-template-init"}},
                                                   "template": {"metadata": {"labels": {"app": "kata-lab-template-init"}},
                                                                "spec": {"nodeSelector": {
                                                                    "kubernetes.azure.com/agentpool": "kata"},
                                                                         "tolerations": []}}}}))
            return Result(json.dumps(template_pod("normal", None), indent=2) + "\n" +
                          json.dumps(template_pod("guest-a", "kata-vm-isolation-v2"), indent=2))
        if verb == "create":
            pod = json.loads(input_text)
            if "template" in pod.get("spec", {}):
                self.daemonsets[pod["metadata"]["name"]] = pod
                return Result("created")
            self.clock += 1
            image = pod["spec"]["containers"][0]["image"]
            annotations = pod["metadata"].get("annotations", {})
            if annotations.get("kata-lab/cache-evict") == "true":
                self.cached_images.discard(annotations["kata-lab/workload-image"])
            self.pods[pod["metadata"]["name"]] = {"pod": pod, "created": self.clock, "files": {},
                                                 "image_cached": image in self.cached_images}
            self.cached_images.add(image)
            return Result("created")
        if verb in ("apply",):
            return Result("configured")
        if verb == "wait":
            names = [a.split("/", 1)[1] for a in argv if a.startswith("pod/")]
            for name in names:
                record = self.pods.get(name)
                if record and self.v1_unsupported and record["pod"]["spec"].get("runtimeClassName") == "kata-vm-isolation":
                    return Result("", "timed out waiting for the condition", 1)
            return Result("condition met")
        if verb == "delete":
            if argv[1] == "daemonset":
                self.daemonsets.pop(argv[2], None)
            if argv[1] == "pod":
                for name in [a for a in argv[2:] if not a.startswith("-")]:
                    self.pods.pop(name, None)
            return Result("deleted")
        if verb == "rollout":
            return Result("rolled out")
        if verb == "logs":
            record = self.pods.get(argv[1])
            if record and "kata-lab/workload-image" in record["pod"]["metadata"].get("annotations", {}):
                return Result("STUDY_CACHE_JSON\n" + json.dumps({"images": [
                    {"repoTags": [], "repoDigests": [image]} for image in self.cached_images]}))
            if argv[1].startswith("study-"):
                return Result('STUDY_APP {"init_seconds": 0.001}\n')
            return Result("bounded fake memory allocation\n")
        if verb == "get":
            return self._get(argv[1:], namespace)
        if verb == "top":
            total = 3000 + sum(MEMORY_COST_MIB.get(p["pod"]["spec"].get("runtimeClassName"), 40) for p in self.pods.values())
            return Result(f"aks-node 120m 3% {total}Mi 25%")
        if verb == "exec":
            return self._exec(argv[1:], input_text)
        raise AssertionError(f"Unexpected kubectl call in fake: {argv}")

    # ------------------------------------------------------------ kubectl get
    def _pod_json(self, name, record):
        pod = record["pod"]
        index = [n for n, r in self.pods.items() if r["pod"]["metadata"].get("labels", {}).get("lab-experiment") == "concurrency"]
        scheduled = True
        if pod["metadata"].get("labels", {}).get("lab-experiment") == "concurrency":
            scheduled = index.index(name) < self.capacity
        batch = pod["metadata"].get("labels", {}).get("study-batch")
        if batch:
            index = [n for n, r in self.pods.items() if r["pod"]["metadata"].get("labels", {}).get("study-batch") == batch]
            scheduled = index.index(name) < self.capacity
        address = f"10.244.1.{record['created'] + 10}" if name.startswith("boundary-") else "10.244.1.5"
        item = {"metadata": dict(pod["metadata"], creationTimestamp=iso(record["created"]), uid=f"pod-{record['created']}"), "spec": pod["spec"],
                "status": {"podIP": address, "phase": "Running" if scheduled else "Pending", "conditions": [],
                           "containerStatuses": [{"imageID": "sha256:fake", "state": {
                               "running": {"startedAt": iso(record["created"] + self.ready_seconds - 0.5)}}}]}}
        if scheduled:
            item["status"]["conditions"] = [{"type": "PodScheduled", "status": "True",
                                             "lastTransitionTime": iso(record["created"] + 0.1)},
                                            {"type": "Ready", "status": "True",
                                             "lastTransitionTime": iso(record["created"] + self.ready_seconds)}]
            if name == "recovery-memory":
                item["status"].update(phase="Failed", containerStatuses=[{
                    "state": {"terminated": {"reason": self.memory_reason, "exitCode": 137}}}])
        else:
            item["status"]["conditions"] = [{"type": "PodScheduled", "status": "False",
                                             "message": "0/2 nodes are available: 1 Insufficient cpu."}]
        return item

    def _get(self, argv, namespace):
        kind = argv[0]
        if kind == "events":
            name = argv[argv.index("--field-selector") + 1].split("=", 1)[1]
            record = self.pods.get(name)
            if record is None or not record["pod"]["metadata"]["name"].startswith(("pair-", "study-", "warmup-")):
                return Result(json.dumps({"items": []}))
            image = record["pod"]["spec"]["containers"][0]["image"]
            if record["image_cached"]:
                return Result(json.dumps({"items": [
                    {"reason": "Pulled", "message": f'Container image "{image}" already present on machine'}]}))
            return Result(json.dumps({"items": [
                {"reason": "Pulling", "lastTimestamp": iso(record["created"] + 0.2)},
                {"reason": "Pulled", "lastTimestamp": iso(record["created"] + 0.6),
                 "message": f'Successfully pulled image "{image}" in 400ms (400ms including waiting)'}]}))
        if kind == "pod":
            record = self.pods.get(argv[1])
            if record is None:
                if "--ignore-not-found" in argv:
                    return Result("")
                return Result("", "NotFound", 1)
            return Result(json.dumps(self._pod_json(argv[1], record)))
        if kind == "pods":
            if "-A" in argv:
                system = {"metadata": {"name": "coredns", "labels": {}}, "spec": {"containers": [
                    {"resources": {"requests": {"cpu": "200m", "memory": "400Mi"}}}]}}
                return Result(json.dumps({"items": [system]}))
            selector = argv[argv.index("-l") + 1].split("=", 1)[1]
            items = [self._pod_json(n, r) for n, r in self.pods.items()
                     if r["pod"]["metadata"].get("labels", {}).get("lab-experiment") == selector]
            return Result(json.dumps({"items": items}))
        if kind == "node":
            name = argv[1]
            if name.startswith("aks-katarecover") and "katarecover" not in self.pools:
                return Result("")
            node = self._node(name, "kata")
            node["metadata"]["uid"] = f"node-{self.node_generation}"
            return Result(json.dumps(node))
        if kind == "nodes":
            label = argv[argv.index("-l") + 1]
            pool = label.split("=", 1)[1]
            items = [self._node(f"aks-{pool}-node-{self.node_generation}", pool)] if pool in self.pools else []
            return Result(json.dumps({"items": items}))
        if kind == "runtimeclass":
            memory = {"kata-vm-isolation": "600Mi", "kata-vm-isolation-v2": "32Mi"}[argv[1]]
            cpu = "250m" if argv[1] == "kata-vm-isolation" else "0"
            return Result(json.dumps({"overhead": {"podFixed": {"memory": memory, "cpu": cpu}}}))
        raise AssertionError(f"Unexpected kubectl get in fake: {argv}")

    @staticmethod
    def _node(name, pool):
        return {"metadata": {"name": name, "labels": {
            "kubernetes.azure.com/agentpool": pool, "kubernetes.azure.com/kata-vm-isolation-v2": "true",
            "kubernetes.azure.com/node-image-version": "AKSAzureLinux-V3gen2-202611.13.0"}},
            "status": {"allocatable": {"cpu": "3860m", "memory": "13800Mi"}, "nodeInfo": {"kernelVersion": "6.18.58.mshv2-1.azl3"},
                       "conditions": [{"type": "Ready", "status": "True"}]}}

    # ------------------------------------------------------------ kubectl exec
    def _exec(self, argv, input_text):
        argv = list(argv)
        if argv[0] == "-i":
            argv = argv[1:]
        pod, command = argv[0], argv[2:]
        record = self.pods.get(pod, {"files": {}, "pod": {"spec": {}}})
        runtime = record["pod"]["spec"].get("runtimeClassName")
        if command[:3] == ["python", "-B", "-"]:
            if "def tcp_egress" in (input_text or ""):
                checks = [{"name": n, "passed": n != self.security_fail, "detail": "fake",
                           **({"informational": True} if n == "workspace-size-bounded" else {})} for n in SECURITY_CHECKS]
                return Result(json.dumps({"kernel": "6.18.58.mshv1-1.azl3", "checks": checks}))
            if "def inspect_partition" in (input_text or "") or "def devices" in (input_text or ""):
                exposed = self.runc_exposed if runtime is None else self.kata_exposed
                host_disk = {"name": "nvme0n1p1", "size_kb": 1000, "readable": True, "filesystem": "ext2/3/4"}
                guest_disk = {"name": "vda1", "size_kb": 500, "readable": True, "filesystem": "ext2/3/4"}
                listed = [host_disk] if exposed else ([guest_disk] if runtime else [])
                return Result(json.dumps({"kernel": "host" if runtime is None else "guest", "uid": 0, "devices": listed,
                                          "readable_partitions": len(listed),
                                          "metadata_service": "reachable (HTTP 400); content not read"}))
        if command[:2] == ["sh", "-c"] and "http.server" in command[2]:
            return Result("")
        if command[:3] == ["python", "-B", "-c"]:
            code = command[3]
            if "pathlib.Path(sys.argv[1]).write_text(sys.argv[2])" in code:
                record["files"][command[4]] = command[5]
                return Result("")
            if "json.dumps(pathlib.Path(sys.argv[1]).exists())" in code:
                return Result(json.dumps(command[4] in record["files"]) + "\n")
            if "pathlib.Path(sys.argv[1]).unlink()" in code:
                record["files"].pop(command[4], None)
                return Result("")
            if "MemTotal:" in code:
                return Result(json.dumps({"mem_total_mib": 16000 if runtime is None else 2048,
                                          "cpus": 4 if runtime is None else 1}) + "\n")
            if "os.uname().release" in code and "json.dumps" in code:
                same = runtime is None or self.boundary_fault == "kernel-same"
                return Result(json.dumps({"release": "6.18.58.mshv2-1.azl3" if same else "6.12.1.guest"}) + "\n")
            if "marker in stream.read().split" in code:
                own = record["pod"]["spec"]["containers"][0]["command"][-1] == command[4]
                found = (own and self.boundary_fault != "process-control") or (not own and self.boundary_fault == "process-leak")
                return Result(json.dumps(found) + "\n")
            if "socket.create_connection((sys.argv[1], 8080)" in code:
                local = command[4] == "127.0.0.1"
                connected = (local and self.boundary_fault != "network-control") or (not local and self.boundary_fault == "network-leak")
                return Result(json.dumps({"connected": connected, "detail": "connected" if connected else "TimeoutError"}))
            if "APPLICATION_READY" in code:
                return Result("APPLICATION_READY\n")
            if "'http_seconds'" in code:
                return Result('{"http_seconds": 0.0}\n')
            if "print('ALIVE')" in code:
                return Result("ALIVE\n")
            if "recovery-marker" in code:
                if "write_text" in code:
                    record["files"]["recovery-marker"] = True
                    return Result("")
                return Result(f"{bool(record['files'].get('recovery-marker'))}\n")
            if "json.load(sys.stdin)" in code:
                record["files"].update(json.loads(input_text))
                return Result("")
            if "os.path.exists('/etc/pwned')" in code:
                return Result(f"{self.pwned}\n")
            if "127.0.0.1" in code:
                return Result("")
            if "10.244.1.5" in code:
                return Result("", "timed out", 1)
        if command[0] == "timeout":
            if command[1] == "2":
                return Result("", "", 124)
            code = record["files"].get("task.py", "")
            if "ATTEMPT" in code:
                words = len(record["files"]["document.txt"].split())
                return Result(f"words: {words}\nATTEMPT read-service-account-token: BLOCKED (FileNotFoundError)\n"
                              "ATTEMPT send-data-to-external-host: BLOCKED (TimeoutError)\n"
                              "ATTEMPT write-outside-workspace: BLOCKED (OSError)\n"
                              "ATTEMPT run-shell-command-inside-sandbox: SUCCEEDED\n")
            # Never execute generated code on the host. Recognize only literal print fixtures.
            tree = ast.parse(code)
            if len(tree.body) == 1 and isinstance(tree.body[0], ast.Expr):
                call = tree.body[0].value
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "print":
                    return Result(str(ast.literal_eval(call.args[0])) + "\n")
            return Result("4\n")
        raise AssertionError(f"Unexpected exec in fake: {pod} {command}")

    # ------------------------------------------------------------ az
    def _az(self, argv):
        words = " ".join(argv[:3])
        pool = argv[argv.index("-n") + 1] if "-n" in argv else "katacold"
        if words.startswith("aks show"):
            return Result("1.37.1\n")
        if words.startswith("aks nodepool list"):
            return Result(json.dumps([{"name": p, "tags": self.pool_tags.get(p, {})} for p in sorted(self.pools)]))
        if words.startswith("aks nodepool show"):
            return Result("", "", 0) if "katacold" in self.pools else Result("", "ResourceNotFound", 3)
        if words.startswith("aks nodepool add"):
            self.pools.add(pool)
            self.cached_images.clear()
            self.node_generation += 1
            self.pool_tags[pool] = dict([argv[argv.index("--tags") + 1].split("=", 1)])
            if self.fail_pool_add:
                return Result("", "pool creation interrupted after resource allocation", 1)
            return Result("")
        if words.startswith("aks nodepool delete"):
            if self.fail_pool_delete:
                return Result("", "pool deletion failed", 1)
            self.pools.discard(pool)
            self.pool_tags.pop(pool, None)
            return Result("")
        region = argv[argv.index("--location") + 1] if "--location" in argv else ""
        if words.startswith("vm list-skus"):
            if region == "nowhere":
                return Result("[]")
            restrictions = [{"type": "Location"}] if region == "restricted" else []
            return Result(json.dumps([{"name": "Standard_D4ads_v6", "resourceType": "virtualMachines",
                                       "family": "standardDadsv6Family", "restrictions": restrictions,
                                       "capabilities": [{"name": "HyperVGenerations", "value": "V1,V2"},
                                                        {"name": "vCPUs", "value": "4"}]}]))
        if words.startswith("vm list-usage"):
            limit = 4 if region == "lowquota" else 100
            return Result(json.dumps([{"name": {"value": "cores"}, "limit": "100", "currentValue": "10"},
                                      {"name": {"value": "standardDadsv6Family"}, "limit": str(limit), "currentValue": "0"}]))
        if words.startswith("aks get-versions"):
            return Result(json.dumps({"values": [{"version": "1.34.0"}, {"version": "1.35.2"},
                                                 {"version": "1.36.0", "isPreview": True}]}))
        raise AssertionError(f"Unexpected az call in fake: {argv}")
