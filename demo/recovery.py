"""Opt-in, bounded failure exercises on disposable lab pods or a temporary pool."""
import json

from labkit import LabError, write_result


def capture(lab, name):
    pod = lab.get_pod(name)
    logs = lab.kubectl("logs", name, "--tail=30", check=False)
    return {"status": pod.get("status", {}), "logs": logs.stdout[-2000:],
            "log_exit_code": logs.returncode, "log_error": logs.stderr[-300:]}


def memory_failure(lab, args):
    name = "recovery-memory"
    pod = lab.build_pod(name, node=args.node, labels={"lab-experiment": "failure-recovery"},
                        command=["timeout", "90", "python", "-u", "-c",
                                 "blocks=[]\nfor i in range(48):\n blocks.append(bytearray(64*1024*1024))\n"
                                 " print((i+1)*64, flush=True)\n"])
    lab.create(pod)
    deadline = lab.now() + 120
    while lab.now() < deadline:
        data = lab.get_pod(name)
        statuses = data.get("status", {}).get("containerStatuses", [])
        terminated = [item["state"]["terminated"] for item in statuses if item.get("state", {}).get("terminated")]
        if terminated:
            evidence = capture(lab, name)
            passed = terminated[0].get("reason") == "OOMKilled"
            return {"check": "memory-exhaustion", "passed": passed, "expected": "container terminates as OOMKilled",
                    "observed": terminated[0], "evidence": evidence}
        lab.sleep(2)
    return {"check": "memory-exhaustion", "passed": False, "expected": "OOMKilled within 120 seconds",
            "observed": "termination not observed", "evidence": capture(lab, name)}


def disposable_checks(lab, args, rows):
    name = "recovery-session"
    lab.delete([name, "recovery-memory"])
    try:
        lab.create(lab.build_pod(name, node=args.node, labels={"lab-experiment": "failure-recovery"}))
        lab.wait_ready([name])
        timeout = lab.exec(name, "timeout", "2", "python", "-B", "-c", "import time; time.sleep(10)", check=False,
                           timeout=20)
        alive = lab.exec(name, "python", "-B", "-c", "print('ALIVE')")
        rows.append({"check": "command-timeout", "passed": timeout.returncode == 124 and alive.stdout.strip() == "ALIVE",
                     "expected": "exit 124 and guest remains usable", "exit_code": timeout.returncode,
                     "guest_alive": alive.stdout.strip(), "stderr": timeout.stderr[-300:]})
        old_uid = lab.get_pod(name)["metadata"]["uid"]
        lab.exec(name, "python", "-B", "-c",
                 "from pathlib import Path; Path('/workspace/recovery-marker').write_text('old-session')")
        lab.delete([name])
        lab.create(lab.build_pod(name, node=args.node, labels={"lab-experiment": "failure-recovery"}))
        lab.wait_ready([name])
        new_uid = lab.get_pod(name)["metadata"]["uid"]
        marker = lab.exec(name, "python", "-B", "-c",
                          "from pathlib import Path; print(Path('/workspace/recovery-marker').exists())")
        rows.append({"check": "pod-replacement", "passed": old_uid != new_uid and marker.stdout.strip() == "False",
                     "expected": "new pod UID and no old memory-backed workspace", "uid_changed": old_uid != new_uid,
                     "marker_present": marker.stdout.strip()})
        rows.append(memory_failure(lab, args))
    finally:
        lab.delete([name, "recovery-memory"])


def node_replacement(lab, args, rows):
    from experiments import COLD_TOLERATION, temporary_pool
    name = "recovery-node-session"
    old_uid = ""
    try:
        with temporary_pool(lab, args, "katarecover") as (node, _):
            old_uid = json.loads(lab.kubectl("get", "node", node, "-o", "json", ns=None).stdout)["metadata"]["uid"]
            lab.create(lab.build_pod(name, node=node, tolerations=[COLD_TOLERATION],
                                     labels={"lab-experiment": "failure-recovery"}))
            lab.wait_ready([name])
            lab.exec(name, "python", "-B", "-c",
                     "from pathlib import Path; Path('/workspace/recovery-marker').write_text('old-node')")
            # Keep the session until the disposable pool is removed: there is no recovery of its emptyDir.
        gone = False
        deadline = lab.now() + 300
        while lab.now() < deadline:
            gone = lab.kubectl("get", "node", node, "--ignore-not-found", "-o", "json", ns=None).stdout.strip() == ""
            if gone:
                break
            lab.sleep(5)
        if not gone:
            raise LabError("The old temporary node did not disappear; refusing to report replacement.")
        lab.delete([name])
        with temporary_pool(lab, args, "katarecover") as (new_node, _):
            new_uid = json.loads(lab.kubectl("get", "node", new_node, "-o", "json", ns=None).stdout)["metadata"]["uid"]
            lab.create(lab.build_pod(name, node=new_node, tolerations=[COLD_TOLERATION],
                                     labels={"lab-experiment": "failure-recovery"}))
            lab.wait_ready([name])
            marker = lab.exec(name, "python", "-B", "-c",
                              "from pathlib import Path; print(Path('/workspace/recovery-marker').exists())")
            rows.append({"check": "node-replacement", "passed": gone and old_uid != new_uid and marker.stdout.strip() == "False",
                         "expected": "old node absent, fresh Ready Kata node and no old workspace",
                         "old_node_absent": gone, "node_uid_changed": old_uid != new_uid,
                         "marker_present": marker.stdout.strip(),
                         "method": "delete and recreate only the temporary katarecover pool; not graceful rescheduling"})
            lab.delete([name])
    finally:
        lab.delete([name])


def run_recovery(lab, args):
    rows, complete, error = [], False, ""
    try:
        if args.recovery == "node":
            node_replacement(lab, args, rows)
        else:
            disposable_checks(lab, args, rows)
        complete = True
    except LabError as failure:
        error = str(failure)
        raise
    finally:
        passed = complete and bool(rows) and all(row["passed"] for row in rows)
        write_result(args.results, "failure-recovery", {"experiment": "failure-recovery", "mode": args.recovery,
                                                       "complete": complete, "passed": passed, "checks": rows,
                                                       "error": error})
    for row in rows:
        print(f"{'PASS' if row['passed'] else 'FAIL'} {row['check']}: expected {row['expected']}")
    return 0 if passed else 1
