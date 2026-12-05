"""Fail-closed cleanup for one recorded CI lab; never infer a deletion target."""
import argparse
import json
import sys
import time
from pathlib import Path

from labkit import LabError, Runner


def group_exists(runner, subscription, group):
    value = runner.run(["az", "group", "exists", "-n", group, "--subscription", subscription,
                        "--only-show-errors", "-o", "tsv"]).stdout.strip()
    if value not in ("true", "false"):
        raise LabError("Azure returned an invalid group-existence response; retaining recovery state.")
    return value == "true"


def read_owned_context(state_path, subscription, environment, group):
    state = json.loads(state_path.read_text(encoding="utf-8-sig"))
    if (state.get("Subscription"), state.get("AzdEnvironment"), state.get("ResourceGroup")) != (
            subscription, environment, group) or not state.get("OwnershipToken"):
        raise LabError("Cleanup context differs from recorded ownership. Automatic deletion refused.")
    return state


def snapshot_cleanup(state_path, snapshot_path, subscription, environment, group, runner=None):
    """Keep ownership and managed-group evidence even when azd's postdown removes its state."""
    runner = runner or Runner()
    if not state_path.is_file():
        if group_exists(runner, subscription, group):
            raise LabError("Resources exist but ownership state is missing. Cleanup snapshot refused.")
        return
    state = read_owned_context(state_path, subscription, environment, group)
    if group_exists(runner, subscription, group):
        clusters = json.loads(runner.run(["az", "aks", "list", "-g", group, "--subscription", subscription,
                                          "--only-show-errors", "-o", "json"]).stdout)
        matches = [c for c in clusters if c.get("name") == state.get("ClusterName")]
        if len(matches) > 1:
            raise LabError("Unexpected cluster list; cleanup snapshot refused.")
        if matches:
            managed = matches[0].get("nodeResourceGroup")
            if not isinstance(managed, str) or not managed:
                raise LabError("Managed node resource group was not reported; verify it manually.")
            state["ManagedResourceGroup"] = managed
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(json.dumps(state), encoding="utf-8")


def verify_absence(runner, subscription, group, managed, sleep, attempts):
    for index in range(attempts):
        main_absent = not group_exists(runner, subscription, group)
        managed_absent = not managed or not group_exists(runner, subscription, managed)
        if main_absent and managed_absent:
            print("Verified: dedicated and recorded managed resource groups are absent.")
            return
        if index + 1 < attempts:
            sleep(10)
    raise LabError("Resource group deletion was not confirmed. Resources may still bill; retain state and inspect Azure.")


def cleanup(state_path, subscription, environment, group, runner=None, sleep=time.sleep, attempts=30):
    runner = runner or Runner()
    if not state_path.is_file():
        if group_exists(runner, subscription, group):
            raise LabError("Resources exist but ownership state is missing. Inspect Azure; automatic deletion refused.")
        print("Verified: no resource group exists; no ownership state was created.")
        return
    state = read_owned_context(state_path, subscription, environment, group)
    managed = state.get("ManagedResourceGroup", "")
    if not group_exists(runner, subscription, group):
        if managed:
            verify_absence(runner, subscription, group, managed, sleep, attempts)
        else:
            print("Verified: the recorded resource group is already absent.")
        return
    data = json.loads(runner.run(["az", "group", "show", "-n", group, "--subscription", subscription,
                                  "--only-show-errors", "-o", "json"]).stdout)
    tags = data.get("tags") or {}
    if tags.get("kataLabOwner") != state["OwnershipToken"] or tags.get("azd-env-name") != environment:
        raise LabError("Both ownership and environment tags must match. Automatic deletion refused.")
    runner.run(["az", "group", "delete", "-n", group, "--subscription", subscription,
                "--only-show-errors", "--yes", "--no-wait"])
    verify_absence(runner, subscription, group, managed, sleep, attempts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--subscription", required=True)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--resource-group", required=True)
    parser.add_argument("--snapshot", type=Path, help="Record cleanup state before azd down; do not delete resources.")
    args = parser.parse_args()
    try:
        if args.snapshot:
            snapshot_cleanup(args.state, args.snapshot, args.subscription, args.environment, args.resource_group)
        else:
            cleanup(args.state, args.subscription, args.environment, args.resource_group)
    except (LabError, OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
