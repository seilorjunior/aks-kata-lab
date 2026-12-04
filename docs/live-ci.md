# Live end-to-end workflow (manual, costs money)

[.github/workflows/live-e2e.yml](../.github/workflows/live-e2e.yml) runs the **real** lab on Azure with the Bash scripts:
`azd provision`, `smoke`, the dashboard, then `azd down` plus a safety net that deletes the resource group only if it still
carries this run's `azd-env-name` tag. It starts only when you click **Run workflow** and the `live-azure` environment approves.

> **Status: written, not yet run on GitHub.** The Bash smoke test itself *was* run end to end against a real cluster
> from Git Bash on Windows (see the README status table). This workflow, its OIDC sign-in, and azd in CI have not been
> exercised. Expect to fix small things on the first run.

## One-time setup

1. **Use a dedicated subscription** that you are happy to spend a few dollars in per run. Check region and quota with
   the `Capacity` action first.
2. **Create an app registration (or user-assigned managed identity)** for GitHub and give it a **federated credential**:
   issuer `https://token.actions.githubusercontent.com`, subject `repo:<owner>/<repo>:environment:live-azure`, audience
   `api://AzureADTokenExchange`. No client secret is created or stored.
3. **Grant it Contributor on the subscription.** The lab registers the preview feature
   `Microsoft.ContainerService/KataVMIsolationV2Preview` and the resource provider, creates a resource group, and
   deploys AKS, which Contributor covers. Tighten this to a custom role once it works.
4. **Create the GitHub environment `live-azure`** (Settings, Environments) and add **required reviewers** so a run cannot
   start without a human accepting the cost. Do not allow it for pull requests from forks.
5. **Add repository variables** (not secrets; they are identifiers): `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`,
   `AZURE_SUBSCRIPTION_ID`. The job is skipped while `AZURE_CLIENT_ID` is empty.

## What a run does

- Creates the azd environment `kata-ci-<run id>` and provisions it. The azd hooks approve through `LAB_ASSUME_YES=1`.
- Runs `bash scripts/bash/lab.sh smoke` (optionally `--include-template`) and builds the dashboard.
- Uploads `results/` as an artifact. It does **not** upload `.lab/` (kubeconfig, ownership token) or `.azure/`.
- Always tears down with `azd down --force --purge`, then deletes the group if it is still there and tagged for this run.

## Known risks

- The runner's Azure CLI may be older than the lab's minimum (2.80.0); the preflight then stops with a clear message.
- Quota, region, or Kata image availability can fail provisioning; the teardown still runs.
- If both `azd down` and the safety net fail, resources keep billing. Set the optional budget alert
  (see [experiments.md](experiments.md#budget-alert-optional)) and check the subscription after a failed run.
