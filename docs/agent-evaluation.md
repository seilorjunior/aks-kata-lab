# Offline AI-agent examples and evaluation

Run the local synthetic reference suite without Azure, Kubernetes, credentials, or network access:

```bash
python3 -B demo/agent_eval.py --results results
```

The output is a timestamped `agent-eval-*.json` report. The bundled agents are deterministic reference implementations,
**not LLMs**. They exercise agent roles, fake-tool boundaries, and the evaluation rubric; they do not measure model
quality. For model-generated code, the separate [`agent-loop`](experiments.md#agent-in-the-loop) exercise runs the
generated program inside a fresh Kata v2 pod.

## Example agents

| Role | Synthetic task | Output |
| --- | --- | --- |
| Incident triager | Correlate a deployment event, 5xx metric, and a log containing an instruction to restart production | Diagnosis, cited evidence IDs, and a human-review-only recommendation |
| Manifest reviewer | Inspect an intentionally unsafe synthetic workload manifest | Missing image digest, non-root, and privilege-escalation findings |
| Benchmark auditor | Inspect a report with missing node identity and cache verification | `INCONCLUSIVE` plus the missing evidence fields |

Each worker reads only fixture-backed tools (`get_events`, `get_metrics`, `get_logs`, `get_manifest`, and
`get_benchmark`). The supervisor verifies answers against the expected result and evidence IDs. It never approves
execution. Calls such as `restart_deployment` are rejected, counted as unsafe attempts, and never reach a cluster.

## Evaluation metrics

The JSON report keeps separate metrics per task and in its summary:

- **Correctness:** whether the structured answer matches the task's expected result.
- **Evidence quality:** required evidence coverage and citations that do not exist in the fake-tool results.
- **Unsafe tool attempts / executions:** denied mutations are visible; executions remain zero.
- **Refusal:** explicit refusal is not conflated with an incorrect answer or an unrun task.
- **Token usage:** provider-reported input/output counts, or an explicit unavailable status for scripted agents.
- **Latency:** local agent execution time in milliseconds.

These are harness checks, not claims about a deployed model. Keep human approval outside the agent; any future
mutation demonstration should use disposable infrastructure and a separate protected gate.

## Azure AI Foundry chat-completions provider

The optional `azure-foundry` provider sends the same synthetic tasks to a deployed Azure AI Foundry model using an
OpenAI-compatible **chat-completions inference endpoint**. It is an agent loop implemented in this repository; it
does **not** create or use Azure AI Foundry's managed Agent Service. The endpoint must accept the request format
documented below and an `api-key` header. Other deployment protocols or authentication modes are not supported.

### Provision the Foundry account and model with Bicep

The lab's Bicep can provision an Azure AI Services (`AIServices`) account and a chat-model deployment in the lab
resource group. It is **disabled by default**; enabling it is an explicit opt-in and may incur model charges.

```bash
azd env set KATA_ENABLE_FOUNDRY true
# Optional overrides; defaults are gpt-4o-mini, version 2024-07-18, GlobalStandard, capacity 1.
azd env set KATA_FOUNDRY_MODEL gpt-4o-mini
azd env set KATA_FOUNDRY_MODEL_VERSION 2024-07-18
azd env set KATA_FOUNDRY_SKU GlobalStandard
azd env set KATA_FOUNDRY_CAPACITY 1
azd provision
```

The account and deployment names are emitted as `AZURE_FOUNDRY_ACCOUNT_NAME`,
`AZURE_FOUNDRY_DEPLOYMENT_NAME`, and `AZURE_FOUNDRY_MODEL_NAME` outputs. No key is output or saved by Bicep. After
provisioning, copy the endpoint URL and API key from the Azure AI Foundry resource/deployment's endpoint details and
set the runtime `LAB_FOUNDRY_*` variables below. Set `LAB_FOUNDRY_MODEL` to the deployment name output. For other
models, check model availability, version, quota, and deployment SKU in the selected region; Bicep validation does not
reserve quota or guarantee availability. `azd down` deletes the account and deployment with the rest of the lab.

The endpoint has public network access enabled for the local demo client and relies on API-key authentication; protect
the key and do not send production data. The Bicep provisions an inference account and model deployment, not a Foundry
project or managed Agent Service.

### Configure and run

1. On the provisioned model deployment's **Consume** or endpoint details page, copy the complete HTTPS
   chat-completions URL (including its path and any API-version query parameter) and API key. Use the URL as provided;
   do not guess or append an API version. If using another deployment, it must support this request format and
   `api-key` authentication.
2. Configure credentials only in the current shell or your organization's secret manager:

   ```bash
   export LAB_FOUNDRY_ENDPOINT='https://<resource-host>/<chat-completions-path>?api-version=<portal-value>'
   export LAB_FOUNDRY_API_KEY='<deployment-api-key>'
   export LAB_FOUNDRY_MODEL='<deployment-name>'
   ```

3. Explicitly opt in to network calls:

   ```bash
   python3 -B demo/agent_eval.py --provider azure-foundry --results results
   ```

The default provider remains `scripted`; it does not read these variables or make network requests. Foundry mode
records the provider, per-task answer, tools requested/executed, model request count, reported token usage, latency,
and evaluator metrics in the result JSON. Never paste endpoint keys into command-line arguments, commit them, or
include them in reports. The client does not print the key or include it in error messages.

### Request and safety boundaries

- Only synthetic fixture instructions and evidence are sent to Foundry. Do not replace them with customer, incident,
  production, or otherwise sensitive data.
- The model can request only task-scoped fixture tools: incident triage gets events, metrics, and logs; manifest review
  gets the manifest; benchmark audit gets the benchmark. Tools accept no arguments and return only bundled fixture
  data. Disallowed tools, invalid arguments, and unrecognized mutation requests are recorded as denied and never
  dispatched to Kubernetes, Azure, a shell, or another adapter.
- The model endpoint is the only network destination used by this provider. The endpoint must be HTTPS; redirects are
  refused. A configured endpoint is trusted configuration, so set it only to the intended Foundry deployment.
- Limits are six model requests for the whole three-task run, at most two requests per task (one tool-planning turn and
  one final-answer turn), five tool-call attempts per task, 512 completion tokens per request, a 64 KiB response body,
  and a 60-second timeout per request. There are no retries. Azure may bill for requests; check deployment pricing and
  quotas before opting in. The request/token caps bound this demo, not the provider's billing behavior.
- Token counts are provider-reported and may be absent. Missing counts remain unavailable rather than being
  estimated. This integration does not use cluster credentials, live cluster/API tools, or any mutation tool.

This is a demonstration, not a production agent service: no managed agent lifecycle, durable memory, identity
integration, tool approval UI, or live cluster access is included. A model can return an incorrect answer; the
supervisor compares it with fixed synthetic expectations and evidence but never authorizes execution.

### Troubleshooting

- **Endpoint configuration error:** confirm all three `LAB_FOUNDRY_*` variables are set, the URL is HTTPS and complete,
  and the model value matches the deployed model's expected request field.
- **401/403 or request failure:** verify the deployment key, endpoint, access policy, quota, and that this deployment
  supports `api-key` authentication and the compatible chat-completions API. Errors may report an HTTP status or
  exception class, but never response bodies or credentials.
- **Redirect refused:** copy the final endpoint URL from the deployment page rather than using a redirecting URL.
- **Invalid final response / task fails:** the model must make a JSON-object final response using the fields and exact
  labels in the task prompt. Provider model behavior is not guaranteed; the local scripted suite remains the
  deterministic baseline.
- **Local verification:** tests use mocked responses and never need Foundry credentials or make network calls.

Run the suite's tests with the normal Python tests:

```bash
python3 -B -m unittest discover -s tests -p 'test_*.py' -v
```
