"""Compare observable boundaries between disposable normal and Kata pods."""
import json
import uuid

from labkit import LabError, write_result

FILE_WRITE = "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text(sys.argv[2])"
FILE_READ = "import json,pathlib,sys; print(json.dumps(pathlib.Path(sys.argv[1]).exists()))"
PROCESS_SCAN = """
import json, os, sys
marker = sys.argv[1].encode()
found = False
for pid in os.listdir('/proc'):
    if not pid.isdigit() or int(pid) == os.getpid():
        continue
    try:
        with open('/proc/' + pid + '/cmdline', 'rb') as stream:
            found = found or marker in stream.read().split(b'\\0')
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        continue
print(json.dumps(found))
"""
CONNECT = """
import json, socket, sys
try:
    with socket.create_connection((sys.argv[1], 8080), timeout=3):
        result = {'connected': True, 'detail': 'connected'}
except OSError as error:
    result = {'connected': False, 'detail': type(error).__name__}
print(json.dumps(result))
"""
KERNEL = """
import json, os
print(json.dumps({'release': os.uname().release}))
"""


def probe(lab, pod, code, argument, expected):
    output = lab.exec(pod, "python", "-B", "-c", code, argument).stdout
    try:
        value = json.loads(output)
    except json.JSONDecodeError as failure:
        raise LabError(f"Invalid probe result from {pod}.") from failure
    if expected is bool:
        valid = isinstance(value, bool)
    else:
        valid = isinstance(value, dict) and isinstance(value.get("connected"), bool) and isinstance(value.get("detail"), str)
    if not valid:
        raise LabError(f"Invalid probe result from {pod}.")
    return value


def kernel_check(lab, names):
    releases = []
    for name in names:
        output = lab.exec(name, "python", "-B", "-c", KERNEL).stdout
        try:
            release = json.loads(output)["release"]
        except (json.JSONDecodeError, KeyError, TypeError) as failure:
            raise LabError(f"Invalid kernel probe result from {name}.") from failure
        if not isinstance(release, str) or not release:
            raise LabError(f"Invalid kernel probe result from {name}.")
        releases.append(release)
    return {"boundary": "kernel", "source": names[0], "observer": names[1],
            "normal_kernel": releases[0], "kata_kernel": releases[1],
            "verdict": "PASS" if releases[0] != releases[1] else "FAIL"}


def verdict(local, remote):
    return "FAIL" if remote else ("PASS" if local else "INCONCLUSIVE")


def run_isolation_boundaries(lab, args):
    names = ("boundary-normal", "boundary-guest")
    markers = {name: "kata-boundary-" + uuid.uuid4().hex for name in names}
    checks, complete, error = [], False, ""
    lab.delete(names)
    try:
        for name in names:
            lab.create(lab.build_pod(
                name, runtime=None if name == names[0] else "kata-vm-isolation-v2", node=args.node,
                command=["python", "-u", "-c", "import time; time.sleep(86400)", markers[name]]))
        lab.wait_ready(names)
        path = "/workspace/kata-boundary-" + uuid.uuid4().hex
        for source, target in (names, tuple(reversed(names))):
            lab.exec(source, "python", "-B", "-c", FILE_WRITE, path, markers[source])
            local = probe(lab, source, FILE_READ, path, bool)
            remote = probe(lab, target, FILE_READ, path, bool)
            checks.append({"boundary": "workspace", "source": source, "observer": target,
                           "local_control": local, "remote_visible": remote,
                           "verdict": verdict(local, remote)})
            local = probe(lab, source, PROCESS_SCAN, markers[source], bool)
            remote = probe(lab, target, PROCESS_SCAN, markers[source], bool)
            checks.append({"boundary": "process", "source": source, "observer": target,
                           "local_control": local, "remote_visible": remote,
                           "verdict": verdict(local, remote)})
            lab.exec(source, "sh", "-c",
                     "python -B -m http.server 8080 --bind 0.0.0.0 --directory /workspace >/dev/null 2>&1 &")
            lab.sleep(2)
            address = lab.get_pod(source).get("status", {}).get("podIP")
            if not address:
                raise LabError(f"Pod {source} has no IP; network comparison is inconclusive.")
            local = probe(lab, source, CONNECT, "127.0.0.1", dict)
            remote = probe(lab, target, CONNECT, address, dict)
            checks.append({"boundary": "network", "source": source, "observer": target,
                           "local_control": local, "remote": remote,
                           "verdict": verdict(local["connected"], remote["connected"])})
            lab.exec(source, "python", "-B", "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).unlink()", path)
        checks.append(kernel_check(lab, names))
        complete = True
    except LabError as failure:
        error = str(failure)
        raise
    finally:
        try:
            lab.delete(names)
        except LabError as failure:
            complete = False
            error = (error + "; " if error else "") + str(failure)
            raise
        finally:
            write_result(args.results, "isolation-boundaries", {
                "experiment": "isolation-boundaries", "complete": complete, "checks": checks, "error": error,
                "limitations": "Process scans report only observable processes. Network failures do not identify their cause. "
                               "Pod separation is not proof of hypervisor exploit resistance."})
    for check in checks:
        detail = (f" ({check['normal_kernel']} vs {check['kata_kernel']})" if check["boundary"] == "kernel" else "")
        print(f"{check['verdict']} {check['boundary']}: {check['source']} -> {check['observer']}{detail}")
    return 0 if all(check["verdict"] == "PASS" for check in checks) else 1
