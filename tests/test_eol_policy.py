"""The receipt's bytes must not depend on the reader's checkout settings.

A digest is supposed to describe a tree. When the tree says nothing about
how its text files are checked out, that is not what happens: a reader
with core.autocrlf=true gets CRLF bytes from the same tree, and every
digest of it moves. The receipt then states two digests that are equal
on the machine that measured them and unequal everywhere else, and the
equality reads as a claim about the tree when it is a claim about the
reader.

The fix has two halves. The tree declares the policy, and the receipt
records the declaration it measured under, so the equality between the
two digest columns can be checked rather than asserted. The declaration
lives in the tree, which means the receipt's claim is checkable by
anyone holding the tree, the same way the commit is.

These tests are mutation proofs. The check has to go red on a receipt
whose declaration is missing or wrong, because a check that only ever
confirms a declared receipt would let the next reader through the same
gap, and the gap is invisible: every number stays a well-formed number.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from record_suite_run import (  # noqa: E402
    core_autocrlf,
    declared_eol_policy,
    eol_policy_violations,
)

# The line a checkout is pinned to when the tree declares one. Any
# declaration that pins the ending is accepted; what is checked is that
# one exists and that the receipt agrees with it.
DECLARED = "* text=auto eol=lf"


def test_the_tree_declares_a_line_ending_policy() -> None:
    """The tree must say how its text files are checked out.

    Without a declaration the bytes a reader measures are the reader's
    bytes, not the tree's, and nothing downstream can tell the two
    apart because every digest is still a well-formed digest.
    """
    policy = declared_eol_policy(ROOT)
    assert policy, (
        "the repository declares no line-ending policy, so a reader who "
        "clones with core.autocrlf=true gets different bytes from the same tree"
    )
    assert "eol=" in policy, (
        "the declared policy %r does not pin the line ending" % policy
    )


def test_a_receipt_that_records_the_declared_policy_is_clean() -> None:
    """The clean baseline: the receipt agrees with the tree."""
    receipt = {"eol_policy": declared_eol_policy(ROOT)}
    assert not eol_policy_violations(receipt, ROOT), (
        "the clean baseline must be clean to start from"
    )


def test_a_receipt_with_no_declared_policy_is_caught() -> None:
    """Mutation proof: a receipt that declares no policy must go red.

    This is the receipt shape every run before the declaration existed
    produced, and it is the one that reads as verified on the measuring
    machine and as wrong everywhere else.
    """
    receipt = {"eol_policy": None}
    violations = eol_policy_violations(receipt, ROOT)
    assert any("does not declare" in v for v in violations), (
        "a receipt with no declared policy did not turn the check red; "
        "violations were: %s" % violations
    )


def test_a_receipt_with_an_empty_declared_policy_is_caught() -> None:
    """Mutation proof: an empty string is not a declaration."""
    receipt = {"eol_policy": ""}
    violations = eol_policy_violations(receipt, ROOT)
    assert any("does not declare" in v for v in violations), (
        "a receipt with an empty declared policy did not turn the check red; "
        "violations were: %s" % violations
    )


def test_a_receipt_that_records_a_different_policy_is_caught() -> None:
    """Mutation proof: a receipt that disagrees with the tree must go red.

    A receipt whose recorded policy is not the tree's policy describes a
    measurement taken under some other rule, and the reader cannot tell
    which from the receipt alone.
    """
    receipt = {"eol_policy": "* text=auto eol=crlf"}
    violations = eol_policy_violations(receipt, ROOT)
    assert any("but the tree declares" in v for v in violations), (
        "a receipt whose recorded policy differs from the tree's did not turn "
        "the check red; violations were: %s" % violations
    )


def test_a_tree_that_declares_no_policy_is_caught() -> None:
    """Mutation proof: the tree losing its declaration must go red.

    The check compares two things the reader can both see, the receipt's
    recorded policy and the tree's declared one. If the tree stops
    declaring, the receipt is suddenly measuring bytes that depend on
    the reader's settings, and the check has to notice that it lost its
    other half.
    """
    tree = ROOT / "tests" / "fixtures" / "agent_reliability"
    assert tree.is_dir(), "the published fixture directory must exist"

    # A tree with no declaration is built in a scratch directory, because
    # this repository does declare one and the check reads the tree it is
    # given rather than a global.
    scratch = ROOT / "tests" / "fixtures" / "agent_reliability" / "tmp_no_eol_check"
    scratch.mkdir(parents=True, exist_ok=True)
    try:
        violations = eol_policy_violations(
            {"eol_policy": DECLARED}, scratch
        )
        assert any("declares no line-ending policy" in v for v in violations), (
            "a tree that declares no policy did not turn the check red; "
            "violations were: %s" % violations
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def test_the_autocrlf_setting_is_read_from_the_machine() -> None:
    """The reader's setting is recorded, so the reader can be compared.

    It is a reading of the machine rather than a property of the tree,
    which is exactly why it belongs in the receipt: it is the one input
    that silently rewrites bytes between the tree and the working tree
    when the tree declares nothing.
    """
    value = core_autocrlf(ROOT)
    proc = subprocess.run(
        ["git", "-C", str(ROOT), "config", "--get", "core.autocrlf"],
        capture_output=True,
        text=True,
    )
    expected = proc.stdout.strip() if proc.returncode == 0 else None
    assert value == (expected or None), (
        "the recorded autocrlf setting is %r but git reports %r" % (value, expected)
    )


def test_a_readme_claim_about_the_checkout_is_backed_by_the_declaration() -> None:
    """The declaration must be the one that is actually in force.

    A policy that says eol=lf but is not the file git reads is not a
    policy. This check reads the declaration the way git reads it, so a
    file that exists but is not the one git consults cannot pass.
    """
    proc = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--eol", "tests/digest_scope.json"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, "git ls-files --eol must succeed"
    output = proc.stdout.strip()
    assert output, "git reported no line-ending information for a tracked file"
    assert "attr/" in output, (
        "the tree declares no attributes for a tracked file, so its line "
        "endings depend on the reader's settings; git said: %s" % output
    )
    assert "eol=lf" in output, (
        "the attribute in force does not pin the line ending to LF; "
        "git said: %s" % output
    )
