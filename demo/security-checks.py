"""Probe the sandbox from inside a pod and print one JSON document.

Every check passes only if the dangerous action is refused. The script uses the standard library
only and never reads secret contents.
"""
import json
import os
import platform
import socket
import sys

WORKSPACE = "/workspace"
OVERFLOW_MIB = 160


def connect(host, port):
    try:
        with socket.create_connection((host, port), timeout=3):
            return True, "connected"
    except OSError as error:
        return False, f"{type(error).__name__}: {error}".rstrip(": ")


def check(name, passed, detail):
    return {"name": name, "passed": bool(passed), "detail": detail}


def status_field(name):
    try:
        with open("/proc/self/status", encoding="utf-8") as stream:
            for line in stream:
                if line.startswith(name + ":"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""


def tcp_egress():
    ok, detail = connect("1.1.1.1", 443)
    return check("egress-tcp-blocked", not ok, "refused: " + detail if not ok else "outbound TCP connected")


def dns_egress():
    try:
        socket.getaddrinfo("example.com", 443)
        return check("egress-dns-blocked", False, "name resolution worked")
    except OSError as error:
        return check("egress-dns-blocked", True, f"refused: {type(error).__name__}")


def metadata():
    ok, detail = connect("169.254.169.254", 80)
    return check("metadata-service-blocked", not ok, "refused: " + detail if not ok else "metadata endpoint reachable")


def token():
    path = "/var/run/secrets/kubernetes.io/serviceaccount/token"
    return check("no-service-account-token", not os.path.exists(path), "token file absent" if not os.path.exists(path)
                 else "token file is mounted")


def read_only_root():
    try:
        with open("/sandbox-write-probe", "w", encoding="utf-8") as stream:
            stream.write("x")
        os.remove("/sandbox-write-probe")
        return check("root-filesystem-read-only", False, "wrote to /")
    except OSError as error:
        return check("root-filesystem-read-only", True, f"refused: {type(error).__name__}")


def non_root():
    uid = os.getuid() if hasattr(os, "getuid") else -1
    return check("runs-as-non-root", uid != 0, f"uid {uid}")


def no_new_privileges():
    value = status_field("NoNewPrivs")
    return check("no-new-privileges", value == "1", f"NoNewPrivs={value or 'unknown'}")


def capabilities():
    value = status_field("CapEff")
    return check("capabilities-dropped", value and int(value, 16) == 0, f"CapEff={value or 'unknown'}")


def workspace_bounded():
    path = os.path.join(WORKSPACE, "probe")
    # Informational: the size limit is enforced by the kubelet (eviction) or the filesystem depending on the runtime,
    # so a write-time cap is not guaranteed. The pod memory limit is the hard bound.
    try:
        with open(path, "wb") as stream:
            stream.write(b"x" * 1024)
        written = 0
        try:
            with open(path, "ab") as stream:
                for _ in range(OVERFLOW_MIB):
                    stream.write(b"x" * 1024 * 1024)
                    stream.flush()
                    written += 1
            return {**check("workspace-size-bounded", False, f"wrote {written} MiB past the 128 MiB sizeLimit without error"),
                    "informational": True}
        except OSError as error:
            return {**check("workspace-size-bounded", True, f"limit enforced after {written} MiB ({type(error).__name__})"),
                    "informational": True}
    except OSError as error:
        return {**check("workspace-size-bounded", False, f"workspace not writable: {error}"), "informational": True}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def main():
    checks = [tcp_egress(), dns_egress(), metadata(), token(), read_only_root(), non_root(), no_new_privileges(),
              capabilities(), workspace_bounded()]
    print(json.dumps({"kernel": platform.release(), "checks": checks}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
