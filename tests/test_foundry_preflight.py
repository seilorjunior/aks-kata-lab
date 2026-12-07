import contextlib
import io
import json
from pathlib import Path
import sys
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "demo"))

import foundry_preflight  # noqa: E402
from labkit import LabError, Result  # noqa: E402


class FakeRunner:
    def __init__(self, available_capacity=3, response=None):
        self.available_capacity = available_capacity
        self.response = response
        self.commands = []

    def run(self, command, timeout=None):
        self.commands.append((command, timeout))
        response = self.response if self.response is not None else {"value": [{
            "properties": {
                "model": {"format": "OpenAI", "name": "gpt-4o-mini", "version": "2024-07-18"},
                "skuName": "GlobalStandard",
                "availableCapacity": self.available_capacity,
            },
        }]}
        return Result(stdout=json.dumps(response))


class FoundryPreflightTests(unittest.TestCase):
    def test_disabled_foundry_skips_azure_calls(self):
        runner = FakeRunner()
        with contextlib.redirect_stdout(io.StringIO()):
            result = foundry_preflight.check_model_capacity(runner, "", "", env={})
        self.assertIsNone(result)
        self.assertEqual(runner.commands, [])

    def test_enabled_foundry_checks_model_sku_and_requested_capacity(self):
        runner = FakeRunner(available_capacity=2)
        env = {
            "KATA_ENABLE_FOUNDRY": "true",
            "KATA_FOUNDRY_MODEL": "gpt-4o-mini",
            "KATA_FOUNDRY_MODEL_VERSION": "2024-07-18",
            "KATA_FOUNDRY_CAPACITY": "1",
        }
        with contextlib.redirect_stdout(io.StringIO()):
            available = foundry_preflight.check_model_capacity(runner, "sub-id", "eastus2", env=env)
        self.assertEqual(available, 2)
        command, timeout = runner.commands[0]
        self.assertEqual(timeout, 60)
        self.assertEqual(command[0:3], ["az", "rest", "--method"])
        query = urllib.parse.urlparse(command[command.index("--url") + 1])
        self.assertEqual(query.path, "/subscriptions/sub-id/providers/Microsoft.CognitiveServices/locations/eastus2/modelCapacities")
        self.assertEqual(urllib.parse.parse_qs(query.query)["skuName"], ["GlobalStandard"])
        self.assertIn("--subscription", command)

    def test_insufficient_model_quota_fails_before_deployment(self):
        runner = FakeRunner(available_capacity=0)
        with self.assertRaisesRegex(LabError, "insufficient"):
            foundry_preflight.check_model_capacity(
                runner, "sub-id", "eastus2", env={"KATA_ENABLE_FOUNDRY": "true"})

    def test_api_response_with_direct_capacity_records_is_accepted(self):
        runner = FakeRunner(response={"value": [{
            "model": {"format": "OpenAI", "name": "gpt-4o-mini", "version": "2024-07-18"},
            "skuName": "GlobalStandard",
            "availableCapacity": 2,
        }]})
        result = foundry_preflight.check_model_capacity(
            runner, "sub-id", "eastus2", env={"KATA_ENABLE_FOUNDRY": "true"})
        self.assertEqual(result, 2)

    def test_unsupported_sku_fails_without_azure_call(self):
        runner = FakeRunner()
        with self.assertRaisesRegex(LabError, "supports GlobalStandard only"):
            foundry_preflight.check_model_capacity(
                runner, "sub-id", "eastus2",
                env={"KATA_ENABLE_FOUNDRY": "true", "KATA_FOUNDRY_SKU": "Standard"})
        self.assertEqual(runner.commands, [])

    def test_malformed_api_response_fails_explicitly(self):
        runner = FakeRunner(response={"value": {}})
        with self.assertRaisesRegex(LabError, "invalid response"):
            foundry_preflight.check_model_capacity(
                runner, "sub-id", "eastus2", env={"KATA_ENABLE_FOUNDRY": "true"})

    def test_preflight_rejects_capacity_outside_bicep_guardrail_without_azure_call(self):
        runner = FakeRunner()
        with self.assertRaisesRegex(LabError, "from 1 to 10"):
            foundry_preflight.check_model_capacity(
                runner, "sub-id", "eastus2",
                env={"KATA_ENABLE_FOUNDRY": "true", "KATA_FOUNDRY_CAPACITY": "11"})
        self.assertEqual(runner.commands, [])


if __name__ == "__main__":
    unittest.main()
