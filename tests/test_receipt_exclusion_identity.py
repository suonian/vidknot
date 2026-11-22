"""The receipt names the test that was excluded from the run. That name
has to be checkable: it must be a test that exists, it must be one that
reads the receipt, and the count must match the number of names.

A receipt that names a test which does not exist, names a test that
actually ran and passed, or lists more names than it counts, describes a
run in a way no reader can check. The badge's word "passed" rests on
that receipt, so a name nobody can verify is a name nobody can trust.
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RECEIPT_PATH = ROOT / "tests" / "suite_run_receipt.json"

NODE_ID_RE = re.compile(r"^(?P<file>.+?)::(?P<name>.+)$")

# A test that reads the receipt is a test whose verdict depends on the
# receipt existing, so it is the only kind of test that may be excluded
# from the run the receipt describes.
RECEIPT_READING_MARKERS = ("_receipt(", "RECEIPT_PATH", "suite_run_receipt.json")


def _collected_node_ids() -> list[str]:
    """Every test node id this tree collects, as pytest spells them."""
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise AssertionError(
            "collection failed:\n%s\n%s" % (proc.stdout[-4000:], proc.stderr[-4000:])
        )
    node_ids = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if "::" in line and not line.startswith(("<", "=", "-")):
            node_ids.append(line)
    return node_ids


def _module_for(relative_path: str):
    """Import the module a node id's file names, without running pytest."""
    path = ROOT / relative_path
    spec = importlib.util.spec_from_file_location(
        "ef_probe_" + re.sub(r"\W+", "_", relative_path), path
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def reads_receipt(node_id: str) -> bool:
    """Whether the test a node id names reads the receipt.

    The check is on the test's own source, not on its file: one file
    holds both the test that reads the receipt and the tests that do
    not, so file-level scope would pass every test in it.
    """
    match = NODE_ID_RE.match(node_id)
    if match is None:
        return False
    try:
        module = _module_for(match.group("file"))
    except Exception:
        return False
    function = getattr(module, match.group("name"), None)
    if function is None:
        return False
    try:
        source = inspect.getsource(function)
    except (OSError, TypeError):
        return False
    return any(marker in source for marker in RECEIPT_READING_MARKERS)


def deselected_identity_violations(receipt: dict, collected_ids: list[str]) -> list[str]:
    """Every way the receipt's excluded-test list fails to be checkable.

    Returns an empty list when the list is exactly the set of tests that
    were excluded, each of which exists and reads the receipt, and the
    count agrees with the number of names.
    """
    violations: list[str] = []

    deselected = receipt.get("deselected")
    names = receipt.get("deselected_tests")
    if not isinstance(deselected, int):
        violations.append("the receipt records no integer deselected count")
        return violations
    if not isinstance(names, list):
        violations.append("the receipt records no list of deselected tests")
        return violations

    if len(names) != deselected:
        violations.append(
            "the receipt deselected %d tests but names %d" % (deselected, len(names))
        )

    if deselected and not receipt.get("deselected_reason"):
        violations.append("the receipt deselected tests but gives no reason why")

    for name in names:
        if not isinstance(name, str):
            violations.append("the receipt names a deselected test that is not a name")
            continue
        if name not in collected_ids:
            violations.append(
                "the receipt names a deselected test that this tree does not collect: %s" % name
            )
            continue
        if not reads_receipt(name):
            violations.append(
                "the receipt names a deselected test that does not read the receipt: %s" % name
            )

    return violations


def _recorded_receipt() -> dict:
    assert RECEIPT_PATH.exists(), "no run receipt is recorded"
    return json.loads(RECEIPT_PATH.read_text(encoding="utf-8"))


def test_the_recorded_receipt_names_only_tests_that_were_excluded() -> None:
    """The receipt's own list has to survive the identity check."""
    receipt = _recorded_receipt()
    violations = deselected_identity_violations(receipt, _collected_node_ids())
    assert not violations, "the recorded run's exclusion list is not checkable:\n" + "\n".join(
        violations
    )


def test_a_name_that_does_not_exist_is_caught() -> None:
    """A name no tree collects is a name nobody can check."""
    receipt = {
        "deselected": 1,
        "deselected_tests": ["tests/test_repo_readme_badge.py::test_that_does_not_exist"],
        "deselected_reason": "because",
    }
    violations = deselected_identity_violations(receipt, _collected_node_ids())
    assert any("does not collect" in violation for violation in violations), violations


def test_a_name_that_did_not_read_the_receipt_is_caught() -> None:
    """A test that ran and passed cannot be the one that was excluded."""
    receipt = {
        "deselected": 1,
        "deselected_tests": [
            "tests/test_repo_readme_badge.py::test_the_badge_number_matches_the_collected_count"
        ],
        "deselected_reason": "because",
    }
    violations = deselected_identity_violations(receipt, _collected_node_ids())
    assert any("does not read the receipt" in violation for violation in violations), violations


def test_more_names_than_the_count_is_caught() -> None:
    """One excluded test cannot be three names."""
    receipt = {
        "deselected": 1,
        "deselected_tests": [
            "tests/test_repo_readme_badge.py::test_the_badge_word_passed_is_backed_by_a_run_of_this_tree",
            "tests/test_repo_readme_badge.py::test_a",
            "tests/test_repo_readme_badge.py::test_b",
        ],
        "deselected_reason": "because",
    }
    violations = deselected_identity_violations(receipt, _collected_node_ids())
    assert any("names 3" in violation for violation in violations), violations


def test_a_missing_reason_is_caught() -> None:
    """Excluding a test needs a stated reason."""
    receipt = {
        "deselected": 1,
        "deselected_tests": [
            "tests/test_repo_readme_badge.py::test_the_badge_word_passed_is_backed_by_a_run_of_this_tree"
        ],
    }
    violations = deselected_identity_violations(receipt, _collected_node_ids())
    assert any("no reason" in violation for violation in violations), violations


def test_the_check_is_not_constantly_green() -> None:
    """The negative control: a well formed list must pass.

    Without this, a checker that always returned nothing would satisfy
    every case above.
    """
    receipt = {
        "deselected": 1,
        "deselected_tests": [
            "tests/test_repo_readme_badge.py::test_the_badge_word_passed_is_backed_by_a_run_of_this_tree"
        ],
        "deselected_reason": "this test reads the receipt",
    }
    violations = deselected_identity_violations(receipt, _collected_node_ids())
    assert not violations, violations
