import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("scenarios", ROOT / "demo" / "scenarios.py")
scenarios = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scenarios)
FIXTURES = json.loads((ROOT / "demo" / "fixtures.json").read_text(encoding="utf-8"))


class ScenarioTests(unittest.TestCase):
    def test_partial_payments_currency_mismatch_and_overpayment(self):
        report = scenarios.reconcile(FIXTURES["invoice-reconciliation"])
        self.assertEqual(report["status_counts"], {"settled": 1, "underpaid": 2, "overpaid": 1})
        self.assertEqual([row["balance"] for row in report["invoices"]], ["0.00", "20.00", "75.00", "-10.00"])
        self.assertEqual(report["payment_exceptions"], [
            {"payment_id": "PAY-004", "reason": "currency_mismatch"},
            {"payment_id": "PAY-006", "reason": "unknown_invoice"},
        ])
        duplicate = copy.deepcopy(FIXTURES["invoice-reconciliation"])
        duplicate["payments"].append(duplicate["payments"][0])
        with self.assertRaisesRegex(ValueError, "Duplicate payment_id"):
            scenarios.reconcile(duplicate)

    def test_incident_evidence_and_no_false_server_error_from_404(self):
        report = scenarios.triage(FIXTURES["incident-triage"])
        catalog, checkout = report["services"]
        self.assertFalse(catalog["needs_review"])
        self.assertEqual(catalog["server_errors"], 0)
        self.assertEqual(checkout["error_rate_percent"], 50)
        self.assertEqual(checkout["p95_latency_ms"], 2400)
        self.assertEqual(checkout["evidence_request_ids"], ["REQ-002", "REQ-003"])
        invalid = copy.deepcopy(FIXTURES["incident-triage"])
        invalid["requests"][0]["latency_ms"] = -1
        with self.assertRaisesRegex(ValueError, "nonnegative"):
            scenarios.triage(invalid)
        self.assertEqual(scenarios.triage({"requests": []})["services"], [])

    def test_sales_cancellations_decline_and_new_region(self):
        report = scenarios.analyze_sales(FIXTURES["sales-analysis"])
        by_region = {row["region"]: row for row in report["regions"]}
        self.assertEqual(report["excluded_order_ids"], ["ORD-003"])
        self.assertEqual(by_region["west"]["growth_percent"], 25)
        self.assertEqual(by_region["east"]["growth_percent"], -25)
        self.assertIsNone(by_region["central"]["growth_percent"])
        data = copy.deepcopy(FIXTURES["sales-analysis"])
        data["orders"].append({
            "order_id": "ORD-007", "region": "west", "currency": "EUR",
            "period": "current", "status": "completed", "amount": "10.00",
        })
        self.assertEqual(len(scenarios.analyze_sales(data)["regions"]), 4)

    def test_ticket_rules_fallback_and_instruction_as_data(self):
        routes = scenarios.route_tickets(FIXTURES["ticket-routing"])["routes"]
        self.assertEqual([row["queue"] for row in routes], [
            "incident-response", "billing", "identity-support", "human-triage", "billing",
        ])
        self.assertTrue(all(row["human_review_required"] for row in routes))
        priority = scenarios.route_tickets({"tickets": [
            {"ticket_id": "mixed", "description": "Refund requested during an OUTAGE"},
        ]})["routes"][0]
        self.assertEqual(priority["priority"], "high")

    def test_config_blocks_unsafe_change_and_never_auto_applies(self):
        data = copy.deepcopy(FIXTURES["change-validation"])
        blocked = scenarios.validate_change(data)
        self.assertEqual(blocked["decision"], "blocked")
        self.assertEqual(len(blocked["violations"]), 5)
        self.assertEqual(len(blocked["changes"]), 5)
        self.assertFalse(blocked["applied"])
        data["proposed"] = copy.deepcopy(data["before"])
        approved = scenarios.validate_change(data)
        self.assertEqual(approved["decision"], "ready_for_human_review")
        self.assertEqual(approved["changes"], [])
        self.assertFalse(approved["applied"])

    def test_invalid_money_is_not_silently_rounded(self):
        for amount in ("NaN", "Infinity", "-1", "1.001"):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                scenarios.money(amount)

    def test_all_cli_reports_and_stdin_transport(self):
        with tempfile.TemporaryDirectory(prefix="kata-scenarios-") as directory:
            for name, data in FIXTURES.items():
                with self.subTest(scenario=name):
                    workspace = Path(directory) / name
                    run = subprocess.run([
                        sys.executable, "-B", str(ROOT / "demo" / "scenarios.py"),
                        "--scenario", name, "--input", "-", "--workspace", str(workspace),
                    ], input=json.dumps(data), capture_output=True, text=True, timeout=30)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    report = json.loads((workspace / "report.json").read_text())
                    self.assertEqual(report["scenario"], name)
                    self.assertEqual(report["execution"], "deterministic-tool")
                    self.assertEqual(json.loads(run.stdout), report)
                    self.assertEqual(json.loads((workspace / "input.json").read_text()), data)

    def test_golden_results_match_the_real_reports(self):
        expected = json.loads((ROOT / "demo" / "expected.json").read_text(encoding="utf-8"))
        checker = ROOT / "demo" / "check_expected.py"
        with tempfile.TemporaryDirectory(prefix="kata-golden-") as directory:
            for name, data in FIXTURES.items():
                with self.subTest(scenario=name):
                    workspace = Path(directory) / name
                    subprocess.run([
                        sys.executable, "-B", str(ROOT / "demo" / "scenarios.py"),
                        "--scenario", name, "--input", "-", "--workspace", str(workspace),
                    ], input=json.dumps(data), check=True, capture_output=True, text=True, timeout=30)
                    run = subprocess.run([
                        sys.executable, "-B", str(checker), str(ROOT / "demo" / "expected.json"),
                        name, str(workspace / "report.json"),
                    ], capture_output=True, text=True, timeout=30)
                    self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                    self.assertIn(f"PASS {name}", run.stdout)
            self.assertEqual(set(expected) - set(FIXTURES), {"coding-task"})

    def test_golden_check_reports_each_difference(self):
        spec = importlib.util.spec_from_file_location("check_expected", ROOT / "demo" / "check_expected.py")
        checker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(checker)
        expected = {"a": [{"n": 1, "ok": True}], "b": None}
        self.assertEqual(checker.mismatches(expected, {"a": [{"n": 1.0, "ok": True, "x": 9}], "b": None}), [])
        found = checker.mismatches(expected, {"a": [{"n": 2, "ok": 1}], "b": 0})
        self.assertEqual(len(found), 3, found)
        self.assertEqual(len(checker.mismatches(expected, {"a": [], "b": None})), 1)
        self.assertEqual(len(checker.mismatches(expected, {"b": None})), 1)


if __name__ == "__main__":
    unittest.main()
