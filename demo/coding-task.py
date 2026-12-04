"""A deterministic agent-style tool task; no model, API key, or network needed."""

import json
import os
import platform
import subprocess
import sys
from pathlib import Path


def main():
    workspace = Path(sys.argv[1] if len(sys.argv) > 1 else "/workspace")
    workspace.mkdir(parents=True, exist_ok=True)
    source = workspace / "calculator.py"
    tests = workspace / "test_calculator.py"
    source.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    tests.write_text(
        "import unittest\n"
        "from calculator import add\n\n"
        "class CalculatorTests(unittest.TestCase):\n"
        "    def test_positive(self):\n"
        "        self.assertEqual(add(2, 3), 5)\n"
        "    def test_negative(self):\n"
        "        self.assertEqual(add(-2, -3), -5)\n",
        encoding="utf-8",
    )
    command = [sys.executable, "-B", "-m", "unittest", "-v"]
    before = subprocess.run(command, cwd=workspace, capture_output=True, text=True)
    print(before.stdout + before.stderr, flush=True)
    if before.returncode != 1 or "FAILED (failures=2)" not in before.stderr:
        raise RuntimeError("The initial test run did not show the two expected failures.")

    source.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    after = subprocess.run(command, cwd=workspace, capture_output=True, text=True)
    print(after.stdout + after.stderr, flush=True)
    if after.returncode != 0:
        raise RuntimeError("The repaired code failed its tests.")

    report = {
        "task": "repair calculator.add",
        "session": os.environ.get("HOSTNAME", platform.node()),
        "kernel": platform.release(),
        "before_exit_code": before.returncode,
        "after_exit_code": after.returncode,
        "tests": 2,
    }
    (workspace / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
