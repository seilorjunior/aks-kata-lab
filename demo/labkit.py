"""Shared helpers for the live lab experiments (standard library only).

The lab scripts (PowerShell and Bash) handle approval, recorded state and gating, then call
experiments.py with explicit arguments. Keeping the experiment logic here means both shells behave
identically and the logic can be unit-tested against a fake kubectl/az (see fake_tools.py).
"""
import argparse
import copy
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent
SANDBOX_LABEL = {"app.kubernetes.io/part-of": "kata-v2-lab"}


class LabError(Exception):
    """An experiment could not run; the message says what to do."""


class Result:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


class Runner:
    """Runs external commands; replaced by FakeRunner in tests."""

    def run(self, cmd, input_text=None, check=True, timeout=None):
        # shutil.which resolves az.cmd on Windows, where a bare "az" is not found by CreateProcess.
        resolved = shutil.which(cmd[0])
        if resolved is None:
            raise LabError(f"{cmd[0]} was not found on PATH.")
        cmd = [resolved, *cmd[1:]]
        try:
            done = subprocess.run(cmd, input=input_text, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise LabError(f"{cmd[0]} timed out after {timeout}s: {' '.join(cmd[1:5])}") from error
        except FileNotFoundError as error:
            raise LabError(f"{cmd[0]} was not found on PATH.") from error
        result = Result(done.stdout, done.stderr, done.returncode)
        if check and done.returncode != 0:
            raise LabError(f"{cmd[0]} failed (exit {done.returncode}): {' '.join(cmd[1:6])} :: "
                           f"{(done.stderr or done.stdout).strip()[-400:]}")
        return result


def make_runner():
    if os.environ.get("LAB_FAKE_TOOLS") == "1":
        sys.path.insert(0, str(DEMO_DIR))
        from fake_tools import FakeRunner
        return FakeRunner()
    return Runner()


def add_common_arguments(parser):
    parser.add_argument("--kubeconfig", default="")
    parser.add_argument("--namespace", default="kata-lab")
    parser.add_argument("--node", default="")
    parser.add_argument("--subscription", default="")
    parser.add_argument("--resource-group", default="")
    parser.add_argument("--cluster", default="")
    parser.add_argument("--pool", default="kata")
    parser.add_argument("--vm-size", default="Standard_D4ads_v6")
    parser.add_argument("--location", default="")
    parser.add_argument("--results", type=Path, default=Path("results"))
    parser.add_argument("--manifests", type=Path, default=DEMO_DIR.parent / "manifests")


def parse_json_documents(text):
    """Parse concatenated JSON values (newer kubectl) or one List (older kubectl)."""
    decoder, index, documents = json.JSONDecoder(), 0, []
    while True:
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            return documents
        value, index = decoder.raw_decode(text, index)
        documents.append(value)


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def stats(values):
    if not values:
        return None
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, int(-(-0.95 * len(ordered) // 1)) - 1)]
    return {"n": len(ordered), "mean": round(statistics.mean(ordered), 3), "median": round(statistics.median(ordered), 3),
            "p95": round(p95, 3), "min": ordered[0], "max": ordered[-1],
            "stdev": round(statistics.stdev(ordered), 3) if len(ordered) > 1 else None}


def paired_interval(differences):
    """Resample independent pool pairs, not correlated pods within a pool."""
    if len(differences) < 3:
        return {"low": None, "high": None, "reason": "At least three independent pool pairs are required."}
    rng = random.Random(0)
    estimates = sorted(statistics.mean(rng.choices(differences, k=len(differences))) for _ in range(10000))
    return {"low": round(estimates[249], 3), "high": round(estimates[9749], 3),
            "method": "95% percentile bootstrap of mean paired pool-median differences; seed=0; resamples=10000"}


def timestamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def write_result(directory, stem, payload, dated=True):
    directory.mkdir(parents=True, exist_ok=True)
    payload = dict(payload, generated_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    name = f"{stem}-{timestamp()}.json" if dated else f"{stem}.json"
    path = directory / name
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


class Lab:
    def __init__(self, args, runner=None, sleep=None):
        self.args = args
        self.runner = runner or make_runner()
        fake = os.environ.get("LAB_FAKE_TOOLS") == "1"
        self._offset = 0.0
        self.sleep = sleep or (self._virtual_sleep if fake else time.sleep)
        self._template = None

    def _virtual_sleep(self, seconds):
        self._offset += seconds

    def now(self):
        """Monotonic seconds; in fake mode sleeping advances this clock instead of waiting."""
        return time.monotonic() + self._offset

    def kubectl(self, *argv, ns="", input_text=None, check=True, timeout=None):
        namespace = self.args.namespace if ns == "" else ns
        cmd = ["kubectl", "--kubeconfig", self.args.kubeconfig]
        if namespace:
            cmd += ["-n", namespace]
        return self.runner.run(cmd + list(argv), input_text=input_text, check=check, timeout=timeout)

    def az(self, *argv, check=True, timeout=None):
        cmd = ["az", *argv]
        if self.args.subscription:
            cmd += ["--subscription", self.args.subscription]
        return self.runner.run(cmd + ["--only-show-errors"], check=check, timeout=timeout)

    def pod_template(self):
        if self._template is None:
            manifest = self.args.manifests / "isolation.yaml"
            out = self.kubectl("create", "--dry-run=client", "--validate=false", "-f", str(manifest), "-o", "json",
                               ns=None).stdout
            documents = parse_json_documents(out)
            items = documents[0]["items"] if len(documents) == 1 and "items" in documents[0] else documents
            if len(items) < 2:
                raise LabError("Could not read the guest pod template from isolation.yaml.")
            self._template = items[1]
        return copy.deepcopy(self._template)

    def build_pod(self, name, *, runtime="kata-vm-isolation-v2", node=None, namespace=None, command=None,
                  labels=None, privileged=False, tolerations=None, env=None, pool_selector=None):
        pod = self.pod_template()
        meta, spec = pod["metadata"], pod["spec"]
        meta["name"] = name
        meta["namespace"] = namespace or self.args.namespace
        meta["labels"] = {**SANDBOX_LABEL, **(labels or {})}
        if runtime:
            spec["runtimeClassName"] = runtime
        else:
            spec.pop("runtimeClassName", None)
        if node:
            spec["nodeSelector"] = {"kubernetes.io/hostname": node}
        elif pool_selector:
            spec["nodeSelector"] = {"kubernetes.azure.com/agentpool": pool_selector}
        spec["tolerations"] = list(spec.get("tolerations", [])) + list(tolerations or [])
        container = spec["containers"][0]
        if command:
            container["command"] = command
        if env:
            container["env"] = [{"name": k, "valueFrom": {"fieldRef": {"fieldPath": v}}} for k, v in env.items()]
        if privileged:
            spec["securityContext"] = {"runAsUser": 0}
            container["securityContext"] = {"privileged": True, "runAsUser": 0, "allowPrivilegeEscalation": True}
        return pod

    def create(self, pod):
        self.kubectl("create", "-f", "-", ns=None, input_text=json.dumps(pod))

    def wait_ready(self, names, namespace=None, timeout=300):
        self.kubectl("wait", "--for=condition=Ready", *[f"pod/{n}" for n in names], f"--timeout={timeout}s",
                     ns=namespace or "", timeout=timeout + 60)

    def delete(self, names, namespace=None):
        if names:
            for name in names:
                text = self.kubectl("get", "pod", name, "--ignore-not-found", "-o", "json",
                                    ns=namespace or "").stdout.strip()
                if text:
                    labels = json.loads(text)["metadata"].get("labels", {})
                    if any(labels.get(key) != value for key, value in SANDBOX_LABEL.items()):
                        raise LabError(f"Pod {name} is not labeled as this lab's disposable workload; deletion refused.")
            self.kubectl("delete", "pod", *names, "--wait=true", "--timeout=180s", "--ignore-not-found",
                         ns=namespace or "")

    def get_pod(self, name, namespace=None):
        return json.loads(self.kubectl("get", "pod", name, "-o", "json", ns=namespace or "").stdout)

    def exec(self, pod, *command, namespace=None, input_text=None, check=True, timeout=None):
        flags = ["-i"] if input_text is not None else []
        return self.kubectl("exec", *flags, pod, "--", *command, ns=namespace or "", input_text=input_text,
                            check=check, timeout=timeout)

    def start_seconds(self, name, namespace=None):
        pod = self.get_pod(name, namespace)
        ready = next(c["lastTransitionTime"] for c in pod["status"]["conditions"]
                     if c["type"] == "Ready" and c["status"] == "True")
        return (parse_time(ready) - parse_time(pod["metadata"]["creationTimestamp"])).total_seconds(), pod

    def node_info(self, node=None):
        node = node or self.args.node
        data = json.loads(self.kubectl("get", "node", node, "-o", "json", ns=None).stdout)
        labels = data["metadata"].get("labels", {})
        return {"name": node, "image": labels.get("kubernetes.azure.com/node-image-version", ""),
                "kernel": data["status"]["nodeInfo"].get("kernelVersion", ""),
                "allocatable": data["status"].get("allocatable", {})}


def cpu_millis(value):
    value = str(value)
    return int(value[:-1]) if value.endswith("m") else int(float(value) * 1000)


def memory_mib(value):
    value = str(value)
    units = {"Ki": 1 / 1024, "Mi": 1, "Gi": 1024, "Ti": 1024 * 1024}
    for suffix, factor in units.items():
        if value.endswith(suffix):
            return float(value[:-2]) * factor
    return float(value) / (1024 * 1024)
