# Contributing

Thanks for helping improve this lab. It is a small, opinionated project, so please keep changes focused.

## Ground rules

- **Both shells stay equivalent.** A behavior change in `scripts/ps1/lab.ps1` needs the matching change in
  `scripts/bash/lab.sh` (and the reverse), with tests in both offline suites.
- **No silent fallbacks.** Fail with an actionable message instead of guessing a subscription, region, or
  cleanup target. Destructive or billable steps must stay behind an explicit approval.
- **Honest claims.** Do not present preview behavior, one-node measurements, or deterministic tools as
  production guarantees or as LLM agent behavior.
- **Never commit** `.azure/`, `.lab/`, or `results/`, and never add subscription IDs, tokens, or customer data.

## Run the checks (no Azure needed)

```powershell
.\scripts\ps1\test-offline.ps1
python -B -m unittest discover -s tests -p "test_*.py" -v
bicep build .\infra\main.bicep --stdout | Out-Null
```

```bash
bash scripts/bash/test-offline.sh
python3 -B -m unittest discover -s tests -p "test_*.py" -v
```

The CI also runs ShellCheck 0.10.0, `compileall`, kubeconform on `manifests/` and PSScriptAnalyzer 1.24.0;
it pins Bicep CLI 0.45.6. Run `shellcheck -S warning scripts/bash/*.sh` locally.

`.sh` files must use LF line endings (enforced by `.gitattributes`). The same checks run in GitHub Actions on
Windows and Ubuntu.

## Changing the five workloads

Update `demo/scenarios.py`, `demo/fixtures.json`, and `demo/expected.json` together. A Python test verifies
that the golden results match the real reports, and the README walkthrough for that example must change
with them.

## Pull requests

Describe what you ran. Say clearly which parts were verified only offline and which against a real cluster,
and include the region, Kubernetes version, and node image for any live result.

## Reproducibility and evidence

Keep action references pinned to full commit SHAs and workload/initializer image references pinned to registry-verified
digests. Pinning a new image is not proof that it runs on AKS: report offline and live verification separately.
Review Dependabot proposals; do not merge an update merely because its tag is newer.

New experiment outputs must retain failed/partial evidence and distinguish task correctness, model refusal and
containment. Do not infer containment from generated stdout, or confidence from correlated pod samples on one node.
Releases may publish only the bundled synthetic sample dashboard and verification metadata, never a developer's
live results, kubeconfig, ownership state, Azure environment or model credentials.

To cut a release: rename `## Unreleased` in `CHANGELOG.md` to `## X.Y.Z` (and start a new `## Unreleased`), merge it,
then push the tag `vX.Y.Z`. The release workflow rejects a tag with no matching changelog section, reruns the offline
tests and creates a draft prerelease for review.
