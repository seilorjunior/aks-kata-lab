# Changelog

## Unreleased

- Added the read-only `doctor` / `Doctor` action: PASS/WARN/FAIL checks for tools, Azure CLI, Kubernetes, VM size, vCPU quota, preview registration and API exposure.
- `ApiServerAuthorizedIpRanges` accepts `"auto"` (this machine's public IPv4 `/32`); an empty list now warns during provisioning.
- State records `CreatedUtc`; `status` warns when a running lab is older than `LAB_MAX_HOURS` (default 8).
- CI: ShellCheck, `compileall`, kubeconform and PSScriptAnalyzer; documentation link and translation checks; opt-in weekly live run (`LIVE_E2E_SCHEDULED`).
- Docs: troubleshooting tree and cost levers.
