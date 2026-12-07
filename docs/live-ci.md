# Live end-to-end workflow (manual, costs money)

[.github/workflows/live-e2e.yml](../.github/workflows/live-e2e.yml) runs the **real** lab on Azure with the Bash scripts:
`azd provision`, `smoke`, optional explicitly selected experiments, the dashboard, then `azd down` plus a safety net
that deletes the resource group only when the recorded subscription, environment, resource name, ownership token and
both ownership tags match. It starts only when you click **Run workflow** and the selected protected environment approves.
Optionally it also runs weekly (Monday 05:17 UTC) to catch preview, quota, or node-image drift, but only when the repository
variable `LIVE_E2E_SCHEDULED` is `true`; `LIVE_E2E_LOCATION` selects the region (default `eastus2`). Each scheduled run
bills like a manual one and still waits for `live-azure` approval. A read-only `doctor` step runs before provisioning.

> **Status: blocked on organization setup.** This public repository is currently under a personal GitHub account, so
> the required organization runner group and its workflow restriction are not configured. The Azure variables and
> runner configuration are also not available to the current integration. The workflow intentionally does not fall
> back to an unrestricted API endpoint. The Bash smoke test itself *was* run end to end against a real cluster from
> Git Bash on Windows (see the README status table); this workflow, its OIDC sign-in, and azd in CI have not been
> exercised.

## One-time setup

1. **Use a dedicated subscription** that you are happy to spend a few dollars in per run. Check region and quota with
   the `Capacity` action first.
2. **Transfer the repository to a GitHub organization** before configuring OIDC. Create an organization runner group named
   `live-e2e-fixed-egress`; restrict it to this repository and only
   `<org>/aks-kata-lab/.github/workflows/live-e2e.yml@refs/heads/main` and
   `<org>/aks-kata-lab/.github/workflows/model-eval.yml@refs/heads/main`; protect `main`. Register a dedicated Linux
   self-hosted runner in that group with the label `kata-live-egress`, give it a stable outbound IPv4 address, and
   install `jq` and `kubectl`. Do not share it with untrusted workloads. This restriction is required because the
   repository is public: untrusted pull-request workflows must not be able to target the runner.
3. **Create the GitHub environment `live-azure`** (Settings, Environments) and add **required reviewers** so a run cannot
   start without a human accepting the cost. Do not allow it for pull requests from forks.
4. **Create an app registration (or user-assigned managed identity)** for GitHub and give it a **federated credential**:
   issuer `https://token.actions.githubusercontent.com`, subject
   `repo:<org>/aks-kata-lab:environment:live-azure`, audience `api://AzureADTokenExchange`. No client secret is created
   or stored.
5. **Grant it Contributor on the subscription.** The lab registers the preview feature
   `Microsoft.ContainerService/KataVMIsolationV2Preview` and the resource provider, creates a resource group, and
   deploys AKS, which Contributor covers. Tighten this to a custom role once it works.
6. **Add repository variables** (not secrets; they are identifiers/configuration): `AZURE_CLIENT_ID`,
   `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, and `LIVE_E2E_API_SERVER_AUTHORIZED_IP_RANGES`. Set the last value to
   a JSON array of CIDRs matching the runner's stable egress, for example `["203.0.113.10/32"]` (replace the
   documentation-only address). The workflow rejects an empty or non-string JSON array and always disables
   unrestricted API access; provisioning validates CIDR syntax. The job is skipped while `AZURE_CLIENT_ID` is empty.
7. **Protect the optional experiments separately.** Create `live-azure-node-recovery` and `live-model-evaluation`
   environments with required reviewers. Add Azure federated credentials for the subjects
   `repo:<org>/aks-kata-lab:environment:live-azure-node-recovery` and
   `repo:<org>/aks-kata-lab:environment:live-model-evaluation` (the normal live workflow continues to use
   `repo:<org>/aks-kata-lab:environment:live-azure`). The environments use the same Azure variables and restricted
   runner; keep their approvals distinct.
8. **Configure model endpoint access only in `live-model-evaluation`.** Set `LAB_LLM_ENDPOINT`, `LAB_LLM_AUTH`,
   `LAB_LLM_MODEL` as environment variables and `LAB_LLM_API_KEY` as an environment secret. Do not store the key as a
   repository or organization-wide secret.

## What a run does

- Creates the azd environment `kata-ci-<run id>-<attempt>` and provisions unique resource names
  `rg-kata-ci-<run id>-<attempt>` and `aks-kata-ci-<run id>-<attempt>`. The azd hooks approve through `LAB_ASSUME_YES=1`.
- Applies the configured CIDR allowlist to `lab.config.json` for the job and keeps unrestricted API access disabled.
- Uses Azure's deployment validation API to check that the Bicep API-access and budget assertions reject invalid inputs.
  This step validates the compiled template only; it does not deploy resources.
- Runs `bash scripts/bash/lab.sh smoke` (optionally `--include-template`) and builds the dashboard.
- Optional dispatch inputs run pod-boundary checks, safe recovery, or the randomized performance study. The performance
  study creates 24 billable pools for its default image. Node recovery creates/replaces temporary pools and requires
  the separate `live-azure-node-recovery` environment approval.
- [Protected real-model evaluation](../.github/workflows/model-eval.yml) calls this workflow with only the two bundled
  synthetic tasks. It uses `live-model-evaluation`; model credentials are exposed only for endpoint validation and the
  model request step. Do not combine model evaluation with node recovery.
- Uploads `results/` as an artifact. It does **not** upload `.lab/` (kubeconfig, ownership token) or `.azure/`.
- Always attempts teardown with `azd down --force --purge`. The [cleanup helper](../demo/cleanup.py) then confirms
  the group is absent or deletes only the recorded owned group and polls for absence. Azure API errors are failures,
  never interpreted as "not found." Missing/mismatched ownership state refuses deletion if resources exist.
  The helper retains state for manual recovery. Its interrupted-provisioning, ownership rejection, timeout,
  deletion-failure and idempotency paths are covered offline, not a guarantee of live teardown.
  Before teardown it snapshots private ownership state and the cluster's managed node resource-group name in
  `.lab/cleanup-state.json` so postdown cannot erase the verification target. When that managed group was recorded,
  its absence is checked too; the helper never deletes a managed group directly. Snapshot state is not uploaded.

Standalone runs can set `KATA_RESOURCE_GROUP` and `KATA_CLUSTER_NAME` to explicit unused names before provisioning.
Keep the same overrides exported through status/cleanup; changing them after provisioning is rejected against
recorded state. Neither shell overwrites [lab.config.json](../lab.config.json).

## Known risks

- The workflow installs Azure CLI 2.80.0, Bicep CLI 0.45.6, and Python 3.12 explicitly; the lab's version preflight still verifies the CLI.
- Quota, region, or Kata image availability can fail provisioning; the teardown still runs.
- If both `azd down` and the safety net fail, resources keep billing. Set the optional budget alert
  (see [experiments.md](experiments.md#budget-alert-optional)) and check the subscription after a failed run.
- `always()` cannot guarantee cleanup if GitHub loses a runner or the job times out. Review the unique group name in
  Azure after any interrupted run. Budget alerts notify only; they are not a spending cap or automatic shutdown.
