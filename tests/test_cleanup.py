import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "demo"))
from cleanup import cleanup, snapshot_cleanup
from labkit import LabError, Result


class CleanupRunner:
    def __init__(self, tags=None, exists=("true", "false"), fail_delete=False):
        self.tags = tags or {"kataLabOwner": "owner", "azd-env-name": "run"}
        self.exists = iter(exists)
        self.fail_delete = fail_delete
        self.calls = []

    def run(self, command):
        self.calls.append(command)
        if command[1:3] == ["group", "exists"]:
            return Result(next(self.exists))
        if command[1:3] == ["group", "show"]:
            return Result(json.dumps({"tags": self.tags}))
        if command[1:3] == ["aks", "list"]:
            return Result('[{"name":"cluster","nodeResourceGroup":"MC_lab_nodes"}]')
        if self.fail_delete:
            raise LabError("Azure deletion failed")
        return Result()


class CleanupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "state.json"
        self.state.write_text(json.dumps({"Subscription": "sub", "AzdEnvironment": "run",
                                          "ResourceGroup": "rg-run", "OwnershipToken": "owner"}))

    def clean(self, runner, **options):
        cleanup(self.state, "sub", "run", "rg-run", runner=runner, sleep=lambda _: None, **options)

    def test_interrupted_provisioning_can_recover_only_its_owned_group(self):
        runner = CleanupRunner(exists=("true", "true", "false"))
        self.clean(runner)
        self.assertEqual(sum(c[1:3] == ["group", "delete"] for c in runner.calls), 1)
        self.assertTrue(all("--subscription" in c and "sub" in c for c in runner.calls))
        self.assertTrue(self.state.exists())

    def test_foreign_owner_or_environment_cannot_be_deleted(self):
        for tags in ({"kataLabOwner": "foreign", "azd-env-name": "run"},
                     {"kataLabOwner": "owner", "azd-env-name": "another-run"}):
            runner = CleanupRunner(tags=tags)
            with self.assertRaisesRegex(LabError, "Both ownership"):
                self.clean(runner)
            self.assertFalse(any(c[1:3] == ["group", "delete"] for c in runner.calls))

    def test_missing_state_existing_group_is_not_deleted(self):
        self.state.unlink()
        runner = CleanupRunner()
        with self.assertRaisesRegex(LabError, "ownership state is missing"):
            self.clean(runner)
        self.assertEqual(len(runner.calls), 1)

    def test_failed_or_unconfirmed_cleanup_preserves_recovery_state(self):
        for runner in (CleanupRunner(fail_delete=True), CleanupRunner(exists=("true", "true")),
                       CleanupRunner(exists=("Forbidden",))):
            with self.assertRaises(LabError):
                self.clean(runner, attempts=1)
            self.assertTrue(self.state.exists())

    def test_context_mismatch_is_rejected_before_cloud_access(self):
        runner = CleanupRunner()
        with self.assertRaisesRegex(LabError, "context differs"):
            cleanup(self.state, "foreign", "run", "rg-run", runner=runner)
        self.assertEqual(runner.calls, [])

    def test_already_deleted_and_never_created_are_idempotent(self):
        self.clean(CleanupRunner(exists=("false",)))
        self.state.unlink()
        self.clean(CleanupRunner(exists=("false",)))

    def test_cleanup_snapshot_survives_postdown_and_checks_managed_group_without_deleting_it(self):
        state = json.loads(self.state.read_text())
        state["ClusterName"] = "cluster"
        self.state.write_text(json.dumps(state))
        snapshot = self.state.with_name("cleanup-state.json")
        snapshot_cleanup(self.state, snapshot, "sub", "run", "rg-run", runner=CleanupRunner(exists=("true",)))
        self.state.unlink()
        self.assertEqual(json.loads(snapshot.read_text())["ManagedResourceGroup"], "MC_lab_nodes")
        runner = CleanupRunner(exists=("false", "false", "true"))
        with self.assertRaisesRegex(LabError, "not confirmed"):
            cleanup(snapshot, "sub", "run", "rg-run", runner=runner, attempts=1)
        self.assertFalse(any(c[1:3] == ["group", "delete"] for c in runner.calls))


if __name__ == "__main__":
    unittest.main()
