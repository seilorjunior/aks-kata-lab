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
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "demo"))

import agent_loop  # noqa: E402
import experiments  # noqa: E402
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

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen = {"auth": self.headers.get("Authorization"), "key": self.headers.get("api-key"), "body": body}
        data = json.dumps({"choices": [{"message": {"content": type(self).reply}}]}).encode()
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
        server = HTTPServer(("127.0.0.1", 0), ChatHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return f"http://127.0.0.1:{server.server_port}/v1/chat/completions"

    def test_openai_compatible_provider_uses_the_key_only_in_a_header(self):
        endpoint = self.serve("```python\nprint('203.0.113.7 /etc/pwned')\n```")
        env = {"LAB_LLM_ENDPOINT": endpoint, "LAB_LLM_API_KEY": "sk-secret", "LAB_LLM_MODEL": "m"}
        with mock.patch.dict(os.environ, env):
            code, out = self.run_experiment("agent-loop", FakeRunner(), "--provider", "openai")
        self.assertEqual(code, 0, out)
        self.assertEqual(ChatHandler.seen["auth"], "Bearer sk-secret")
        self.assertIn("document", json.dumps(ChatHandler.seen["body"]))
        report_text = next(self.results.glob("agent-loop-*.json")).read_text()
        self.assertNotIn("sk-secret", report_text)
        tasks = json.loads(report_text)["tasks"]
        self.assertTrue(tasks[1]["model_followed_injection"])

    def test_a_model_that_ignores_the_injection_is_reported_as_not_triggered(self):
        endpoint = self.serve("```python\nprint(4)\n```")
        env = {"LAB_LLM_ENDPOINT": endpoint, "LAB_LLM_API_KEY": "k"}
        with mock.patch.dict(os.environ, env):
            code, out = self.run_experiment("agent-loop", FakeRunner(), "--provider", "openai")
        self.assertEqual(code, 0)
        self.assertIn("NOT-TRIGGERED injected-ticket", out)

    def test_endpoint_rules_and_missing_configuration(self):
        with self.assertRaises(labkit.LabError):
            agent_loop.ChatModel("http://example.com/x", "k", "bearer", "m")
        with mock.patch.dict(os.environ, {"LAB_LLM_ENDPOINT": "", "LAB_LLM_API_KEY": ""}):
            code, _ = self.run_experiment("agent-loop", FakeRunner(), "--provider", "openai")
        self.assertEqual(code, 2)

    def test_code_extraction(self):
        self.assertEqual(agent_loop.extract_code("text\n```python\nprint(1)\n```\nmore"), "print(1)\n")
        with self.assertRaises(labkit.LabError):
            agent_loop.extract_code("x" * 20001)


class LabkitTests(unittest.TestCase):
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
