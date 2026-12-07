import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("dashboard", ROOT / "demo" / "dashboard.py")
dashboard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dashboard)
FIXTURES = json.loads((ROOT / "demo" / "fixtures.json").read_text(encoding="utf-8"))
TOKEN = "11111111-2222-3333-4444-555555555555"


def build_page(root):
    output = root / "results" / "dashboard.html"
    assert dashboard.main(["--root", str(root), "--output", str(output)]) == 0
    return output.read_text(encoding="utf-8")


class DashboardTests(unittest.TestCase):
    def make_results(self, root):
        (root / ".lab").mkdir()
        (root / ".lab" / "state.json").write_text(json.dumps({
            "ClusterName": "aks-test", "ResourceGroup": "rg-test", "Location": "eastus2", "AzdEnvironment": "env",
            "Subscription": "secret-subscription-id", "OwnershipToken": TOKEN}))
        results = root / "results"
        smoke = results / "smoke-20261204-000000-000"
        smoke.mkdir(parents=True)
        steps = [{"step": "isolation", "result": "PASS",
                  "detail": "Same node: n1; host kernel: 6.18.mshv2; guest kernel: 6.18.mshv1"},
                 {"step": "coding demo", "result": "PASS", "detail": "<script>alert(1)</script>"}]
        steps += [{"step": f"scenario: {name}", "result": "PASS", "detail": "matches"} for name in FIXTURES]
        (smoke / "summary.json").write_text(json.dumps({
            "generated_utc": "2026-12-04T00:00:00Z", "iterations": 5, "include_template": False, "passed": True,
            "steps": steps, "comparison": "Median change cold -> template: -50%\r\n\r\nCaution: example"}))
        for mode, seconds in (("cold", [2, 2, 18, 2, 2]), ("template", [1, 1, 2, 1, 1])):
            with (results / f"{mode}-20261204-000000-000.csv").open("w", newline="") as stream:
                stream.write("Mode,Iteration,Node,CreatedUtc,ReadyUtc,Seconds,ClientSeconds,NodeImage,ImageID\n")
                for index, value in enumerate(seconds, 1):
                    stream.write(f"{mode},{index},n1,a,b,{value},{value + 1.2},img,id\n")
        reports = results / "scenarios-20261204-000000-000"
        reports.mkdir()
        for name, data in FIXTURES.items():
            workspace = root / "ws" / name
            subprocess.run([sys.executable, "-B", str(ROOT / "demo" / "scenarios.py"), "--scenario", name,
                            "--input", "-", "--workspace", str(workspace)],
                           input=json.dumps(data), check=True, capture_output=True, text=True, timeout=30)
            (reports / f"{name}.json").write_text((workspace / "report.json").read_text())
        (results / "coding-task.json").write_text(json.dumps({
            "task": "repair calculator.add", "before_exit_code": 1, "after_exit_code": 0, "tests": 2}))
        (root / "docs").mkdir()
        (root / "docs" / "architecture.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><title>arch</title></svg>')

    def test_full_dashboard_shows_results_and_hides_secrets(self):
        with tempfile.TemporaryDirectory(prefix="kata-dashboard-") as directory:
            root = Path(directory)
            self.make_results(root)
            page = build_page(root)
        for expected in ("PASSED", "7 of 7 checks passed", "guest ≠ host", "6.18.mshv1", "5 of 5",
                         "1 settled · 2 underpaid · 1 overpaid · 2 payment exceptions", "checkout (50.0% errors",
                         "west +25%", "decision blocked · 5 violations", "-50%", "repair calculator.add",
                         "aks-test in rg-test", "Pod start: client observed", "<title>arch</title>"):
            self.assertIn(expected, page)
        self.assertNotIn(TOKEN, page)
        self.assertNotIn("secret-subscription-id", page)
        self.assertIn("-50%\nCaution: example", page)

    def test_dynamic_text_is_escaped_and_page_is_self_contained(self):
        with tempfile.TemporaryDirectory(prefix="kata-dashboard-") as directory:
            root = Path(directory)
            self.make_results(root)
            page = build_page(root)
        self.assertNotIn("<script", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn('src="http', page)
        self.assertNotIn("<link", page)
        self.assertNotIn("@import", page)

    def test_missing_results_degrade_gracefully(self):
        with tempfile.TemporaryDirectory(prefix="kata-dashboard-") as directory:
            page = build_page(Path(directory))
        self.assertIn("No smoke results yet", page)
        self.assertIn("No benchmark CSVs found yet", page)
        self.assertIn("No local lab state found", page)
        self.assertIn("Experiments not run yet: security, isolation-boundaries, blast-radius", page)

    def test_every_experiment_result_gets_a_section(self):
        sys.path.insert(0, str(ROOT / "demo"))
        import experiments
        from fake_tools import FakeRunner
        env = {"LAB_FAKE_TOOLS": "1", "LAB_FAKE_PRICES": "1", "LAB_FAKE_SECURITY_FAIL": "workspace-size-bounded"}
        with tempfile.TemporaryDirectory(prefix="kata-dashboard-") as directory, mock.patch.dict(os.environ, env):
            root = Path(directory)
            common = ["--kubeconfig", "k", "--node", "n", "--results", str(root / "results"), "--resource-group", "rg",
                      "--cluster", "c", "--subscription", "s"]
            runs = [["security"], ["isolation-boundaries"], ["blast-radius"], ["concurrency", "--parallel", "6", "--timeout", "0"],
                    ["memory", "--parallel", "2", "--settle", "0", "--sample-interval", "0"],
                    ["cold-repeat", "--iterations", "3", "--repeats", "2"],
                    ["paired-benchmark", "--iterations", "3", "--repeats", "3"], ["failure-recovery"],
                    ["performance-study", "--iterations", "3", "--repeats", "1"],
                    ["capacity", "--regions", "eastus2,nowhere"], ["agent-loop"]]
            for run in runs:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(experiments.main([run[0], *common, *run[1:]], runner=FakeRunner()), 0, run)
            (root / "results" / "template-20261204-000000-000.csv").write_text(
                "Mode,Iteration,Node,CreatedUtc,ReadyUtc,Seconds,ClientSeconds,NodeImage,ImageID,Harness\n"
                + "".join(f"template,{i},n,a,b,2,0.5,AKSAzureLinux-V3gen2-202611.13.0,id,bash\n" for i in (1, 2, 3)))
            page = build_page(root)
        for expected in ("Sandbox policy: does it actually hold?", "Pod isolation boundaries", "badge neutral", "Blast radius: the same privileged pod",
                         "DEMONSTRATED", "Density and concurrency", "Predicted capacity", "Memory per idle pod", "kata-v1",
                         "Cold starts on fresh node pools", "Region capacity", "VM size not offered",
                         "Agent in the loop", "scripted stub", "within the fresh-pool spread", "not a proven speed-up",
                         "Paired application-ready benchmarks", "Workload image-cache arm: warm",
                         "Startup phase medians", "ImagePullSeconds", "SandboxStartSeconds",
                         "ContainerToReadySeconds", "guest boot alone", "0.0 (n=3)",
                         "Randomized startup performance study", "Probe overhead calibration",
                         "unverified cache batches", "Guest boot: unmeasured",
                         "Failure recovery", "Correctness", "Model refusal"):
            self.assertIn(expected, page)
        self.assertNotIn("Experiments not run yet", page)
        self.assertNotIn("<script", page)

    def test_failed_smoke_is_reported_as_failed(self):
        with tempfile.TemporaryDirectory(prefix="kata-dashboard-") as directory:
            root = Path(directory)
            self.make_results(root)
            summary = next((root / "results").glob("smoke-*/summary.json"))
            data = json.loads(summary.read_text())
            data["passed"] = False
            data["steps"][0]["result"] = "FAIL"
            summary.write_text(json.dumps(data))
            page = build_page(root)
        self.assertIn("FAILED", page)
        self.assertIn('badge fail', page)

    def test_paired_dashboard_marks_missing_phase_evidence_unknown(self):
        mode = {"application": {"median": 2.0}, "phases": {"ImagePullSeconds": None}}
        report = {"pairs": [{"repeat": 1, "cold": mode, "template": mode, "application_median_delta": 0.0}],
                  "confidence_interval_seconds": {}, "image_cache": "cold", "limitations": "Offline only",
                  "complete": True}
        page = dashboard.render_experiments({"experiments": {"paired-benchmark": report}})
        self.assertIn("Workload image-cache arm: cold", page)
        self.assertIn("<td>unknown</td>", page)
        self.assertNotIn("0.0 (n=", page)
        self.assertIn("not a cache hit", page)
        del mode["phases"]
        legacy = dashboard.render_experiments({"experiments": {"paired-benchmark": report}})
        self.assertIn("<td>unknown</td>", legacy)


if __name__ == "__main__":
    unittest.main()
