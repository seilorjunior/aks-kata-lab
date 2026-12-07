import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("release_sample", ROOT / "demo" / "release_sample.py")
release_sample = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_sample)


class ReleaseTests(unittest.TestCase):
    def test_bundle_is_allowlisted_standalone_synthetic_and_checksums_match(self):
        with tempfile.TemporaryDirectory() as directory:
            output = release_sample.generate(Path(directory) / "assets")
            expected = release_sample.PAYLOAD_NAMES | {"SHA256SUMS", "sample-dashboard.zip"}
            self.assertEqual({path.name for path in output.iterdir()}, expected)
            page = (output / "dashboard.html").read_text(encoding="utf-8")
            self.assertIn("OFFLINE SYNTHETIC SAMPLE", page)
            self.assertIn("UNVERIFIED", page)
            self.assertIn("checkout (50.0% errors", page)
            self.assertIn("<title>Kata v2 isolated-execution lab on AKS: architecture</title>", page)
            self.assertIn("Static reference schematic", page)
            self.assertNotIn("docs/architecture.svg not found.", page)
            for claim in ("executed in a fresh Kata v2 pod", "Results come from one disposable node",
                          "<script", 'src="http', 'href="http'):
                self.assertNotIn(claim, page)
            data = json.loads((output / "sample-data.json").read_text(encoding="utf-8"))
            self.assertEqual(len(data["reports"]), 5)
            matrix = (output / "verification-matrix.md").read_text(encoding="utf-8")
            for area in ("paired-benchmark", "failure-recovery",
                         "AgentLoop correctness / model refusal / containment",
                         "Cleanup ownership snapshot and managed node resource group"):
                row = next(line for line in matrix.splitlines() if line.startswith(f"| {area}"))
                self.assertIn("OFFLINE-VALIDATED (NOT LIVE)", row)
            model_row = next(line for line in matrix.splitlines() if line.startswith("| Real-model AgentLoop"))
            for marker in ("LAB_LLM_ENDPOINT", "LAB_LLM_API_KEY", "BLOCKED / UNVERIFIED"):
                self.assertIn(marker, model_row)
            cleanup_row = next(line for line in matrix.splitlines() if line.startswith("| Cleanup live workflow"))
            self.assertIn("Never exercised", cleanup_row)
            self.assertIn("UNVERIFIED", cleanup_row)
            self.assertIn("Asset or report presence does not automatically mean PASS.", matrix)
            self.assertIn("Generating assets locally does not run or certify the CI gates.", matrix)
            for report in data["reports"].values():
                self.assertEqual(report["session"], "synthetic-offline")
                self.assertEqual(report["kernel"], "unverified")
            for path in output.iterdir():
                if path.suffix != ".zip":
                    release_sample.scan(path.read_text(encoding="utf-8"))
            for line in (output / "SHA256SUMS").read_text().splitlines():
                digest, name = line.split("  ")
                self.assertEqual(digest, hashlib.sha256((output / name).read_bytes()).hexdigest())
            with zipfile.ZipFile(output / "sample-dashboard.zip") as archive:
                self.assertEqual(set(archive.namelist()), release_sample.PAYLOAD_NAMES | {"SHA256SUMS"})
                for name in release_sample.PAYLOAD_NAMES:
                    self.assertEqual(archive.read(name), (output / name).read_bytes())
                for line in archive.read("SHA256SUMS").decode().splitlines():
                    digest, name = line.split("  ")
                    self.assertEqual(digest, hashlib.sha256(archive.read(name)).hexdigest())

    def test_ambient_state_environment_and_results_are_not_inputs(self):
        sentinel = "PRIVATE-NODE-SENTINEL"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in (".lab/state.json", ".azure/credentials", ".env", "results/private.json"):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(sentinel, encoding="utf-8")
            # Use the real reviewed fixture/source inputs but a poisoned cwd and env.
            previous = Path.cwd()
            try:
                os.chdir(root)
                with mock.patch.dict(os.environ, {"HOSTNAME": sentinel, "AZURE_SUBSCRIPTION_ID": sentinel,
                                                  "GH_TOKEN": sentinel}):
                    output = release_sample.generate(root / "assets")
            finally:
                os.chdir(previous)
            with zipfile.ZipFile(output / "sample-dashboard.zip") as archive:
                for name in archive.namelist():
                    self.assertNotIn(sentinel, archive.read(name).decode())

    def test_unsafe_output_and_unreviewed_inputs_fail_closed(self):
        with self.assertRaises(ValueError):
            release_sample.generate(ROOT / "results" / "release")
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                release_sample.generate(directory)
            with mock.patch.object(release_sample, "INPUT_HASHES", {"fixtures.json": "0" * 64}):
                with self.assertRaisesRegex(ValueError, "Unreviewed synthetic input"):
                    release_sample.generate(Path(directory) / "assets")
            self.assertFalse((Path(directory) / "assets").exists())
            with mock.patch.object(release_sample, "SCHEMATIC_HASH", "0" * 64):
                with self.assertRaisesRegex(ValueError, "Unreviewed static architecture schematic"):
                    release_sample.generate(Path(directory) / "assets")
            self.assertFalse((Path(directory) / "assets").exists())

    def test_secret_and_identifier_scan(self):
        for text in ("11111111-2222-3333-4444-555555555555", "/subscriptions/private",
                     "Bearer secret", "-----BEGIN RSA PRIVATE KEY-----", "AccountKey=secret",
                     "ghp_" + "a" * 30, '"client_secret": "value"',
                     "aks-systempool-12345678-vmss000000", "https://private.example",
                     '<image href="http://www.w3.org/2000/svg"/>'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                release_sample.scan(text)
        release_sample.scan('<svg xmlns="http://www.w3.org/2000/svg"><title>Static schematic</title></svg>')

    def test_workflow_requires_all_offline_gates_before_draft_and_uses_only_pinned_actions(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text()
        offline = (ROOT / ".github/workflows/offline-tests.yml").read_text()
        live = (ROOT / ".github/workflows/live-e2e.yml").read_text()
        model_eval = (ROOT / ".github/workflows/model-eval.yml").read_text()
        self.assertIn("uses: ./.github/workflows/offline-tests.yml", workflow)
        self.assertIn("  workflow_dispatch:", offline)
        self.assertIn("needs: [validate-tag, offline]", workflow)
        self.assertIn("--verify-tag --draft --prerelease --latest=false", workflow)
        for asset in ("sample-dashboard.zip", "dashboard.html", "verification-matrix.md", "SHA256SUMS"):
            self.assertIn(f'"$RUNNER_TEMP/sample-release/{asset}"', workflow)
        self.assertIn("^refs/tags/v[0-9]+", workflow)
        self.assertNotIn("secrets: inherit", workflow)
        self.assertNotIn("results/", workflow)
        for action in ("checkout", "setup-python"):
            self.assertRegex(workflow, rf"uses: actions/{action}@[0-9a-f]{{40}}")
            self.assertRegex(offline, rf"uses: actions/{action}@[0-9a-f]{{40}}")
        for action in ("anthony-c-martin/setup-bicep", "koki-develop/setup-shellcheck"):
            self.assertRegex(offline, rf"uses: {re.escape(action)}@[0-9a-f]{{40}}")
        self.assertIn("azure-cli==2.80.0", live)
        self.assertIn('[[ "$cli_version" == 2.80.0 ]]', live)
        self.assertIn("version: 0.45.6", live)
        self.assertIn("group: live-e2e-fixed-egress", live)
        self.assertIn("labels: kata-live-egress", live)
        self.assertIn("LIVE_E2E_API_SERVER_AUTHORIZED_IP_RANGES", live)
        self.assertNotIn("LAB_ALLOW_UNRESTRICTED_API_SERVER", live)
        self.assertIn("aks get-versions --location \"$AZURE_LOCATION\"", live)
        self.assertIn(">= [1,34]", live)
        self.assertNotIn("kubernetesVersion=1.31.0", live)
        for assertion in ("apiServerAccessConfigured", "budgetAmountNonnegative", "budgetEmailRequired",
                          "foundryEnabledValid", "foundryLocalAuthValid", "foundrySkuAllowed",
                          "foundryCapacityRange"):
            self.assertIn(f"expect_assert_failure {assertion}", live)
        self.assertIn("steps.azd_environment.outcome == 'success'", live)
        self.assertIn("  workflow_call:", live)
        for opt_in in ("include_isolation_boundaries", "include_safe_recovery",
                       "include_node_recovery", "include_performance_study", "include_model_eval"):
            self.assertIn(opt_in, live)
        self.assertIn("live-azure-node-recovery", live)
        self.assertIn("live-model-evaluation", live)
        self.assertIn("uses: ./.github/workflows/live-e2e.yml", model_eval)
        self.assertIn("include_model_eval: true", model_eval)
        self.assertIn("LAB_LLM_API_KEY: ${{ secrets.LAB_LLM_API_KEY }}", live)
        for gate in ("test_*.py", "scripts/ps1/test-offline.ps1", "scripts/bash/test-offline.sh",
                     "bicep build infra/main.bicep", "$LASTEXITCODE", "PSScriptAnalyzer -RequiredVersion 1.24.0",
                     "version: 0.45.6", "version: v0.10.0"):
            self.assertIn(gate, offline)
        main_bicep = (ROOT / "infra/main.bicep").read_text()
        self.assertIn("assert apiServerAccessConfigured", main_bicep)
        self.assertIn("assert budgetEmailRequired", main_bicep)
        self.assertIn("assert foundryEnabledValid", main_bicep)
        self.assertIn("module foundry './foundry.bicep' = if (deployFoundry)", main_bicep)
        self.assertIn("assert foundryCapacityRange", main_bicep)
        self.assertIn("var deployFoundry = toLower(foundryEnabled) == 'true'", main_bicep)
        foundry_bicep = (ROOT / "infra/foundry.bicep").read_text()
        self.assertIn("kind: 'AIServices'", foundry_bicep)
        self.assertIn("Microsoft.CognitiveServices/accounts/projects@2025-06-01", foundry_bicep)
        self.assertIn("Microsoft.CognitiveServices/accounts/deployments@2024-10-01", foundry_bicep)
        self.assertNotIn("listKeys(", foundry_bicep)
        bash_provision = (ROOT / "scripts/bash/lab.sh").read_text()
        powershell_provision = (ROOT / "scripts/ps1/lab.ps1").read_text()
        self.assertIn("demo/foundry_preflight.py", bash_provision)
        self.assertIn("demo/foundry_preflight.py", powershell_provision)
        self.assertLess(bash_provision.index("demo/foundry_preflight.py"),
                        bash_provision.index("approve 'Register subscription preview/provider"))
        self.assertLess(powershell_provision.index("demo/foundry_preflight.py"),
                        powershell_provision.index("$PSCmdlet.ShouldProcess($config.ResourceGroup"))
        self.assertIn('"assertions": true', (ROOT / "bicepconfig.json").read_text())
        dependabot = (ROOT / ".github/dependabot.yml").read_text()
        self.assertIn("package-ecosystem: docker", dependabot)
        self.assertIn("directory: /manifests", dependabot)
        release_docs = (ROOT / "docs/releases.md").read_text(encoding="utf-8")
        self.assertIn("Ordinary Dependabot PRs trigger", release_docs)
        self.assertIn("--draft --prerelease --latest=false", release_docs)
        for obsolete in ("demo/update_image_pins.py", "tests/test_image_pins.py", "image-updates.yml"):
            self.assertNotIn(obsolete, release_docs)


if __name__ == "__main__":
    unittest.main()
