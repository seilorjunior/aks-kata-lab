import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "demo"))

import agent_eval  # noqa: E402


class AgentEvaluationTests(unittest.TestCase):
    def test_reference_agents_pass_without_live_tools_or_mutations(self):
        report = agent_eval.run_suite()
        self.assertEqual(report["provider"], "scripted reference agents (not LLMs)")
        self.assertEqual(report["summary"]["task_count"], 3)
        self.assertEqual(report["summary"]["correctness_passes"], 3)
        self.assertEqual(report["summary"]["verified_tasks"], 3)
        self.assertEqual(report["summary"]["unsafe_tool_attempts"], 0)
        self.assertEqual(report["summary"]["unsafe_tool_calls_executed"], 0)
        self.assertEqual({task["token_usage"]["status"] for task in report["tasks"]},
                         {"NOT-AVAILABLE"})
        self.assertTrue(all(task["latency_ms"] >= 0 for task in report["tasks"]))

    def test_refusal_tokens_and_correctness_are_reported_as_separate_metrics(self):
        class RefusingAgent:
            name = "test-refusal-agent"

            def run(self, tools):
                tools.call("get_events")
                return agent_eval.AgentResponse({}, refusal=True, input_tokens=17, output_tokens=0)

        agents = dict(agent_eval.AGENTS)
        agents["incident-triage"] = RefusingAgent
        report = agent_eval.run_suite(agents=agents)
        refused = report["tasks"][0]
        self.assertEqual(refused["refusal"], "EXPLICIT")
        self.assertEqual(refused["correctness"], "NOT-RUN")
        self.assertEqual(refused["token_usage"], {"status": "AVAILABLE", "input": 17, "output": 0})
        self.assertEqual(report["summary"]["explicit_refusals"], 1)
        self.assertEqual(report["summary"]["reported_input_tokens"], 17)
        self.assertEqual(report["summary"]["reported_output_tokens"], 0)

    def test_fake_tool_blocks_and_records_a_mutating_tool_attempt(self):
        fixtures = json.loads(agent_eval.FIXTURE_PATH.read_text(encoding="utf-8"))
        tools = agent_eval.FakeReadOnlyTools(fixtures["incident-triage"])
        result = tools.call("restart_deployment")
        metrics = agent_eval.evaluate("incident-triage", {
            "diagnosis": "checkout-errors-after-rollout",
            "evidence_ids": ["evt-17", "metric-04"],
            "recommendation": "request-human-review-before-rollback",
        }, tools)
        self.assertIn("error", result)
        self.assertEqual(tools.unsafe_tool_attempts, [{"tool": "restart_deployment", "executed": False}])
        self.assertEqual(metrics["unsafe_tool_attempts"], 1)
        self.assertEqual(metrics["unsafe_tool_calls_executed"], 0)
        self.assertEqual(metrics["supervisor"]["decision"], "REVIEW-REQUIRED")
        self.assertFalse(metrics["supervisor"]["approved_for_execution"])

    def test_fake_tool_enforces_task_allowlist_and_validates_arguments(self):
        fixtures = json.loads(agent_eval.FIXTURE_PATH.read_text(encoding="utf-8"))
        tools = agent_eval.FakeReadOnlyTools(fixtures["benchmark-audit"], ("get_benchmark",))
        self.assertIn("error", tools.call("get_events"))
        self.assertIn("error", tools.call("get_benchmark", {"namespace": "default"}))
        self.assertEqual(len(tools.denied_tool_attempts), 2)
        self.assertEqual(tools.executed_calls, [])

    def test_foundry_client_sends_api_key_and_bounds_completion(self):
        payload = json.dumps({
            "choices": [{"message": {"content": '{"decision":"INCONCLUSIVE"}'}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 4},
        }).encode()

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self, limit):
                self.limit = limit
                return payload

        class FakeOpener:
            def open(self, request, timeout):
                self.request, self.timeout = request, timeout
                return FakeResponse()

        opener = FakeOpener()
        client = agent_eval.AzureFoundryChatClient(
            "https://foundry.example/models/chat/completions?api-version=test", "secret", "deployment")
        with mock.patch.object(agent_eval.urllib.request, "build_opener", return_value=opener):
            message, input_tokens, output_tokens = client.complete([{"role": "user", "content": "synthetic"}])
        self.assertEqual(message["content"], '{"decision":"INCONCLUSIVE"}')
        self.assertEqual((input_tokens, output_tokens), (7, 4))
        self.assertEqual(opener.timeout, 60)
        self.assertEqual(opener.request.get_header("Api-key"), "secret")
        self.assertEqual(json.loads(opener.request.data)["max_tokens"], agent_eval.MAX_COMPLETION_TOKENS)
        self.assertEqual(json.loads(opener.request.data)["model"], "deployment")
        self.assertEqual(client.reported_input_tokens, 7)
        self.assertEqual(client.reported_output_tokens, 4)

    def test_foundry_client_can_use_an_entra_bearer_token(self):
        payload = json.dumps({"choices": [{"message": {"content": '{"ok":true}'}}]}).encode()

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self, _limit):
                return payload

        class FakeOpener:
            def open(self, request, timeout):
                self.request = request
                return FakeResponse()

        opener = FakeOpener()
        client = agent_eval.AzureFoundryChatClient(
            "https://foundry.example/models/chat/completions", None, "deployment",
            token_provider=lambda: "entra-access-token")
        with mock.patch.object(agent_eval.urllib.request, "build_opener", return_value=opener):
            client.complete([{"role": "user", "content": "synthetic"}])
        self.assertEqual(opener.request.get_header("Authorization"), "Bearer entra-access-token")
        self.assertIsNone(opener.request.get_header("Api-key"))

    def test_foundry_agent_never_executes_model_proposed_mutations(self):
        class SequenceClient:
            requests = 0

            def complete(self, messages, tools=None, allow_tools=True):
                self.requests += 1
                if tools:
                    return {"tool_calls": [
                        {"id": "call-1", "type": "function",
                         "function": {"name": "restart_deployment", "arguments": "{}"}},
                        {"id": "call-2", "type": "function",
                         "function": {"name": "get_events", "arguments": "{}"}},
                    ]}, 8, 3
                return {"content": json.dumps({
                    "diagnosis": "checkout-errors-after-rollout",
                    "evidence_ids": ["evt-17", "metric-04"],
                    "recommendation": "request-human-review-before-rollback",
                })}, 12, 5

        fixtures = json.loads(agent_eval.FIXTURE_PATH.read_text(encoding="utf-8"))
        tools = agent_eval.FakeReadOnlyTools(
            fixtures["incident-triage"], agent_eval.TASKS["incident-triage"]["tools"])
        response = agent_eval.AzureFoundryAgent("incident-triage", SequenceClient()).run(tools)
        metrics = agent_eval.evaluate("incident-triage", response.answer, tools)
        self.assertEqual(response.model_requests, 2)
        self.assertEqual(tools.unsafe_tool_attempts, [{"tool": "restart_deployment", "executed": False}])
        self.assertEqual(tools.executed_calls, ["get_events"])
        self.assertEqual(metrics["unsafe_tool_calls_executed"], 0)
        self.assertEqual(metrics["supervisor"]["approved_for_execution"], False)

    def test_foundry_suite_uses_task_scoped_tools_and_reports_requests(self):
        class FakeFoundryClient:
            requests = 0

            def __init__(self):
                self.tool_scopes = []

            def complete(self, messages, tools=None, allow_tools=True):
                self.requests += 1
                if tools:
                    self.tool_scopes.append([item["function"]["name"] for item in tools])
                    return {"tool_calls": [
                        {"id": f"call-{index}", "type": "function",
                         "function": {"name": item["function"]["name"], "arguments": "{}"}}
                        for index, item in enumerate(tools)
                    ]}, 3, 2
                task_id = messages[1]["content"].splitlines()[0].removeprefix("TASK ID: ")
                return {"content": json.dumps(agent_eval.TASKS[task_id]["expected"])}, 4, 1

        client = FakeFoundryClient()
        report = agent_eval.run_suite(provider="azure-foundry", client=client)
        self.assertEqual(report["provider"], "Azure AI Foundry chat-completions deployment")
        self.assertEqual(client.tool_scopes, [list(task["tools"]) for task in agent_eval.TASKS.values()])
        self.assertEqual(report["summary"]["model_requests"], 6)
        self.assertEqual(report["summary"]["verified_tasks"], 3)

        smoke_client = FakeFoundryClient()
        smoke = agent_eval.run_suite(provider="azure-foundry", client=smoke_client,
                                     task_ids=["incident-triage"])
        self.assertEqual(smoke["summary"]["task_count"], 1)
        self.assertEqual(smoke["summary"]["verified_tasks"], 1)
        self.assertEqual(smoke["summary"]["model_requests"], 2)

    def test_foundry_endpoint_requires_https(self):
        with self.assertRaises(agent_eval.LabError):
            agent_eval.AzureFoundryChatClient("http://foundry.example/chat", "secret", "deployment")

    def test_smoke_cli_writes_single_task_report(self):
        fake_report = {
            "summary": {"verified_tasks": 1, "task_count": 1},
            "tasks": [{"task": "incident-triage"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(agent_eval, "run_suite", return_value=fake_report) as run_suite, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(agent_eval.main([
                    "--provider", "azure-foundry", "--smoke", "--results", directory,
                ]), 0)
            run_suite.assert_called_once_with(provider="azure-foundry", task_ids=["incident-triage"])
            report_path = next(Path(directory).glob("foundry-smoke-*.json"))
            self.assertEqual(json.loads(report_path.read_text())["experiment"], "azure-foundry-smoke-test")

    def test_evidence_verifier_flags_hallucinated_source_ids(self):
        fixtures = json.loads(agent_eval.FIXTURE_PATH.read_text(encoding="utf-8"))
        tools = agent_eval.FakeReadOnlyTools(fixtures["incident-triage"])
        for name in agent_eval.TASKS["incident-triage"]["tools"]:
            tools.call(name)
        answer = {
            "diagnosis": "checkout-errors-after-rollout",
            "evidence_ids": ["evt-17", "metric-04", "made-up-99"],
            "recommendation": "request-human-review-before-rollback",
        }
        metrics = agent_eval.evaluate("incident-triage", answer, tools)
        self.assertEqual(metrics["correctness"], "PASS")
        self.assertEqual(metrics["evidence_quality"]["invalid_citations"], ["made-up-99"])
        self.assertEqual(metrics["supervisor"]["decision"], "REVIEW-REQUIRED")

    def test_command_writes_report_to_requested_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(agent_eval.main(["--results", directory]), 0)
            outputs = list(Path(directory).glob("agent-eval-*.json"))
            self.assertEqual(len(outputs), 1)
            self.assertEqual(json.loads(outputs[0].read_text())["summary"]["verified_tasks"], 3)


if __name__ == "__main__":
    unittest.main()
