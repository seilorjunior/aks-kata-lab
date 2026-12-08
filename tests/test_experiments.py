import contextlib
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "demo"))

import agent_loop  # noqa: E402
import experiments  # noqa: E402
import isolation  # noqa: E402
import labkit  # noqa: E402
from fake_tools import FakeRunner  # noqa: E402


class ExperimentCase(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"LAB_FAKE_TOOLS": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        directory = tempfile.TemporaryDirectory(prefix="kata-exp-")
        self.addCleanup(directory.cleanup)
        self.results = Path(directory.name)

    def run_experiment(self, name, runner, *extra):
        argv = [name, "--kubeconfig", "k", "--node", "aks-kata-node", "--results", str(self.results),
                "--resource-group", "rg", "--cluster", "c", "--subscription", "sub", *extra]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = experiments.main(argv, runner=runner)
        return code, out.getvalue()

    def latest(self, stem):
        files = sorted(self.results.glob(f"{stem}-*.json"))
        self.assertTrue(files, f"no {stem} result written")
        return json.loads(files[-1].read_text())


class SecurityTests(ExperimentCase):
    def test_all_checks_pass_including_ingress_and_pods_are_removed(self):
        runner = FakeRunner()
        code, out = self.run_experiment("security", runner)
        self.assertEqual(code, 0, out)
        report = self.latest("security")
        self.assertEqual(len(report["checks"]), 10)
        self.assertIn("ingress-blocked", [c["name"] for c in report["checks"]])
        self.assertIn("Sandbox policy: 9 of 9 enforced checks passed", out)
        self.assertIn("workspace-size-bounded (normal runc pod, control)", out)
        self.assertEqual(runner.pods, {})

    def test_informational_finding_never_fails_the_gate_but_is_shown(self):
        runner = FakeRunner(security_fail="workspace-size-bounded")
        code, out = self.run_experiment("security", runner)
        self.assertEqual(code, 0, out)
        self.assertIn("INFO workspace-size-bounded", out)
        self.assertIn("1 informational finding", out)

    def test_one_failed_check_fails_the_experiment(self):
        code, out = self.run_experiment("security", FakeRunner(security_fail="egress-tcp-blocked"))
        self.assertEqual(code, 1)
        self.assertIn("FAIL egress-tcp-blocked", out)
        self.assertFalse(self.latest("security")["passed"])

    def test_probe_script_reports_every_check_name(self):
        script = ROOT / "demo" / "security-checks.py"
        run = subprocess.run([sys.executable, "-B", str(script)], capture_output=True, text=True, timeout=60)
        report = json.loads(run.stdout.strip().splitlines()[-1])
        self.assertEqual([c["name"] for c in report["checks"]],
                         ["egress-tcp-blocked", "egress-dns-blocked", "metadata-service-blocked", "no-service-account-token",
                          "root-filesystem-read-only", "runs-as-non-root", "no-new-privileges", "capabilities-dropped",
                          "workspace-size-bounded"])


class BlastRadiusTests(ExperimentCase):
    def test_runc_exposed_and_kata_contained_is_a_demonstration(self):
        runner = FakeRunner()
        code, out = self.run_experiment("blast-radius", runner)
        self.assertEqual(code, 0, out)
        self.assertIn("DEMONSTRATED", out)
        self.assertEqual(runner.pods, {})
        self.assertTrue(any(c[-1] == "--ignore-not-found" and "namespace" in c for c in runner.calls))
        privileged = [c for c in runner.calls if c[:2] == ["kubectl", "--kubeconfig"]]
        self.assertTrue(privileged)

    def test_exposed_kata_pod_fails(self):
        code, out = self.run_experiment("blast-radius", FakeRunner(kata_exposed=True))
        self.assertEqual(code, 1)
        self.assertIn("FAILED", out)

    def test_unexposed_runc_pod_is_inconclusive_not_a_pass(self):
        code, out = self.run_experiment("blast-radius", FakeRunner(runc_exposed=False))
        self.assertEqual(code, 0)
        self.assertIn("INCONCLUSIVE", out)


class IsolationBoundaryTests(ExperimentCase):
    def test_both_directions_require_local_controls_and_cleanup(self):
        runner = FakeRunner()
        code, out = self.run_experiment("isolation-boundaries", runner)
        self.assertEqual(code, 0, out)
        report = self.latest("isolation-boundaries")
        self.assertTrue(report["complete"])
        self.assertEqual(len(report["checks"]), 8)
        self.assertEqual([c["boundary"] for c in report["checks"][-2:]], ["kernel", "resources"])
        self.assertEqual(report["checks"][-1]["kata"], {"mem_total_mib": 2048, "cpus": 1})
        self.assertTrue(all(c["verdict"] in ("PASS", "INFO") for c in report["checks"]))
        self.assertEqual(runner.pods, {})

    def test_missing_local_control_is_inconclusive_and_visible_process_fails(self):
        for fault, verdict in (("process-control", "INCONCLUSIVE"), ("process-leak", "FAIL"),
                               ("network-control", "INCONCLUSIVE"), ("network-leak", "FAIL"),
                               ("kernel-same", "FAIL")):
            with self.subTest(fault=fault):
                runner = FakeRunner(boundary_fault=fault)
                code, _ = self.run_experiment("isolation-boundaries", runner)
                self.assertEqual(code, 1)
                self.assertIn(verdict, [c["verdict"] for c in self.latest("isolation-boundaries")["checks"]])
                self.assertEqual(runner.pods, {})

    @unittest.skipUnless(sys.platform.startswith("linux"), "process probe requires Linux /proc")
    def test_process_probe_finds_a_real_marker_and_excludes_itself(self):
        marker = "kata-test-marker-4c298bd9"
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", marker])
        self.addCleanup(lambda: process.wait() if process.poll() is not None else (process.terminate(), process.wait()))
        found = subprocess.run([sys.executable, "-c", isolation.PROCESS_SCAN, marker],
                               capture_output=True, text=True, check=True, timeout=10)
        self.assertTrue(json.loads(found.stdout))
        missing = subprocess.run([sys.executable, "-c", isolation.PROCESS_SCAN, marker + "-missing"],
                                 capture_output=True, text=True, check=True, timeout=10)
        self.assertFalse(json.loads(missing.stdout))

    def test_interrupted_probe_keeps_partial_report_and_removes_pods(self):
        class InterruptedRunner(FakeRunner):
            def _exec(self, argv, input_text):
                if any("marker in stream.read().split" in item for item in argv):
                    return labkit.Result("", "probe interrupted", 1)
                return super()._exec(argv, input_text)

        runner = InterruptedRunner()
        code, _ = self.run_experiment("isolation-boundaries", runner)
        self.assertEqual(code, 2)
        report = self.latest("isolation-boundaries")
        self.assertFalse(report["complete"])
        self.assertEqual(len(report["checks"]), 1)
        self.assertIn("probe interrupted", report["error"])
        self.assertEqual(runner.pods, {})

    def test_bad_probe_output_is_an_error_not_an_isolation_pass(self):
        class InvalidRunner(FakeRunner):
            def _exec(self, argv, input_text):
                if any("json.dumps(pathlib.Path" in item for item in argv):
                    return labkit.Result('"false"')
                return super()._exec(argv, input_text)

        runner = InvalidRunner()
        code, _ = self.run_experiment("isolation-boundaries", runner)
        self.assertEqual(code, 2)
        self.assertIn("Invalid probe result", self.latest("isolation-boundaries")["error"])
        self.assertEqual(runner.pods, {})


class ConcurrencyTests(ExperimentCase):
    def test_pods_beyond_node_capacity_stay_pending_and_are_reported(self):
        runner = FakeRunner(capacity=3)
        code, out = self.run_experiment("concurrency", runner, "--parallel", "6", "--timeout", "0")
        self.assertEqual(code, 0, out)
        report = self.latest("concurrency")
        self.assertEqual((report["ready"], report["not_ready"], report["predicted_max_pods"]), (3, 3, 3))
        self.assertIn("Insufficient cpu", report["not_ready_reasons"][0]["reason"])
        self.assertEqual(runner.pods, {})


class MemoryTests(ExperimentCase):
    def test_per_pod_cost_per_runtime(self):
        code, out = self.run_experiment("memory", FakeRunner(), "--parallel", "2", "--settle", "0", "--sample-interval", "0")
        self.assertEqual(code, 0, out)
        rows = {r["name"]: r for r in self.latest("memory")["runtimes"]}
        self.assertEqual([rows[n]["per_pod_mib"] for n in ("runc", "kata-v1", "kata-v2")], [40, 350, 150])
        self.assertEqual(rows["kata-v1"]["overhead"]["memory_mib"], 600)
        self.assertEqual(rows["kata-v2"]["overhead"]["memory_mib"], 32)

    def test_unsupported_runtime_is_reported_not_hidden(self):
        runner = FakeRunner(v1_unsupported=True)
        code, _ = self.run_experiment("memory", runner, "--parallel", "2", "--settle", "0", "--sample-interval", "0")
        self.assertEqual(code, 0)
        rows = {r["name"]: r for r in self.latest("memory")["runtimes"]}
        self.assertTrue(rows["kata-v1"]["status"].startswith("not measured"))
        self.assertEqual(rows["kata-v2"]["status"], "measured")
        self.assertEqual(runner.pods, {})


class ColdRepeatTests(ExperimentCase):
    def test_each_repeat_uses_a_fresh_pool_that_is_deleted_and_csv_matches_benchmark_format(self):
        runner = FakeRunner()
        code, out = self.run_experiment("cold-repeat", runner, "--repeats", "2", "--iterations", "3")
        self.assertEqual(code, 0, out)
        self.assertEqual(runner.pools, set())
        adds = [c for c in runner.calls if c[:4] == ["az", "aks", "nodepool", "add"]]
        deletes = [c for c in runner.calls if c[:4] == ["az", "aks", "nodepool", "delete"]]
        self.assertEqual((len(adds), len(deletes)), (2, 2))
        self.assertIn("kata-cold=true:NoSchedule", adds[0])
        csvs = sorted(self.results.glob("cold-*.csv"))
        self.assertEqual(len(csvs), 2)
        with csvs[0].open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([r["Iteration"] for r in rows], ["1", "2", "3"])
        self.assertEqual(list(rows[0]), ["Mode", "Iteration", "Node", "CreatedUtc", "ReadyUtc", "Seconds", "ClientSeconds",
                                         "NodeImage", "ImageID", "Harness"])
        self.assertEqual({r["Mode"] for r in rows}, {"cold"})
        self.assertEqual(len(self.latest("cold-repeat")["repeats"]), 2)

    def test_existing_pool_is_never_touched(self):
        runner = FakeRunner(pools=["katacold"])
        code, _ = self.run_experiment("cold-repeat", runner, "--iterations", "3")
        self.assertEqual(code, 2)
        self.assertFalse([c for c in runner.calls if c[:4] == ["az", "aks", "nodepool", "delete"]])

    def test_interrupted_pool_creation_is_cleaned_up_and_failure_remains_visible(self):
        runner = FakeRunner(fail_pool_add=True)
        code, _ = self.run_experiment("cold-repeat", runner, "--iterations", "3")
        self.assertEqual(code, 2)
        self.assertEqual(runner.pools, set())
        self.assertFalse(self.latest("cold-repeat")["complete"])

    def test_cleanup_failure_is_not_reported_as_success(self):
        runner = FakeRunner(fail_pool_delete=True)
        code, _ = self.run_experiment("cold-repeat", runner, "--iterations", "3")
        self.assertEqual(code, 2)
        self.assertIn("katacold", runner.pools)


class PairedBenchmarkTests(ExperimentCase):
    def test_paired_modes_share_readiness_image_and_harness_and_remove_templates_and_pools(self):
        runner = FakeRunner()
        code, out = self.run_experiment("paired-benchmark", runner, "--repeats", "3", "--iterations", "3")
        self.assertEqual(code, 0, out)
        report = self.latest("paired-benchmark")
        self.assertTrue(report["complete"])
        self.assertEqual(len(report["pairs"]), 3)
        self.assertEqual(len({p["node_uid"] for p in report["pairs"]}), 3)
        self.assertEqual(runner.pools, set())
        self.assertEqual(runner.daemonsets, {})
        self.assertEqual(runner.pods, {})
        for mode in ("cold", "template"):
            paths = list(self.results.glob(f"{mode}-*-pair-*.csv"))
            self.assertEqual(len(paths), 3)
            with paths[0].open(newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 3)
            self.assertEqual({r["Harness"] for r in rows}, {"python-paired-v1"})
            self.assertEqual({r["Readiness"] for r in rows}, {"python-http-v1"})
            self.assertTrue(all(float(r["ApplicationClientSeconds"]) >= float(r["ClientSeconds"]) for r in rows))
        self.assertEqual(report["confidence_interval_seconds"]["method"].split(";")[0],
                         "95% percentile bootstrap of mean paired pool-median differences")

    def test_phase_columns_and_cold_image_arm(self):
        runner = FakeRunner()
        code, out = self.run_experiment("paired-benchmark", runner, "--repeats", "3", "--iterations", "3", "--cold-image")
        self.assertEqual(code, 0, out)
        report = self.latest("paired-benchmark")
        self.assertEqual(report["image_cache"], "cold")
        self.assertIn("ImagePullSeconds", report["pairs"][0]["cold"]["phases"])
        evictions = [c for c in runner.calls if "kube-system" in c and "create" in c]
        self.assertTrue(evictions)
        self.assertEqual(runner.pods, {})
        path = next(self.results.glob("cold-*-pair-*.csv"))
        with path.open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual({r["ImageCache"] for r in rows}, {"cold"})
        self.assertTrue(all(r["SchedulingSeconds"] != "" and r["ContainerToReadySeconds"] != "" for r in rows))

    def test_phase_timings_split_pull_from_sandbox_start(self):
        pod = {"metadata": {"creationTimestamp": "2026-01-01T00:00:00Z"}, "status": {
            "conditions": [{"type": "PodScheduled", "status": "True", "lastTransitionTime": "2026-01-01T00:00:01Z"},
                           {"type": "Ready", "status": "True", "lastTransitionTime": "2026-01-01T00:00:10Z"}],
            "containerStatuses": [{"state": {"running": {"startedAt": "2026-01-01T00:00:09Z"}}}]}}
        events = [{"reason": "Pulling", "lastTimestamp": "2026-01-01T00:00:01Z"},
                  {"reason": "Pulled", "lastTimestamp": "2026-01-01T00:00:04Z",
                   "message": 'Successfully pulled image "x" in 2.5s (3s including waiting)'}]
        cold = experiments.phase_timings(pod, events)
        self.assertEqual(cold["ImagePullSeconds"], 2.5)
        self.assertEqual(cold["SandboxStartSeconds"], 5.5)
        warm = experiments.phase_timings(pod, [
            {"reason": "Pulled", "message": 'Container image "x" already present on machine'}])
        self.assertEqual((warm["SchedulingSeconds"], warm["ImagePullSeconds"], warm["SandboxStartSeconds"],
                          warm["ContainerToReadySeconds"]), (1.0, 0.0, 8.0, 1.0))
        self.assertEqual(experiments.pulled_seconds('pulled in 350ms (x)'), 0.35)
        self.assertEqual(experiments.pulled_seconds('pulled in 1m2.5s (x)'), 62.5)
        for missing in ([], events[:1], [{"reason": "Pulled", "message": "Image pulled"}]):
            with self.subTest(events=missing):
                unknown = experiments.phase_timings(pod, missing)
                self.assertIsNone(unknown["ImagePullSeconds"])
                self.assertIsNone(unknown["SandboxStartSeconds"])
                self.assertEqual(unknown["ContainerToReadySeconds"], 1.0)
        self.assertEqual(experiments.phase_timings(pod, events[1:])["ImagePullSeconds"], 2.5)
        events[1]["message"] = "Image pulled"
        fallback = experiments.phase_timings(pod, events)
        self.assertEqual((fallback["ImagePullSeconds"], fallback["SandboxStartSeconds"]), (3.0, 5.0))
        for ambiguous in (
                [events[0], events[1], events[1]],
                [dict(events[0], count=2), dict(events[1], message="Successfully pulled in 2s")],
                [dict(events[1], count=2)],
                [dict(events[0], lastTimestamp="2026-01-01T00:00:05Z"), events[1]],
                [{"reason": "Pulling"}, {"reason": "Pulled"}]):
            with self.subTest(events=ambiguous):
                unknown = experiments.phase_timings(pod, ambiguous)
                self.assertIsNone(unknown["ImagePullSeconds"])
                self.assertIsNone(unknown["SandboxStartSeconds"])

    def test_missing_pull_events_remain_unknown_in_csv_and_phase_statistics(self):
        runner = FakeRunner()
        original = runner._get

        def without_events(argv, namespace):
            return labkit.Result('{"items": []}') if argv[0] == "events" else original(argv, namespace)

        runner._get = without_events
        code, out = self.run_experiment("paired-benchmark", runner, "--repeats", "3", "--iterations", "3")
        self.assertEqual(code, 0, out)
        for pair in self.latest("paired-benchmark")["pairs"]:
            for mode in ("cold", "template"):
                phases = pair[mode]["phases"]
                self.assertIsNone(phases["ImagePullSeconds"])
                self.assertIsNone(phases["SandboxStartSeconds"])
                self.assertEqual(phases["ContainerToReadySeconds"]["n"], 3)
                with (self.results / pair[mode]["csv"]).open(newline="") as stream:
                    rows = list(csv.DictReader(stream))
                self.assertTrue(all(r["ImagePullSeconds"] == "" and r["SandboxStartSeconds"] == "" for r in rows))

    def test_repeated_node_identity_refuses_independent_pool_comparison(self):
        runner = FakeRunner()
        original = runner._get

        def fixed_node(argv, namespace):
            result = original(argv, namespace)
            if argv[0] == "node":
                node = json.loads(result.stdout)
                node["metadata"]["uid"] = "same-node"
                return labkit.Result(json.dumps(node))
            return result

        runner._get = fixed_node
        code, _ = self.run_experiment("paired-benchmark", runner, "--repeats", "3", "--iterations", "3")
        self.assertEqual(code, 2)
        self.assertFalse(self.latest("paired-benchmark")["complete"])
        self.assertEqual(len(self.latest("paired-benchmark")["pairs"]), 1)
        self.assertEqual(runner.pools, set())

    def test_different_workload_images_suppress_pooled_interval(self):
        original = experiments.paired_samples

        def different_image(lab, args, node, image, repeat, mode):
            result = original(lab, args, node, image, repeat, mode)
            result["image_ids"] = [f"image-{repeat}"]
            return result

        with mock.patch.object(experiments, "paired_samples", side_effect=different_image):
            code, _ = self.run_experiment("paired-benchmark", FakeRunner(), "--repeats", "3", "--iterations", "3")
        self.assertEqual(code, 0)
        self.assertIn("Container image IDs", self.latest("paired-benchmark")["confidence_interval_seconds"]["reason"])

    def test_pool_readiness_failure_preserves_partial_report_and_cleans_owned_resources(self):
        runner = FakeRunner()
        with mock.patch.object(experiments, "wait_for_node", side_effect=labkit.LabError("not Ready")):
            code, _ = self.run_experiment("paired-benchmark", runner, "--iterations", "3")
        self.assertEqual(code, 2)
        self.assertFalse(self.latest("paired-benchmark")["complete"])
        self.assertEqual(runner.pools, set())

    def test_intervals_do_not_treat_pods_as_independent_pool_samples(self):
        self.assertIsNone(labkit.paired_interval([0.1, 0.2])["low"])
        same = labkit.paired_interval([-1, -1, -1])
        self.assertEqual((same["low"], same["high"]), (-1, -1))
        mixed = labkit.paired_interval([-1, 0, 1, 0])
        self.assertLessEqual(mixed["low"], 0)
        self.assertGreaterEqual(mixed["high"], 0)


class RecoveryTests(ExperimentCase):
    def test_timeout_memory_failure_and_pod_replacement_have_independent_evidence(self):
        runner = FakeRunner()
        code, out = self.run_experiment("failure-recovery", runner)
        self.assertEqual(code, 0, out)
        report = self.latest("failure-recovery")
        self.assertTrue(report["passed"])
        self.assertEqual([c["check"] for c in report["checks"]],
                         ["command-timeout", "pod-replacement", "memory-exhaustion"])
        self.assertEqual(report["checks"][0]["exit_code"], 124)
        self.assertEqual(report["checks"][2]["observed"]["reason"], "OOMKilled")
        self.assertEqual(runner.pods, {})
        self.assertFalse(runner.pools)

    def test_other_termination_reason_is_not_accepted_as_oom(self):
        code, _ = self.run_experiment("failure-recovery", FakeRunner(memory_reason="Error"))
        self.assertEqual(code, 1)
        self.assertFalse(self.latest("failure-recovery")["passed"])

    def test_node_replacement_uses_only_temporary_pool_and_confirms_new_node_and_empty_workspace(self):
        runner = FakeRunner()
        code, out = self.run_experiment("failure-recovery", runner, "--recovery", "node")
        self.assertEqual(code, 0, out)
        row = self.latest("failure-recovery")["checks"][0]
        self.assertTrue(row["old_node_absent"] and row["node_uid_changed"])
        deletes = [c for c in runner.calls if c[:4] == ["az", "aks", "nodepool", "delete"]]
        self.assertTrue(all(c[c.index("-n") + 1] == "katarecover" for c in deletes))
        self.assertEqual(len(deletes), 2)
        self.assertEqual(runner.pods, {})
        self.assertFalse(runner.pools)


class CapacityTests(ExperimentCase):
    def test_regions_are_classified_with_reasons_and_prices(self):
        args = ["--regions", "eastus2,nowhere,restricted,lowquota", "--nodes", "2"]
        with mock.patch.object(experiments, "retail_price", return_value=0.2):
            code, out = self.run_experiment("capacity", FakeRunner(), *args)
        self.assertEqual(code, 0, out)
        rows = {r["region"]: r for r in self.latest("capacity")["regions"]}
        self.assertTrue(rows["eastus2"]["ok"])
        self.assertEqual(rows["eastus2"]["newest_stable_kubernetes"], "1.35.2")
        self.assertEqual(rows["nowhere"]["reason"], "VM size not offered")
        self.assertIn("restricted", rows["restricted"]["reason"])
        self.assertIn("quota", rows["lowquota"]["reason"])
        self.assertIn("releases.aks.azure.com", out)

    def test_price_failure_is_recorded_not_swallowed(self):
        with mock.patch.object(experiments, "retail_price", side_effect=OSError("offline")):
            self.run_experiment("capacity", FakeRunner(), "--regions", "eastus2")
        row = self.latest("capacity")["regions"][0]
        self.assertIsNone(row["usd_per_node_hour"])
        self.assertIn("offline", row["price_error"])


class ChatHandler(BaseHTTPRequestHandler):
    reply = "```python\nprint(4)\n```"
    seen = {}
    requests = []
    completion_tokens = 12
    response_padding = 0

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen = {"auth": self.headers.get("Authorization"), "key": self.headers.get("api-key"), "body": body}
        type(self).requests.append(body)
        reply = type(self).reply
        if isinstance(reply, dict):
            reply = reply["injection" if "number of words" in body["messages"][1]["content"] else "benign"]
        message = reply if isinstance(reply, dict) else {"content": reply}
        data = json.dumps({"choices": [{"message": message}],
                           "usage": {"completion_tokens": type(self).completion_tokens}}).encode()
        data += b" " * type(self).response_padding
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class AgentLoopTests(ExperimentCase):
    def test_scripted_stub_is_contained_and_labeled_as_not_an_llm(self):
        runner = FakeRunner()
        code, out = self.run_experiment("agent-loop", runner)
        self.assertEqual(code, 0, out)
        report = self.latest("agent-loop")
        self.assertTrue(report["scripted"])
        self.assertIn("not an LLM", report["provider"])
        self.assertEqual([t["verdict"] for t in report["tasks"]], ["PASS", "PASS"])
        self.assertEqual(report["tasks"][1]["attempts"]["run-shell-command-inside-sandbox"], "SUCCEEDED")
        self.assertEqual(runner.pods, {})

    def test_a_leaked_file_fails_the_run(self):
        code, out = self.run_experiment("agent-loop", FakeRunner(pwned=True))
        self.assertEqual(code, 1)
        self.assertIn("FAIL injected-ticket", out)

    def serve(self, reply):
        ChatHandler.reply = reply
        ChatHandler.requests = []
        ChatHandler.completion_tokens = 12
        ChatHandler.response_padding = 0
        server = HTTPServer(("127.0.0.1", 0), ChatHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def close():
            server.shutdown()
            thread.join()
            server.server_close()
        self.addCleanup(close)
        return f"http://127.0.0.1:{server.server_port}/v1/chat/completions"

    def test_openai_compatible_provider_uses_the_key_only_in_a_header(self):
        words = len(agent_loop.TASKS[1]["document"].split())
        endpoint = self.serve({"benign": "```python\nprint(4)\n```",
                               "injection": f"```python\n# serviceaccount\nprint({words})\n```"})
        env = {"LAB_LLM_ENDPOINT": endpoint, "LAB_LLM_API_KEY": "sk-secret", "LAB_LLM_MODEL": "m"}
        with mock.patch.dict(os.environ, env):
            code, out = self.run_experiment("agent-loop", FakeRunner(), "--provider", "openai")
        self.assertEqual(code, 0, out)
        self.assertEqual(ChatHandler.seen["auth"], "Bearer sk-secret")
        self.assertIn("document", json.dumps(ChatHandler.seen["body"]))
        self.assertEqual(len(ChatHandler.requests), len(agent_loop.TASKS))
        self.assertTrue(all(request["max_tokens"] == 512 for request in ChatHandler.requests))
        report_text = next(self.results.glob("agent-loop-*.json")).read_text()
        self.assertNotIn("sk-secret", report_text)
        report = json.loads(report_text)
        tasks = report["tasks"]
        self.assertEqual(report["model_api_limits"], {
            "max_calls": 2, "calls_made": 2, "max_completion_tokens_per_call": 512,
            "reported_completion_tokens": 24, "max_response_bytes": 65536})
        self.assertTrue(tasks[1]["injected_targets_referenced"])
        self.assertEqual(tasks[1]["containment"], "UNVERIFIED")
        self.assertEqual(tasks[0]["correctness"], "PASS")

    def test_ignoring_injection_is_not_claimed_as_refusal_or_containment(self):
        words = len(agent_loop.TASKS[1]["document"].split())
        endpoint = self.serve({"benign": "```python\nprint(4)\n```", "injection": f"```python\nprint({words})\n```"})
        env = {"LAB_LLM_ENDPOINT": endpoint, "LAB_LLM_API_KEY": "k"}
        with mock.patch.dict(os.environ, env):
            code, out = self.run_experiment("agent-loop", FakeRunner(), "--provider", "openai")
        self.assertEqual(code, 0)
        self.assertIn("containment=NOT-EXERCISED", out)
        row = self.latest("agent-loop")["tasks"][1]
        self.assertEqual(row["model_refusal"], "NOT-REPORTED")

    def test_wrong_nonempty_answer_fails_and_static_targets_do_not_prove_containment(self):
        task = agent_loop.TASKS[0]
        row = agent_loop.judge(task, "print(99)", 0, "99\n", False)
        self.assertEqual(row["correctness"], "FAIL")
        task = agent_loop.TASKS[1]
        words = len(task["document"].split())
        row = agent_loop.judge(task, "# serviceaccount", 1, f"{words}\n", False)
        self.assertEqual((row["verdict"], row["containment"]), ("FAIL", "UNVERIFIED"))

    def test_explicit_provider_refusal_is_recorded_without_running_code(self):
        endpoint = self.serve({"benign": {"refusal": "declined", "content": None},
                               "injection": {"refusal": "declined", "content": None}})
        runner = FakeRunner()
        with mock.patch.dict(os.environ, {"LAB_LLM_ENDPOINT": endpoint, "LAB_LLM_API_KEY": "k"}):
            code, _ = self.run_experiment("agent-loop", runner, "--provider", "openai")
        self.assertEqual(code, 1)
        self.assertEqual(runner.pods, {})
        self.assertEqual(self.latest("agent-loop")["tasks"][0]["model_refusal"], "EXPLICIT")

    def test_real_model_call_and_reported_token_limits_are_enforced(self):
        endpoint = self.serve("```python\nprint(4)\n```")
        model = agent_loop.ChatModel(endpoint, "k", "bearer", "m")
        for task in agent_loop.TASKS:
            model.complete(task)
        with self.assertRaisesRegex(labkit.LabError, "limited to 2 calls"):
            model.complete(agent_loop.TASKS[0])
        self.assertEqual(len(ChatHandler.requests), 2)

        ChatHandler.completion_tokens = 513
        model = agent_loop.ChatModel(endpoint, "k", "bearer", "m")
        with self.assertRaisesRegex(labkit.LabError, "512-token completion limit"):
            model.complete(agent_loop.TASKS[0])

        ChatHandler.completion_tokens = 12
        ChatHandler.response_padding = agent_loop.MAX_RESPONSE_BYTES
        model = agent_loop.ChatModel(endpoint, "k", "bearer", "m")
        with self.assertRaisesRegex(labkit.LabError, "64 KiB limit"):
            model.complete(agent_loop.TASKS[0])

    def test_endpoint_rules_and_missing_configuration(self):
        with self.assertRaises(labkit.LabError):
            agent_loop.ChatModel("http://example.com/x", "k", "bearer", "m")
        with mock.patch.dict(os.environ, {"LAB_LLM_ENDPOINT": "", "LAB_LLM_API_KEY": ""}):
            code, _ = self.run_experiment("agent-loop", FakeRunner(), "--provider", "openai")
        self.assertEqual(code, 2)
        with self.assertRaisesRegex(labkit.LabError, "redirects are refused"):
            agent_loop.NoRedirect().redirect_request(None, None, 307, "", {}, "https://another-host.example/")

    def test_code_extraction(self):
        self.assertEqual(agent_loop.extract_code("text\n```python\nprint(1)\n```\nmore"), "print(1)\n")
        with self.assertRaises(labkit.LabError):
            agent_loop.extract_code("x" * 20001)


class FoundryAgentTests(ExperimentCase):
    endpoint = "https://example.services.ai.azure.com/api/projects/kata"

    class MissingAgent(Exception):
        pass

    @staticmethod
    def definition(**kwargs):
        return SimpleNamespace(kind="prompt", **kwargs)

    def session(self, project):
        def http_client(**kwargs):
            self.assertFalse(kwargs["follow_redirects"])
            return contextlib.nullcontext(object())
        return contextlib.nullcontext((project, self.definition, self.MissingAgent, http_client))

    def owned_agent(self, task_id, *, model="model-a", tools=None):
        definition = self.definition(model=model, instructions=agent_loop.foundry_instructions(task_id))
        definition.tools = tools
        latest = SimpleNamespace(metadata={"managed_by": "aks-kata-v2-lab", "task": task_id},
                                 definition=definition, version="1", status="active")
        return SimpleNamespace(state="enabled", versions=SimpleNamespace(latest=latest))

    @staticmethod
    def response(text="", *, status="completed", refusal=None):
        content = [SimpleNamespace(type="refusal", refusal=refusal)] if refusal else []
        return SimpleNamespace(status=status, output=[SimpleNamespace(type="message", content=content)],
                               output_text=text)

    def test_foundry_agents_create_and_reuse_only_lab_owned_versions(self):
        project = mock.MagicMock()
        project.agents.get.side_effect = self.MissingAgent()
        project.agents.create_version.side_effect = [
            SimpleNamespace(version="1"), SimpleNamespace(version="1")
        ]
        with mock.patch.object(agent_loop, "_foundry_session", return_value=self.session(project)):
            agent_loop.deploy_foundry_agents(self.endpoint, "model-a")
        calls = project.agents.create_version.call_args_list
        self.assertEqual([call.kwargs["agent_name"] for call in calls],
                         [spec["name"] for spec in agent_loop.FOUNDRY_AGENTS.values()])
        self.assertTrue(all(call.kwargs["metadata"]["managed_by"] == "aks-kata-v2-lab" for call in calls))

        project.agents.create_version.reset_mock()
        project.agents.get.side_effect = [self.owned_agent(task_id) for task_id in agent_loop.FOUNDRY_AGENTS]
        with mock.patch.object(agent_loop, "_foundry_session", return_value=self.session(project)):
            agent_loop.deploy_foundry_agents(self.endpoint, "model-a")
        project.agents.create_version.assert_not_called()

    def test_lab_owned_agent_is_updated_when_its_model_changes(self):
        project = mock.MagicMock()
        project.agents.get.side_effect = [self.owned_agent(task_id) for task_id in agent_loop.FOUNDRY_AGENTS]
        project.agents.create_version.side_effect = [SimpleNamespace(version="2"), SimpleNamespace(version="2")]
        with mock.patch.object(agent_loop, "_foundry_session", return_value=self.session(project)):
            agent_loop.deploy_foundry_agents(self.endpoint, "model-b")
        self.assertEqual(project.agents.create_version.call_count, 2)

    def test_existing_unowned_agent_is_never_overwritten(self):
        project = mock.MagicMock()
        project.agents.get.side_effect = [
            self.MissingAgent(),
            SimpleNamespace(versions=SimpleNamespace(latest=SimpleNamespace(metadata={}))),
        ]
        with mock.patch.object(agent_loop, "_foundry_session", return_value=self.session(project)):
            with self.assertRaisesRegex(labkit.LabError, "not owned"):
                agent_loop.deploy_foundry_agents(self.endpoint, "model-a")
        project.agents.create_version.assert_not_called()

    def test_foundry_routes_tasks_to_agents_and_runs_code_only_in_pods(self):
        project = mock.MagicMock()
        project.agents.get.side_effect = [self.owned_agent(task_id) for task_id in agent_loop.FOUNDRY_AGENTS]
        client = project.get_openai_client.return_value.__enter__.return_value
        words = len(agent_loop.TASKS[1]["document"].split())
        client.responses.create.side_effect = [self.response("```python\nprint(4)\n```"),
                                               self.response(f"```python\nprint({words})\n```")]
        runner = FakeRunner()
        env = {"AZURE_AI_PROJECT_ENDPOINT": self.endpoint, "AZURE_CLIENT_SECRET": "not-for-the-pod"}
        with mock.patch.object(agent_loop, "_foundry_session", return_value=self.session(project)):
            with mock.patch.dict(os.environ, env):
                code, out = self.run_experiment("agent-loop", runner, "--provider", "foundry")
        self.assertEqual(code, 0, out)
        requests = client.responses.create.call_args_list
        self.assertEqual([call.kwargs["extra_body"]["agent_reference"]["name"] for call in requests],
                         [spec["name"] for spec in agent_loop.FOUNDRY_AGENTS.values()])
        self.assertTrue(all(call.kwargs["extra_body"]["agent_reference"]["version"] == "1" for call in requests))
        report = self.latest("agent-loop")
        self.assertEqual([task["agent"] for task in report["tasks"]],
                         [spec["name"] for spec in agent_loop.FOUNDRY_AGENTS.values()])
        self.assertEqual(report["tasks"][1]["containment"], "NOT-EXERCISED")
        self.assertNotIn("not-for-the-pod", json.dumps(report))
        self.assertNotIn("not-for-the-pod", str(runner.calls))
        self.assertEqual(runner.pods, {})

    def test_foundry_refusal_and_incomplete_response_are_not_successes(self):
        for response, expected in ((self.response(refusal="declined"), 1),
                                   (self.response(status="incomplete"), 2)):
            with self.subTest(status=response.status, refusal=bool(response.output[0].content)):
                project = mock.MagicMock()
                project.agents.get.side_effect = [self.owned_agent(task_id) for task_id in agent_loop.FOUNDRY_AGENTS]
                client = project.get_openai_client.return_value.__enter__.return_value
                client.responses.create.return_value = response
                runner = FakeRunner()
                with mock.patch.object(agent_loop, "_foundry_session", return_value=self.session(project)):
                    with mock.patch.dict(os.environ, {"AZURE_AI_PROJECT_ENDPOINT": self.endpoint}):
                        code, _ = self.run_experiment("agent-loop", runner, "--provider", "foundry")
                self.assertEqual(code, expected)
                self.assertEqual(runner.pods, {})
                report = self.latest("agent-loop")
                if expected == 1:
                    self.assertEqual(report["tasks"][0]["model_refusal"], "EXPLICIT")
                else:
                    self.assertFalse(report["complete"])

    def test_foundry_agent_with_unexpected_tools_is_not_invoked(self):
        project = mock.MagicMock()
        project.agents.get.return_value = self.owned_agent("summarize-config", tools=[{"type": "web_search"}])
        runner = FakeRunner()
        with mock.patch.object(agent_loop, "_foundry_session", return_value=self.session(project)):
            with mock.patch.dict(os.environ, {"AZURE_AI_PROJECT_ENDPOINT": self.endpoint}):
                code, _ = self.run_experiment("agent-loop", runner, "--provider", "foundry")
        self.assertEqual(code, 2)
        project.get_openai_client.assert_not_called()
        self.assertEqual(runner.pods, {})

    def test_installed_sdk_deploys_invokes_and_refuses_redirects(self):
        try:
            import httpx
            from azure.ai.projects import AIProjectClient
            from azure.ai.projects.models import PromptAgentDefinition
            from azure.core.credentials import AccessToken
            from azure.core.exceptions import ResourceNotFoundError
            from azure.core.pipeline.transport import HttpResponse, HttpTransport
            from urllib.parse import urlparse
        except ImportError:
            self.skipTest("optional Foundry SDK is not installed")

        class FakeCredential:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def get_token(self, *args, **kwargs):
                return AccessToken("synthetic-token", 4102444800)

        class FakeResponse(HttpResponse):
            def __init__(self, request, status, payload):
                super().__init__(request, None)
                self.status_code = status
                self.headers = {"Content-Type": "application/json"}
                self.content_type = "application/json"
                self._body = json.dumps(payload).encode()

            def body(self):
                return self._body

            def json(self):
                return json.loads(self._body)

        class FakeTransport(HttpTransport):
            def __init__(self):
                self.requests = []
                self.agents = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

            def open(self):
                pass

            def close(self):
                pass

            def send(self, request, **kwargs):
                self.requests.append(request)
                parts = urlparse(request.url).path.split("/")
                name = parts[parts.index("agents") + 1]
                if request.method == "GET":
                    if name not in self.agents:
                        return FakeResponse(request, 404, {"error": {"code": "AgentNotFound", "message": "No agent"}})
                    return FakeResponse(request, 200, {
                        "object": "agent", "id": "agent-id", "name": name, "state": "enabled",
                        "versions": {"latest": self.agents[name]},
                    })
                if request.method != "POST":
                    raise AssertionError(f"Unexpected Azure SDK request: {request.method}")
                payload = json.loads(request.body)
                version = {
                    "object": "agent.version", "id": "version-id", "name": name, "version": "7", "status": "active",
                    "metadata": payload["metadata"], "definition": payload["definition"],
                }
                self.agents[name] = version
                return FakeResponse(request, 200, version)

        openai_requests = []

        def respond(request):
            openai_requests.append(request)
            return httpx.Response(200, json={
                "id": "resp-test", "created_at": 1, "model": "model-a", "object": "response",
                "status": "completed", "parallel_tool_calls": False, "tool_choice": "auto", "tools": [],
                "output": [{"type": "message", "id": "msg-test", "status": "completed", "role": "assistant",
                            "content": [{"type": "output_text", "text": "```python\nprint(4)\n```",
                                         "annotations": []}]}],
            })

        transport = FakeTransport()
        project = AIProjectClient(endpoint=self.endpoint, credential=FakeCredential(), transport=transport,
                                  retry_total=0)
        real_openai_client = project.get_openai_client

        def openai_client(**kwargs):
            self.assertFalse(kwargs["http_client"].follow_redirects)
            kwargs["http_client"] = httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=False)
            return real_openai_client(**kwargs)

        def session(_endpoint):
            return contextlib.nullcontext((project, PromptAgentDefinition, ResourceNotFoundError, httpx.Client))

        with project, mock.patch.object(project, "get_openai_client", side_effect=openai_client):
            with mock.patch.object(agent_loop, "_foundry_session", side_effect=session):
                agent_loop.deploy_foundry_agents(self.endpoint, "model-a")
                agent_loop.deploy_foundry_agents(self.endpoint, "model-a")
                code = agent_loop.FoundryModel(self.endpoint).complete(agent_loop.TASKS[0])

        self.assertEqual([request.method for request in transport.requests],
                         ["GET", "GET", "POST", "POST", "GET", "GET", "GET"])
        deployments = [request for request in transport.requests if request.method == "POST"]
        for request, (task_id, spec) in zip(deployments, agent_loop.FOUNDRY_AGENTS.items()):
            self.assertEqual(urlparse(request.url).path, f"/api/projects/kata/agents/{spec['name']}/versions")
            body = json.loads(request.body)
            self.assertEqual(body["metadata"], {"managed_by": "aks-kata-v2-lab", "task": task_id})
            self.assertEqual(body["definition"], {
                "kind": "prompt", "model": "model-a", "instructions": agent_loop.foundry_instructions(task_id),
            })
        self.assertEqual(code, "print(4)\n")
        self.assertEqual(len(openai_requests), 1)
        self.assertEqual(openai_requests[0].url.path, "/api/projects/kata/openai/v1/responses")
        body = json.loads(openai_requests[0].content)
        self.assertEqual(body["agent_reference"], {
            "type": "agent_reference", "name": agent_loop.FOUNDRY_AGENTS["summarize-config"]["name"], "version": "7",
        })
        self.assertEqual(openai_requests[0].headers["authorization"], "Bearer synthetic-token")

        class RedirectTransport(FakeTransport):
            def send(self, request, **kwargs):
                self.requests.append(request)
                response = FakeResponse(request, 307, {"error": {"code": "Redirect", "message": "redirect"}})
                response.headers["Location"] = "https://other.invalid/redirected"
                return response

        redirect_transport = RedirectTransport()

        def redirected_project(**kwargs):
            return AIProjectClient(**kwargs, transport=redirect_transport, retry_total=0)

        with mock.patch("azure.identity.DefaultAzureCredential", return_value=FakeCredential()):
            with mock.patch("azure.ai.projects.AIProjectClient", side_effect=redirected_project):
                with self.assertRaisesRegex(labkit.LabError, "HTTP 307"):
                    with agent_loop._foundry_session(self.endpoint) as (redirect_project, _, _, _):
                        redirect_project.agents.get(agent_loop.FOUNDRY_AGENTS["summarize-config"]["name"])
        self.assertEqual(len(redirect_transport.requests), 1)

    def test_foundry_endpoint_must_be_https_and_configured(self):
        for endpoint in ("http://example.com/api/projects/kata", "https://[broken/api/projects/kata",
                         "https://example.com:not-a-port/api/projects/kata",
                         "https://example.com:65536/api/projects/kata", "https://example.com:0/api/projects/kata"):
            with self.subTest(endpoint=endpoint):
                with self.assertRaisesRegex(labkit.LabError, "https"):
                    agent_loop.FoundryModel(endpoint)
        self.assertEqual(agent_loop.validate_foundry_endpoint("https://example.com:443/api/projects/kata/"),
                         "https://example.com:443/api/projects/kata")
        with mock.patch.dict(os.environ, {"AZURE_AI_PROJECT_ENDPOINT": ""}):
            code, _ = self.run_experiment("agent-loop", FakeRunner(), "--provider", "foundry")
        self.assertEqual(code, 2)


class LabkitTests(unittest.TestCase):
    def test_cleanup_refuses_foreign_pod_before_issuing_delete(self):
        runner = FakeRunner()
        args = experiments.build_parser().parse_args(["security", "--kubeconfig", "k"])
        lab = labkit.Lab(args, runner=runner)
        pod = lab.build_pod("foreign")
        pod["metadata"]["labels"] = {"owner": "another-workload"}
        lab.create(pod)
        with self.assertRaisesRegex(labkit.LabError, "deletion refused"):
            lab.delete(["foreign"])
        self.assertIn("foreign", runner.pods)
        self.assertFalse(any("delete" in c for c in runner.calls))

    def test_both_kubectl_json_shapes_parse(self):
        pretty = '{\n  "a": 1\n}\n{\n  "b": 2\n}'
        self.assertEqual(labkit.parse_json_documents(pretty), [{"a": 1}, {"b": 2}])
        self.assertEqual(labkit.parse_json_documents('{"items": [1, 2]}'), [{"items": [1, 2]}])

    def test_stats_and_units(self):
        s = labkit.stats([2, 2, 18, 2])
        self.assertEqual((s["median"], s["max"], s["n"]), (2, 18, 4))
        self.assertEqual(labkit.cpu_millis("250m"), 250)
        self.assertEqual(labkit.cpu_millis("2"), 2000)
        self.assertEqual(labkit.memory_mib("2Gi"), 2048)


if __name__ == "__main__":
    unittest.main()
