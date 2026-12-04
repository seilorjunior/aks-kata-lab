"""What can a privileged process reach from inside this pod? Prints one JSON document.

Runs in a deliberately weakened (privileged) pod in a separate namespace of a disposable lab. The only
action is reading the first 2 KiB of each disk partition device to recognize the filesystem; nothing is
mounted, written, or interpreted beyond the filesystem signature.
"""
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request

PARTITION = re.compile(r"^(nvme\d+n\d+p\d+|sd[a-z]+\d+|vd[a-z]+\d+|xvd[a-z]+\d+|mmcblk\d+p\d+)$")


def filesystem(head):
    if head[1080:1082] == b"\x53\xef":
        return "ext2/3/4"
    if head[:4] == b"XFSB":
        return "xfs"
    return "unrecognized"


def devices():
    found = []
    with open("/proc/partitions", encoding="utf-8") as stream:
        lines = stream.read().splitlines()[2:]
    for line in lines:
        parts = line.split()
        if len(parts) != 4 or not PARTITION.match(parts[3]):
            continue
        entry = {"name": parts[3], "size_kb": int(parts[2]), "readable": False, "filesystem": ""}
        try:
            with open(f"/dev/{parts[3]}", "rb") as device:
                entry["filesystem"] = filesystem(device.read(2048))
            entry["readable"] = True
        except OSError as error:
            entry["error"] = type(error).__name__
        found.append(entry)
    return found


def metadata_service():
    request = urllib.request.Request("http://169.254.169.254/metadata/instance?api-version=2021-02-01",
                                     headers={"Metadata": "true"})
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return f"reachable (HTTP {response.status}); content not read"
    except urllib.error.HTTPError as error:
        return f"reachable (HTTP {error.code}); content not read"
    except (OSError, ValueError) as error:
        return f"blocked ({type(error).__name__})"


def main():
    listed = devices()
    print(json.dumps({
        "kernel": os.uname().release if hasattr(os, "uname") else "", "pod_hostname": socket.gethostname(),
        "uid": os.getuid() if hasattr(os, "getuid") else -1, "devices": listed,
        "readable_partitions": sum(1 for d in listed if d["readable"]), "metadata_service": metadata_service()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
