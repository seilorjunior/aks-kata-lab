"""Compare a scenario or demo report with demo/expected.json.

Objects in the expected file must be present in the report with equal values
(the report may contain additional keys). Arrays must match in length and order.
Usage: check_expected.py EXPECTED_JSON NAME REPORT_JSON
"""
import json
import sys
from pathlib import Path


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def mismatches(expected, actual, path="$"):
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [f"{path}: expected an object"]
        found = []
        for key, value in expected.items():
            if key not in actual:
                found.append(f"{path}.{key}: missing")
            else:
                found.extend(mismatches(value, actual[key], f"{path}.{key}"))
        return found
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            return [f"{path}: expected {len(expected)} item(s)"]
        found = []
        for index, (want, got) in enumerate(zip(expected, actual)):
            found.extend(mismatches(want, got, f"{path}[{index}]"))
        return found
    if expected is None or isinstance(expected, (bool, str)):
        same = type(expected) is type(actual) and expected == actual
    else:
        same = _is_number(actual) and float(expected) == float(actual)
    return [] if same else [f"{path}: expected {expected!r} but found {actual!r}"]


def main(argv):
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    expected_file, name, report_file = argv[1:]
    expected = json.loads(Path(expected_file).read_text(encoding="utf-8"))
    if name not in expected:
        print(f"FAIL {name}: no expected result is defined", file=sys.stderr)
        return 1
    report = json.loads(Path(report_file).read_text(encoding="utf-8"))
    found = mismatches(expected[name], report)
    if found:
        print(f"FAIL {name}")
        for line in found:
            print(f"  {line}")
        return 1
    print(f"PASS {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
