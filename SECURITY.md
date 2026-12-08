# Security policy

## Reporting a vulnerability

Please report security problems privately through GitHub's
[private vulnerability reporting](../../security/advisories/new) for this repository
instead of opening a public issue. Include the file, the command you ran, and what you observed.
This is a community lab maintained on a best-effort basis; there is no service-level agreement.

## What this project is, and is not

- It is a **disposable learning lab** for a public-preview Azure feature. It is not a hardened
  production design, and its isolation demonstrations are **not a penetration test**.
- Template initialization (`InitializeTemplate`) runs a **privileged, hostPID DaemonSet as node
  root**. Read [manifests/template-init.yaml](manifests/template-init.yaml) before running it, and only
  do so in a dedicated, disposable cluster.
- The AKS API endpoint is public. `ApiServerAuthorizedIpRanges` in `lab.config.json` can restrict
  source IPv4 CIDRs; an empty list leaves it open. This is not a replacement for identity-based access control.
- The default workloads are deterministic Python tools on synthetic data. The optional AgentLoop can
  send synthetic tasks to a configured model or Foundry project; it does not prove prompt-injection
  resistance. The model call runs outside the sandbox, and credentials are not passed to its pods.

## Handling secrets and local files

- Never commit `.azure/` (azd environments, subscription IDs), `.lab/` (kubeconfig, ownership token), or
  `results/`. They are git-ignored; keep it that way and check `git status` before every commit.
- The dashboard and reports are designed to omit the subscription ID and ownership token. If you find
  a place where they leak, please report it.
- Do not paste real credentials, customer data, or production records into the fixtures.

## Cost and cleanup

Created resources bill until `azd down` completes. Subscription-wide preview registration is intentionally
kept after cleanup because other resources might depend on it.
