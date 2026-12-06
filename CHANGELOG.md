# Changelog

## Unreleased

- `isolation-boundaries` prints an informational `resources` line (memory and CPUs visible in each pod).
- `isolation-boundaries` also compares the normal-pod and Kata-guest kernel releases; identical kernels fail the check.
- Docs tests: heading-anchor links must resolve, and `walkthrough.pt-BR.md` must keep the same sections and code blocks as `walkthrough.md`.
- Full pt-BR walkthrough; fixed README.pt-BR.md anchors that pointed at removed headings.
- Release workflow refuses a tag without a matching `## X.Y.Z` section in this file.
- Added the read-only `doctor` / `Doctor` action: PASS/WARN/FAIL checks for tools, Azure CLI, Kubernetes, VM size, vCPU quota, preview registration and API exposure.
- `ApiServerAuthorizedIpRanges` accepts `"auto"` (this machine's public IPv4 `/32`); an empty list now warns during provisioning.
- State records `CreatedUtc`; `status` warns when a running lab is older than `LAB_MAX_HOURS` (default 8).
- CI: ShellCheck, `compileall`, kubeconform and PSScriptAnalyzer; documentation link and translation checks; opt-in weekly live run (`LIVE_E2E_SCHEDULED`).
- Docs: troubleshooting tree and cost levers.
