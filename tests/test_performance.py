import contextlib
import csv
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "demo"))

import experiments
import performance
from fake_tools import FakeRunner
from labkit import Lab, LabError, Result


IMAGE = "python:test@sha256:" + "a" * 64


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(os.environ, {"LAB_FAKE_TOOLS": "1"})
        patch.start()
        self.addCleanup(patch.stop)
        directory = tempfile.TemporaryDirectory(prefix="kata-performance-")
        self.addCleanup(directory.cleanup)
        self.results = Path(directory.name)

    def run_study(self, runner, *extra):
        if "--images" not in extra:
            extra = (*extra, "--images", IMAGE)
        args = ["performance-study", "--kubeconfig", "k", "--results", str(self.results),
                "--resource-group", "rg", "--cluster", "c", "--location", "eastus2", "--iterations", "3",
                "--repeats", "1", "--parallel", "3", *extra]
        with contextlib.redirect_stdout(io.StringIO()):
            code = experiments.main(args, runner=runner)
        paths = list(self.results.glob("performance-study-*.json"))
        return code, json.loads(max(paths, key=lambda p: p.stat().st_mtime_ns).read_text()) if paths else None

    def test_plan_covers_all_four_guest_cache_combinations_and_both_probes(self):
        first = performance.trial_plan([IMAGE], 3, 5)
        self.assertEqual(len(first), 24)
        self.assertEqual(first, performance.trial_plan([IMAGE], 3, 5))
        self.assertNotEqual(first, performance.trial_plan([IMAGE], 3, 6))
        for repeat in range(1, 4):
            trials = [t for t in first if t["repeat"] == repeat]
            self.assertEqual({(t["mode"], t["cache"], t["probe"]) for t in trials},
                             {(m, c, p) for m in ("cold", "template") for c in ("cold", "warm")
                              for p in ("exec", "http")})
        self.assertEqual({first[i]["mode"] for i in range(0, len(first), 2)}, {"cold", "template"})

    def test_complete_study_retains_phases_cache_calibration_and_fresh_pool_identity(self):
        runner = FakeRunner()
        code, report = self.run_study(runner)
        self.assertEqual(code, 0)
        self.assertTrue(report["passed"])
        self.assertTrue(report["complete"])
        self.assertEqual(len(report["trials"]), 8)
        self.assertEqual(len({t["node_uid"] for t in report["trials"]}), 8)
        self.assertEqual(len(report["summary"]), 16)
        self.assertEqual(report["guest_boot"]["status"], "unmeasured")
        self.assertRegex(report["provenance"]["commit_sha"], r"^[0-9a-f]{40}$")
        self.assertEqual(report["environment"]["kubernetes_version"], "1.37.1")
        self.assertEqual(report["environment"]["region"], "eastus2")
        self.assertEqual(report["parameters"], {
            "repeats": 1, "iterations": 3, "parallel": 3, "seed": 0, "images": [IMAGE],
            "comparisons": "95% bootstrap over independent pool-pair median differences"})
        self.assertEqual(runner.pods, {})
        self.assertEqual(runner.pools, set())
        self.assertEqual(runner.daemonsets, {})
        with (self.results / report["csv"]).open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 48)
        self.assertEqual({r["GuestBootSeconds"] for r in rows}, {""})
        self.assertEqual({r["PullEvidence"] for r in rows}, {"cached", "pull-observed"})
        self.assertTrue(all(r["CommitSHA"] == report["provenance"]["commit_sha"] for r in rows))
        self.assertEqual({r["KubernetesVersion"] for r in rows}, {"1.37.1"})
        self.assertEqual({r["Region"] for r in rows}, {"eastus2"})
        self.assertEqual({r["VmSize"] for r in rows}, {"Standard_D4ads_v6"})
        self.assertEqual({r["NodeImage"] for r in rows}, {"AKSAzureLinux-V3gen2-202611.13.0"})
        self.assertEqual({r["Repeats"] for r in rows}, {"1"})
        self.assertEqual({r["Iterations"] for r in rows}, {"3"})
        self.assertEqual({r["Parallel"] for r in rows}, {"3"})
        self.assertEqual({r["Seed"] for r in rows}, {"0"})
        self.assertEqual({r["Images"] for r in rows}, {json.dumps([IMAGE], separators=(",", ":"))})
        self.assertEqual({r["EventSHA"] for r in rows}, {report["provenance"]["event_sha"] or ""})
        self.assertEqual({r["RunID"] for r in rows}, {report["provenance"]["run_id"] or ""})
        self.assertEqual({r["RunAttempt"] for r in rows}, {report["provenance"]["run_attempt"] or ""})
        for trial in report["trials"]:
            self.assertEqual(trial["probe_calibration"]["exec_roundtrip_seconds"]["n"], 5)
            for load in trial["loads"]:
                for batch in load["batches"]:
                    self.assertTrue(batch["cache_evidence_verified"])
                    self.assertEqual(batch["failures"], 0)
                    if batch["ready_client_seconds"] > 0:
                        self.assertEqual(batch["throughput_pods_per_second"],
                                         batch["ready"] / batch["ready_client_seconds"])
                    else:
                        self.assertIsNone(batch["throughput_pods_per_second"])
                    self.assertIn("conditions", batch["before"])
        adds = [c for c in runner.calls if c[0] == "az" and "add" in c]
        self.assertTrue(all(c[c.index("-n") + 1] == "katastudy" for c in adds))
        self.assertEqual(len(report["comparisons"]), 8)
        self.assertTrue(all(c["confidence_interval_seconds"]["low"] is None for c in report["comparisons"]))

    def test_zero_duration_throughput_is_unavailable_and_excluded_from_summary(self):
        sample_batch = performance.sample_batch

        def zero_duration(lab, *args):
            with mock.patch.object(lab, "now", return_value=1.0):
                return sample_batch(lab, *args)

        with mock.patch.object(performance, "sample_batch", side_effect=zero_duration):
            code, report = self.run_study(FakeRunner())
        self.assertEqual(code, 0)
        batches = [b for t in report["trials"] for load in t["loads"] for b in load["batches"]]
        self.assertTrue(all(b["ready_client_seconds"] == 0 for b in batches))
        self.assertTrue(all(b["throughput_pods_per_second"] is None for b in batches))
        self.assertTrue(all(g["batch_throughput_pods_per_second"] is None for g in report["summary"]))

        batches[0]["throughput_pods_per_second"] = 2.0
        summary = performance.summarize(report["trials"])
        self.assertEqual(sum(g["batch_throughput_pods_per_second"]["n"]
                             for g in summary if g["batch_throughput_pods_per_second"]), 1)

    def test_multiple_images_and_independent_pool_intervals_are_kept_separate(self):
        second = IMAGE.replace("a" * 64, "b" * 64)
        code, report = self.run_study(FakeRunner(), "--images", IMAGE + "," + second, "--repeats", "3")
        self.assertEqual(code, 0)
        self.assertEqual(len(report["trials"]), 48)
        self.assertEqual({g["image"] for g in report["summary"]}, {IMAGE, second})
        self.assertTrue(all(c["confidence_interval_seconds"]["low"] is not None for c in report["comparisons"]))
        self.assertTrue(all(g["independent_pool_medians"]["n"] == 3 for g in report["summary"]))

    def test_invalid_images_are_rejected_before_pool_creation(self):
        for image in ("python:latest", IMAGE + ";touch /bad", IMAGE + "," + IMAGE):
            runner = FakeRunner()
            code, report = self.run_study(runner, "--images", image)
            self.assertEqual(code, 2)
            self.assertIsNone(report)
            self.assertFalse(any(c[0] == "az" for c in runner.calls))

    def test_pod_variants_keep_isolation_resources_and_only_change_probe(self):
        args = experiments.build_parser().parse_args(["performance-study"])
        lab = Lab(args, runner=FakeRunner())
        for probe in ("exec", "http"):
            pod = performance.workload(lab, "study", "node", IMAGE, probe, "batch")
            spec = pod["spec"]
            container = spec["containers"][0]
            self.assertEqual(spec["runtimeClassName"], "kata-vm-isolation-v2")
            self.assertFalse(spec["automountServiceAccountToken"])
            self.assertTrue(spec["securityContext"]["runAsNonRoot"])
            self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
            self.assertEqual(container["resources"]["requests"]["memory"], "2Gi")
            self.assertIn("exec" if probe == "exec" else "httpGet", container["readinessProbe"])

    def test_cache_verification_failure_keeps_partial_report_and_cleans_resources(self):
        runner = FakeRunner()
        original = runner._kubectl

        def malformed_cache(argv, input_text):
            if "logs" in argv and any(str(a).startswith("cache-") for a in argv):
                return Result("missing evidence")
            return original(argv, input_text)

        runner._kubectl = malformed_cache
        code, report = self.run_study(runner)
        self.assertEqual(code, 2)
        self.assertFalse(report["complete"])
        self.assertFalse(report["passed"])
        self.assertEqual(runner.pods, {})
        self.assertEqual(runner.pools, set())

    def test_missing_pull_evidence_is_not_a_successful_cold_cache_study(self):
        runner = FakeRunner()
        original = runner._get

        def no_events(argv, namespace):
            return Result('{"items": []}') if argv[0] == "events" else original(argv, namespace)

        runner._get = no_events
        code, report = self.run_study(runner)
        self.assertEqual(code, 1)
        self.assertTrue(report["complete"])
        self.assertFalse(report["passed"])
        self.assertTrue(all(g["unverified_cache_batches"] > 0 for g in report["summary"]))
        self.assertTrue(all(c["confidence_interval_seconds"]["low"] is None for c in report["comparisons"]))

    def test_capacity_failures_and_foreign_pool_are_not_reported_as_success(self):
        runner = FakeRunner(capacity=1)
        code, report = self.run_study(runner)
        self.assertEqual(code, 1)
        self.assertTrue(report["complete"])
        self.assertTrue(any(g["failures"] > 0 for g in report["summary"]))
        self.assertEqual(runner.pods, {})
        self.assertEqual(runner.pools, set())
        foreign = FakeRunner(pools=["katastudy"])
        code, report = self.run_study(foreign)
        self.assertEqual(code, 2)
        self.assertFalse(report["complete"])
        self.assertEqual(foreign.pools, {"katastudy"})

    def test_missing_metrics_are_explicit_and_guest_boot_is_never_inferred(self):
        runner = FakeRunner()
        original = runner._kubectl

        def no_metrics(argv, input_text):
            return Result("", "metrics-server unavailable", 1) if "top" in argv else original(argv, input_text)

        runner._kubectl = no_metrics
        code, report = self.run_study(runner)
        self.assertEqual(code, 0)
        snapshot = report["trials"][0]["loads"][0]["batches"][0]["before"]
        self.assertIsNone(snapshot["metrics"])
        self.assertEqual(snapshot["metrics_error"], "metrics-server unavailable")
        pod = {"status": {"conditions": [
            {"type": "PodScheduled", "status": "True", "lastTransitionTime": "2026-01-01T00:00:01Z"},
            {"type": "PodReadyToStartContainers", "status": "True", "lastTransitionTime": "2026-01-01T00:00:03Z"}]}}
        self.assertEqual(performance.sandbox_ready_seconds(pod), 2.0)
        self.assertIsNone(performance.sandbox_ready_seconds({"status": {}}))

    def test_application_marker_and_calibration_fail_explicitly_on_bad_evidence(self):
        for output in ("", "STUDY_APP {}\n", 'STUDY_APP {"init_seconds": -1}\n'):
            with self.assertRaises(LabError):
                performance.app_init_seconds(output)
        self.assertEqual(performance.app_init_seconds('STUDY_APP {"init_seconds": 0.02}\n'), 0.02)
        for output in ('{}', '{"http_seconds": -1}', '{"http_seconds": 2}'):
            lab = mock.Mock()
            lab.now.side_effect = [1.0, 2.0]
            lab.exec.return_value = Result(output)
            with self.assertRaises(LabError):
                performance.calibrate(lab, "study")

    def test_cache_image_names_normalize_tags_and_docker_hub_aliases(self):
        self.assertEqual(performance.canonical_image(IMAGE),
                         "docker.io/library/python@sha256:" + "a" * 64)
        self.assertEqual(performance.canonical_image("registry.example:5000/team/python:v1@sha256:" + "a" * 64),
                         "registry.example:5000/team/python@sha256:" + "a" * 64)


if __name__ == "__main__":
    unittest.main()
