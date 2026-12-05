# Offline sample releases

## Scope and implementation evidence

This release path packages synthetic examples, not lab evidence. Inspection confirmed
that `demo/dashboard.py` reads state and results relative to its `--root`, and its
normal footer assumes a real pod execution. The release generator must therefore
use an isolated temporary root, generate only deterministic fixture reports, and
replace those live-context captions in the generated HTML (not the dashboard source).
No repository `results/`, `.lab/`, `.azure/`, credentials, environment files, or
downloaded source are inputs. The only data inputs are `demo/fixtures.json` and
`demo/expected.json`; scenario results are recomputed locally and checked.
The one additional input is the repository's reviewed static
`docs/architecture.svg` schematic, copied into the isolated synthetic root and
inlined by the existing dashboard renderer. It is labeled reference-only, not
live evidence; the bundle's file allowlist is unchanged.

Verified upstream action tags via `git ls-remote`:

* `actions/checkout` v4.3.1: `34e114876b0b11c390a56381ad16ebd13914f8d5`
* `actions/setup-python` v5.6.0: `a26af69be951a213d495a4c3e4e4022e16d87065`

Docker Hub's authenticated public manifest endpoint for `library/python:3.12-slim`
returned the multi-platform index digest
`sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`.
Both isolation pods retain the `python:3.12-slim` tag alongside this digest.
The previous manifest used `3.13-slim`; selecting `3.12-slim` is intentional to
match this request and the offline CI Python version.
Dependabot updates GitHub Actions and Docker image references in `/manifests`.
**Correction:** current Dependabot Docker support does scan Kubernetes YAML, not
just Dockerfiles. Its [Docker file fetcher](https://github.com/dependabot/dependabot-core/blob/main/docker/lib/dependabot/docker/file_fetcher.rb)
accepts Kubernetes YAML; its [parser](https://github.com/dependabot/dependabot-core/blob/main/docker/lib/dependabot/docker/file_parser.rb)
reads multi-document YAML, recursively finds `image` keys, and recognizes
`tag@sha256:digest` references. These upstream implementations were checked on
2026-12-05. No dummy Dockerfile is needed.

Review Docker update PRs rather than auto-merging them. For an isolation image
refresh, retain **`python:3.12-slim`**, verify the proposed multi-platform digest
against Docker Hub's public `library/python` manifest endpoint, and update both
isolation pod references together. A proposed tag/runtime change is a separate
compatibility decision, not a routine digest refresh. Dependabot scheduling is not
proof that its hosted updater has successfully run.

### Native Dependabot proposals and optional reviewer dispatch

Native Dependabot Docker updates for `/manifests` provide image-update PRs
without a custom updater or dummy Dockerfile. Ordinary Dependabot PRs trigger
the configured pull-request checks normally. The `GITHUB_TOKEN` event-suppression
rule concerns custom workflows creating events with that token, **not ordinary
Dependabot PRs**; there is no custom image-proposal workflow in this repository.
The Actions setting allowing workflows to create/approve PRs is not a prerequisite
for these native Dependabot proposals.

**Required before merge:** inspect the digest/tag changes and require successful
offline checks on the exact current PR head. Reviewers may explicitly dispatch
**Offline tests** to rerun both platforms on a reviewed Dependabot branch:

```sh
gh pr view <PR_NUMBER> --json headRefName --jq .headRefName
gh workflow run offline-tests.yml --ref <PR_HEAD_BRANCH>
gh run list --workflow offline-tests.yml --branch <PR_HEAD_BRANCH>
gh run watch <DISPATCH_RUN_ID> --exit-status
```

Alternatively select that branch in **Actions → Offline tests → Run workflow**.
The dispatchable workflow must already exist on the repository's default branch.
Confirm the run uses the exact current PR head commit and that **both** Windows
(Python, PowerShell, Bicep) and Linux (Python, Bash) jobs succeed. A run on an older
PR-head commit is stale; missing/skipped runs or asset presence are not PASS.
Do not use this procedure to execute arbitrary unreviewed fork/branch code.
No hosted Dependabot or manually dispatched offline workflow has been run or
claimed successful by this implementation.

Manual fallback (read-only registry lookup; no container or Azure operation):

```powershell
$token = (Invoke-RestMethod 'https://auth.docker.io/token?service=registry.docker.io&scope=repository:library/python:pull').token
$response = Invoke-WebRequest 'https://registry-1.docker.io/v2/library/python/manifests/3.12-slim' -Headers @{ Authorization = "Bearer $token"; Accept = 'application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json' }
$response.Headers['Docker-Content-Digest']
```

Do not print or save the temporary registry token. Independently hash the response
body and compare it with `Docker-Content-Digest`, confirm it is the intended
multi-platform index, then apply the verified digest to both tagged references.
Review the diff and run offline checks before merging; an actual image pull and
live Kata compatibility remain separately unverified until exercised.

This is a bounded workflow/asset-generator change. No scenario skill root,
assessment, task ID, `task.md`, or workflow progress path was supplied; none is
invented here. Execution extension discovery reported none applicable.

## Publication

The tag/manual release workflow runs the reusable offline suite first on Windows
and Linux: Python unit tests, PowerShell mocks, Bash mocks, and Bicep compilation.
It then generates fresh synthetic assets and creates a **draft prerelease**
(`--draft --prerelease --latest=false`) because the Kata v2 lab is a preview.
No Azure login, deployment, cluster access, or live verification occurs.
Only existing tags of the form `vMAJOR.MINOR.PATCH` are accepted. Manual runs on a
branch fail closed; the workflow never creates a tag. Workflow token permissions
are read-only except the final draft-release job's `contents: write`.

After review, merge the change and check CI for the exact intended commit. The
following are publication instructions only, not commands run during implementation:

```sh
git tag -a v0.1.0 <reviewed-commit-sha> -m "Offline synthetic sample v0.1.0"
git push origin refs/tags/v0.1.0
# Alternatively, rerun against an existing tag (do not use a branch ref):
gh workflow run release.yml --ref v0.1.0
# Review the successful run, draft notes, checksums and downloaded assets, then:
gh release edit v0.1.0 --draft=false --prerelease --latest=false
```

Do not run both triggers for the same successful draft; creation intentionally
fails if a release already exists rather than silently replacing its assets.
Use `gh run list --workflow release.yml` and `gh run watch <run-id> --exit-status`
to verify the gates. A green offline run is **not** proof of live AKS availability,
VM isolation, image pulls, permissions, template performance, or Azure quota.
The included verification matrix labels every live item reference-only/unverified.
Uploaded assets are exactly `sample-dashboard.zip`, `dashboard.html`,
`verification-matrix.md`, and `SHA256SUMS`. The matrix is also the draft's release
notes. `sample-data.json` and `README.txt` are inside the zip, not separate uploaded
assets. Nothing automatically publishes the draft or marks it Latest.

## Local assets

```sh
python -B demo/release_sample.py --output <new-empty-path-outside-repository>
python -B -m unittest discover -s tests -p "test_*.py" -v
pwsh -NoProfile -File scripts/ps1/test-offline.ps1
bash scripts/bash/test-offline.sh
az bicep build --file infra/main.bicep --stdout
```

The bundle contains only `dashboard.html`, `sample-data.json`,
`verification-matrix.md`, `README.txt`, and `SHA256SUMS`. The HTML is standalone;
no service, browser-side script, telemetry or network request is needed to view it.
The generator rejects existing output paths and output paths inside the repository.
It builds and validates everything before writing the new destination.

## Implementation validation

Recorded local checks (2026-12-05; working directory `C:\Git\aks-agent`):

* `python -B -m unittest discover -s tests -p 'test_*.py' -v`: 57 tests
  passed, exit 0, Windows Python 3.13.
* `wsl -d Ubuntu -- bash -lc 'cd /mnt/c/Git/aks-agent && python3 -B -m unittest discover -s tests -p "test_*.py" -v'`:
  57 tests passed, exit 0, Ubuntu Python 3.12.3.
* `wsl -d Ubuntu -- bash -lc 'cd /mnt/c/Git/aks-agent && bash scripts/bash/test-offline.sh'`:
  passed, exit 0. All cloud tools intercepted by the existing mock suite.
* `az bicep build --file infra/main.bicep --stdout | Out-Null; exit $LASTEXITCODE`:
  compiled, exit 0, Bicep 0.41.2. CLI printed an available-update notice,
  not a source compilation diagnostic. No infrastructure was deployed.
* `pwsh -NoProfile -File scripts/ps1/test-offline.ps1`: exit 1.
  Initial attempt encountered the concurrently changing fake nodepool list
  implementation; a later attempt reached `lab.ps1:934` and failed with
  `Resource group absence was not confirmed. Keeping local state for recovery.`
  These harness/cleanup files are outside this change's ownership and were not
  edited here. The release gate intentionally stays blocking until this passes.
* `python -B -m unittest discover -s tests -p 'test_release.py' -v`: all five
  targeted release tests passed, exit 0. Fixture hash validation initially failed
  because raw Windows CRLF hashes were used; corrected to verified LF-canonical
  hashes, preserving the same reviewed fixture contents on both operating systems.
* Pylance syntax checks and editor diagnostics: no errors in the new generator,
  release tests, or changed workflow YAML.
* Generated and scanned the standalone sample at
  `C:\Users\seilorjunior\AppData\Local\Temp\aks-synthetic-release-827bd6d1-73ea-4688-bf36-0561ce2ce258`.
  Verified exact zip allowlist, checksums, no UUID/cloud resource identifiers,
  no known credential patterns, no ambient secret/node sentinel, and no local
  machine hostname. No local state or result files were copied.

Changed files: `.github/workflows/offline-tests.yml`, `.github/workflows/release.yml`,
`.github/dependabot.yml`, `manifests/isolation.yaml` (image references only),
`demo/release_sample.py`, `tests/test_release.py`, and this document.
No commits, tags, releases, Azure operations, or edits to other owners' files.
No whole-solution build applies to this repository; Bicep compilation is the
static build check, and Python unit/mock suites are the execution checks.

Publication is **not yet ready**: the PowerShell suite must pass, followed by
successful GitHub-hosted Windows/Linux gates on the reviewed tag and manual asset
review. Generated assets alone do not prove that these gates passed.

### Final verification update

After the other owner's cleanup/mock changes stabilized, the final
`pwsh -NoProfile -File scripts/ps1/test-offline.ps1` rerun passed (exit 0):
`Offline azd lifecycle and five-scenario orchestration checks passed`.
The earlier failing attempts above remain recorded as historical evidence, not
the current gate status. All four local check categories now pass. Publication
still requires the hosted gates on the intended tag and human review of the draft.

Integrity review verdict: **PASS**, no open findings. Readable record:
`C:\Users\seilorjunior\AppData\Local\Temp\aks-release-integrity-review.md`.
The reviewer originally noted the then-open PowerShell gate; its successful final
rerun is recorded above without changing the reviewer's record.
Scoped `git diff --check` also passed. No release/tag/push/commit was performed.

### Follow-up scope and verification

Research confirmed the parent's dashboard now recognizes `paired-benchmark` and
`failure-recovery` report stems, and renders AgentLoop correctness, model refusal,
and containment separately. Parent tests cover these offline paths and cleanup's
ownership snapshot/managed node resource group. The release matrix now explicitly
distinguishes **OFFLINE-VALIDATED** mock/test paths from unverified live behavior.
This label describes the recorded offline checks above and the required hosted
gate, not the mere existence of generated assets or a newly performed live check.

Presence-only environment checks confirmed both `LAB_LLM_ENDPOINT` and
`LAB_LLM_API_KEY` are unconfigured; no values were printed. Real-model validation
is **BLOCKED / UNVERIFIED**. The live cleanup workflow has never been exercised
as part of this release; offline ownership/recovery tests are not live deletion
evidence. No actual parent results or new experiment reports enter the sample.

This follow-up is bounded release metadata, documentation, configuration, and
focused assertion maintenance; no scenario root was supplied. Its check is only
`python -B -m unittest discover -s tests -p 'test_release.py' -v`.
The previous source integrity verdict remains PASS; this follow-up does not
repeat delegation, publication, full-suite tests, or live operations.

Focused follow-up check: five release tests passed (exit 0, Windows Python 3.13).
No full-suite rerun or publication was performed.

### Static schematic follow-up

Inspection confirmed `dashboard.load_data` requires `docs/architecture.svg`
relative to its isolated root; otherwise it renders the missing-architecture
placeholder. The repository SVG is a static inline drawing (no script, external
asset, credential, subscription ID, or node ID); its reviewed LF-canonical SHA256
is `bffbdb0bb599dab5ab42294eb7da46f92d1be5ce6ad812b56866861afa298c51`.
The generator validates this hash and scans the schematic before rendering.
Only the standard SVG XML namespace declaration is exempted from the
network-URL scan; network resource URLs remain forbidden. The rendered section
gets an explicit static/reference-only label so the schematic's illustrative
deployment descriptions cannot be mistaken for live release evidence.
Focused tests must assert the inline drawing is present and the
missing-architecture placeholder is absent, while keeping asset names unchanged.

Final focused check: `python -B -m unittest discover -s tests -p 'test_release.py' -v`
passed all five tests (exit 0, Windows Python 3.13), including inline architecture,
missing-placeholder absence, unchanged bundle allowlist, credential/identifier
scans and checksums. The test also rejects a network resource using the SVG
namespace URI in `href` and rejects an unreviewed schematic hash. No full suite,
publication, real-model call, Azure operation, or delegation was performed during
these follow-ups. The prior independent review record covers the original change;
the follow-up is ready for the parent's updated-output review.

### Reviewer-dispatch follow-up

Added `workflow_dispatch` to the existing read-only, two-platform offline workflow,
without changing its pinned actions or job steps. Native Dependabot PRs run normal
PR checks; manual dispatch is available for reviewer-requested reruns against each
reviewed update PR head. No additional PR-creation Actions setting is required.
Focused release test rerun: all five tests passed (exit 0, Windows Python 3.13),
including the new dispatch-trigger assertion. No hosted workflow was dispatched,
and no full suite, delegation, commit, tag, release, or deployment was performed.

### Final native-update and preview-release follow-up

The final scope uses only native Dependabot Docker manifest updates and keeps
manual offline dispatch available. Removed superseded custom-updater instructions.
The release creation command is now explicitly draft + prerelease + not-Latest;
the stable-shaped `v0.1.0` tag still passes validation, but its GitHub release is
marked prerelease. Offline gates, synthetic asset contents, and upload names are
unchanged. This final follow-up requires only the focused release tests, with no
delegation, hosted workflow execution, or publication.
Final focused validation: `python -B -m unittest discover -s tests -p 'test_release.py' -v`
passed all five tests (exit 0, Windows Python 3.13), including draft/prerelease/
not-Latest flags and absence of obsolete updater-file references in this document.
No full-suite rerun, delegation, commit, tag, release, or deployment was performed.
