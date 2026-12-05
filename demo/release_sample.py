"""Build an allowlisted, synthetic-only release bundle; never consume lab results."""
import argparse
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
# Reviewed synthetic inputs. A fixture edit requires explicit release-data review.
INPUT_HASHES = {
    "fixtures.json": "ec4ecd04c05754892cb265c630e5dc6b9dedea08e7cbb693e618a2d42ba97768",
    "expected.json": "4b79c8f61073f28c8f8373668f3fd88df623440542093575d307c93d2432e0f3",
}
PAYLOAD_NAMES = {"dashboard.html", "sample-data.json", "verification-matrix.md", "README.txt"}
SCHEMATIC_HASH = "bffbdb0bb599dab5ab42294eb7da46f92d1be5ce6ad812b56866861afa298c51"
MATRIX = """# Verification matrix — OFFLINE SYNTHETIC SAMPLE

No Azure operation or live cluster verification was performed by this release.
The dashboard illustrates deterministic tools on reviewed synthetic fixtures.
It is not a benchmark, a security certification, or evidence of VM isolation.

| Area | Evidence / gate | Verification class |
| --- | --- | --- |
| Five Python workloads | Recomputed and compared with demo/expected.json | OFFLINE, synthetic |
| Python unit tests | Required Windows + Linux release workflow gates | OFFLINE, CI gate |
| PowerShell harness | Required Windows test-offline.ps1 mock suite | OFFLINE, CI gate |
| Bash harness | Required Linux test-offline.sh mock suite | OFFLINE, CI gate |
| Bicep | Required compile-only gate; no deployment | OFFLINE, static gate |
| Architecture schematic | Reviewed repository static SVG, inlined for illustration; not an observed deployment | REFERENCE ONLY / UNVERIFIED LIVE |
| paired-benchmark report and dashboard | Recorded offline mock tests; required Python CI gate; no live timing samples | OFFLINE-VALIDATED (NOT LIVE) |
| failure-recovery report and dashboard | Recorded offline timeout, OOM, pod/node replacement and recovery mocks; required Python CI gate | OFFLINE-VALIDATED (NOT LIVE) |
| AgentLoop correctness / model refusal / containment | Recorded deterministic stub and local mock-provider tests evaluate these separately; required Python CI gate | OFFLINE-VALIDATED (NOT LIVE) |
| Real-model AgentLoop | No LAB_LLM_ENDPOINT or LAB_LLM_API_KEY configured in the recorded release context; no real-model run | BLOCKED / UNVERIFIED |
| Cleanup ownership snapshot and managed node resource group | Recorded offline ownership, recovery and absence-check mocks; required Python CI gate | OFFLINE-VALIDATED (NOT LIVE) |
| Cleanup live workflow | Never exercised by this release; no live deletion or managed-group absence evidence | REFERENCE ONLY / UNVERIFIED |
| Live AKS, node/image pulls, RBAC and quota | No live run attached | REFERENCE ONLY / UNVERIFIED |
| Kernel separation, blast radius, concurrency and memory | No live run attached | REFERENCE ONLY / UNVERIFIED |
| Cold/template performance and fresh-pool comparison | No measurements attached | REFERENCE ONLY / UNVERIFIED |

Generating assets locally does not run or certify the CI gates.
Only a successful release workflow run establishes those offline CI checks.
OFFLINE-VALIDATED refers only to recorded mock/test validation, never live evidence.
Asset or report presence does not automatically mean PASS.
The bundle contains no paired-benchmark, failure-recovery or real-model live reports.
Consult the repository's live workflow separately; it is never run by this release.
"""
README = """OFFLINE SYNTHETIC SAMPLE — NOT LIVE AKS EVIDENCE

Open dashboard.html locally; it is standalone and has no scripts or network dependencies.
Read verification-matrix.md before interpreting any displayed results.
sample-data.json contains only recomputed synthetic scenario reports.
SHA256SUMS verifies the four payload files and the separately published zip.
No results directory, lab state, credentials, downloaded source or environment is bundled.
"""


def module(name):
    spec = importlib.util.spec_from_file_location(f"release_{name}", ROOT / "demo" / f"{name}.py")
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


def reviewed_input(name):
    raw = (ROOT / "demo" / name).read_bytes()
    # Git's Windows checkout can normalize line endings.
    canonical = raw.replace(b"\r\n", b"\n")
    if hashlib.sha256(canonical).hexdigest() != INPUT_HASHES[name]:
        raise ValueError(f"Unreviewed synthetic input: {name}; review before updating its hash")
    return json.loads(canonical)


def scan(text):
    # An XML namespace identifier is not a network fetch. Exempt only this
    # exact declaration, never the same URI in href/src or arbitrary text.
    text = text.replace('xmlns="http://www.w3.org/2000/svg"', "")
    text = text.replace("xmlns='http://www.w3.org/2000/svg'", "")
    forbidden = (
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        r"/subscriptions/", r"/resourcegroups/", r"/providers/microsoft\.",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"\bBearer\s+\S+",
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})",
        r"\bAccountKey\s*=", r"\bSharedAccessSignature\s*=",
        r"\b(?:client_secret|access_token|refresh_token)\s*[\"']?\s*[:=]",
        r"\baks-[a-z0-9-]+-(?:vmss|[0-9]{8})", r"\bhttps?://(?!example\.invalid)",
    )
    if any(re.search(pattern, text, re.IGNORECASE) for pattern in forbidden):
        raise ValueError("Potential credential, cloud identifier or network URL in release data")


def reviewed_schematic():
    raw = (ROOT / "docs" / "architecture.svg").read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != SCHEMATIC_HASH:
        raise ValueError("Unreviewed static architecture schematic; review before updating its hash")
    text = raw.decode("utf-8")
    scan(text)
    return text


def payload():
    fixtures, expected = reviewed_input("fixtures.json"), reviewed_input("expected.json")
    scenarios, checker, dashboard = module("scenarios"), module("check_expected"), module("dashboard")
    reports = {}
    with tempfile.TemporaryDirectory(prefix="kata-release-synthetic-") as temporary:
        root = Path(temporary)
        schematic = reviewed_schematic()
        (root / "docs").mkdir()
        (root / "docs" / "architecture.svg").write_text(schematic, encoding="utf-8")
        result_dir = root / "results" / "scenarios-synthetic"
        result_dir.mkdir(parents=True)
        for name, data in fixtures.items():
            # Call the deterministic tool directly: CLI report envelopes include the
            # local machine hostname/kernel, which must never enter a release.
            report = {"scenario": name, "execution": "deterministic-tool",
                      "session": "synthetic-offline", "kernel": "unverified",
                      "result": scenarios.SCENARIOS[name](data)}
            if checker.mismatches(expected[name], report):
                raise ValueError(f"Synthetic golden-result mismatch: {name}")
            reports[name] = report
            (result_dir / f"{name}.json").write_text(json.dumps(report), encoding="utf-8")
        page = dashboard.build(dashboard.load_data(root))
    replacements = {
        "Kata v2 lab dashboard": "Kata v2 OFFLINE SYNTHETIC SAMPLE",
        "No local lab state found": "Synthetic fixture preview — no Azure or node identifiers",
        "Deterministic Python tools on synthetic fixtures, executed in a fresh Kata v2 pod each. No LLM, no live integrations.":
            "Deterministic Python tools executed locally on synthetic fixtures. No pods, Azure, LLM or live integrations.",
        "Public preview feature. Results come from one disposable node and are not a production claim. Generated by demo/dashboard.py from local files.":
            "OFFLINE SYNTHETIC SAMPLE. Live AKS and isolation are UNVERIFIED. Generated by demo/dashboard.py from an isolated synthetic root.",
    }
    for before, after in replacements.items():
        if before not in page:
            raise ValueError("Dashboard captions changed; review synthetic release labeling")
        page = page.replace(before, after)
    banner = '<aside role="note"><h2>OFFLINE SYNTHETIC SAMPLE — NOT LIVE EVIDENCE</h2><p>Workload reports were recomputed locally and match golden results. All AKS, isolation and performance claims are UNVERIFIED. See verification-matrix.md.</p></aside>'
    page = page.replace("<main>", "<main>" + banner, 1)
    architecture_heading = "<section><h2>Architecture</h2>"
    if architecture_heading not in page:
        raise ValueError("Dashboard architecture section changed; review static reference labeling")
    page = page.replace(
        architecture_heading,
        architecture_heading + '<p class="meta">Static reference schematic — illustrative design only. No live deployment or isolation verification was performed by this release.</p>',
        1,
    )
    if "<script" in page.lower() or re.search(r"(?:src|href)\s*=\s*[\"']https?://", page, re.I):
        raise ValueError("Dashboard is not standalone")
    files = {
        "dashboard.html": page,
        "sample-data.json": json.dumps({"classification": "OFFLINE SYNTHETIC SAMPLE", "reports": reports}, indent=2) + "\n",
        "verification-matrix.md": MATRIX,
        "README.txt": README,
    }
    for text in files.values():
        scan(text)
    return {name: text.encode("utf-8") for name, text in files.items()}


def generate(output):
    output = Path(output).resolve()
    if output == ROOT or ROOT in output.parents or output.exists():
        raise ValueError("Output must be a new path outside the repository")
    files = payload()
    checksums = "".join(f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in sorted(files))
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            archive.writestr(name, files[name])
        # Avoid a circular checksum: the archive's sums cover its payload only.
        archive.writestr("SHA256SUMS", checksums)
    files["sample-dashboard.zip"] = stream.getvalue()
    checksums += f"{hashlib.sha256(files['sample-dashboard.zip']).hexdigest()}  sample-dashboard.zip\n"
    files["SHA256SUMS"] = checksums.encode("utf-8")
    output.mkdir(parents=True, exist_ok=False)
    for name, content in files.items():
        (output / name).write_bytes(content)
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        output = generate(args.output)
    except ValueError as error:
        parser.error(str(error))
    print(f"Synthetic-only assets validated: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
