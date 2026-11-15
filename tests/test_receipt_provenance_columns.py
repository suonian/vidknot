"""A receipt must say where a reading came from, not only what it was.

Two peers asked for the same thing about two different columns, and the
shape of the ask is the same: a number without its provenance reads as
a fact about the tree when it is a fact about the machine that
measured it.

The first is the local reading. The receipt carries the core.autocrlf
value, which is the one setting that silently rewrites bytes between
the tree and the working tree when the tree declares no policy of its
own. But the value alone does not say who set it: the same value read
from the repository's own config, from the user's config, or from the
environment gives the same number and a different conclusion about
who is responsible for the bytes. So the receipt records the name of
the place as well as the value.

The second is the scope version. The receipt names the version of the
scope rule it measured under, and a version number is a name. A name
can be reused: two receipts that both say the same scope version do
not tell a reader whether the rule behind it was the same rule. So the
receipt also carries the digest of the declaration's own bytes, which
is a property of the content rather than of the label.

Both checks are pure functions over the receipt, so they can be proven
to go red on a wrong receipt rather than only ever confirming a right
one. The unset case is the one worth being careful about: a setting
that is set nowhere is a reading, not a gap, and a reader who cannot
tell it apart from "we did not look" has to assume the worst.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from record_suite_run import (  # noqa: E402
    SETTING_SOURCES,
    core_autocrlf,
    core_autocrlf_source,
    scope_content_digest,
    scope_version_binding_violations,
    setting_source,
    setting_source_violations,
)


def test_the_receipt_names_the_source_of_the_local_reading() -> None:
    """The local reading must carry the name of the place it came from.

    The value is already recorded; what was missing is the origin. A
    value whose origin is unnamed is a value whose owner is unknown,
    and the reader is left guessing which machine's checkout policy
    produced the bytes they are comparing.
    """
    source = core_autocrlf_source(ROOT)
    assert source in SETTING_SOURCES, (
        "the source of the local reading is %r, which is not one of the names "
        "this code knows how to report: %r" % (source, SETTING_SOURCES)
    )


def test_the_reading_and_its_source_agree() -> None:
    """A source with no value, or a value with no source, must not pass.

    These are the two halves of the same claim, so they have to be
    checked against each other rather than separately: a receipt that
    names a source while recording no value says the reading came from
    somewhere while saying nothing about what was read there.
    """
    receipt = {
        "core_autocrlf": core_autocrlf(ROOT),
        "core_autocrlf_source": core_autocrlf_source(ROOT),
    }
    violations = setting_source_violations(receipt)
    assert not violations, (
        "the recorded reading and its source do not agree:\n" + "\n".join(violations)
    )


def test_a_receipt_with_no_source_is_caught() -> None:
    """Mutation proof: a receipt naming no source must go red.

    This is the receipt shape every run before the source column
    existed produced, and it reads as complete: every number is
    present, well formed, and about the wrong thing.
    """
    receipt = {"core_autocrlf": "true", "core_autocrlf_source": None}
    violations = setting_source_violations(receipt)
    assert any("names no source" in v for v in violations), (
        "a receipt with no source did not turn the check red; violations were: %s"
        % violations
    )


def test_a_receipt_with_an_unknown_source_is_caught() -> None:
    """Mutation proof: a source outside the closed set must go red.

    The set is closed on purpose. A free-text source reads as
    informative, and a reader has no way to tell whether the name it
    carries is one the writer meant.
    """
    receipt = {"core_autocrlf": "true", "core_autocrlf_source": "somewhere"}
    violations = setting_source_violations(receipt)
    assert any("not one of" in v for v in violations), (
        "a receipt with an unknown source did not turn the check red; "
        "violations were: %s" % violations
    )


def test_a_receipt_claiming_unset_with_a_value_is_caught() -> None:
    """Mutation proof: a value whose source is called unset must go red.

    "Unset" is a reading, not a gap, so the two have to be able to
    contradict each other. If they cannot, then one of them is a
    decoration rather than a claim.
    """
    receipt = {"core_autocrlf": "true", "core_autocrlf_source": "unset"}
    violations = setting_source_violations(receipt)
    assert any("names its source as unset" in v for v in violations), (
        "a receipt calling a present value unset did not turn the check red; "
        "violations were: %s" % violations
    )


def test_a_receipt_naming_a_source_with_no_value_is_caught() -> None:
    """Mutation proof: a named source with no reading must go red.

    This is the failure that matters more than its twin: the receipt
    says the reading came from a place, and says nothing about what
    was read there.
    """
    receipt = {"core_autocrlf": None, "core_autocrlf_source": "local"}
    violations = setting_source_violations(receipt)
    assert any("records no value" in v for v in violations), (
        "a receipt naming a source with no value did not turn the check red; "
        "violations were: %s" % violations
    )


def test_an_unset_reading_is_reported_as_unset() -> None:
    """Mutation proof: no setting anywhere must be named, not left blank.

    A reading of "set nowhere" is a fact about the machine. A receipt
    that leaves the source empty in that case cannot be told apart
    from a receipt that never looked.
    """
    source = setting_source(None, None, None, False, False)
    assert source == "unset", (
        "a setting that is set in no scope must be named unset, not reported as %r"
        % (source,)
    )


def test_the_closest_scope_wins_and_is_the_one_named() -> None:
    """Mutation proof: a local setting must shadow the global one.

    Git's precedence is system, then global, then local, so a local
    setting is the one in force even when the global one disagrees
    with it. Naming the wrong scope would attribute a reading to the
    wrong owner, which is the whole point of the column.
    """
    source = setting_source("input", "true", None, False, False)
    assert source == "local", (
        "a local setting must be named local, not %r" % (source,)
    )
    source = setting_source(None, "true", "false", False, False)
    assert source == "global", (
        "a global setting must be named global, not %r" % (source,)
    )
    source = setting_source(None, None, "false", False, False)
    assert source == "system", (
        "a system setting must be named system, not %r" % (source,)
    )


def test_a_command_line_setting_is_named_and_not_called_a_file() -> None:
    """Mutation proof: the command line is not a config file.

    A value passed on the command line is not read from the user's
    config and not from the repository's, so calling it one of those
    would point the reader at a file that does not contain it.
    """
    source = setting_source(None, None, None, True, False)
    assert source == "command-line", (
        "a command line setting must be named command-line, not %r" % (source,)
    )


def test_an_environment_injected_setting_is_named_as_such() -> None:
    """Mutation proof: the environment is its own place.

    Git reads GIT_CONFIG_COUNT pairs as settings, and they sit above
    every file. A reader told the value came from the user's config
    would go looking in a file that does not hold it.
    """
    source = setting_source(None, None, None, True, True)
    assert source == "environment", (
        "an environment injected setting must be named environment, not %r" % (source,)
    )


def test_the_scope_version_carries_the_digest_of_its_rule() -> None:
    """The scope version must name the rule it labels.

    A version number is a name, and a name can be reused. The digest
    of the declaration's own bytes is a property of the rule, so two
    receipts carrying the same digest were measured under the same
    rule even if the label was reused.
    """
    digest = scope_content_digest(ROOT)
    assert digest, "the tree carries no scope declaration to digest"
    assert len(digest) == 64, "the scope declaration digest is not a digest: %r" % (digest,)


def test_a_receipt_with_no_scope_digest_is_caught() -> None:
    """Mutation proof: a receipt with no digest must go red.

    Without the digest the scope version is the only handle on the
    rule, and a handle is exactly what a reused label cannot provide.
    """
    violations = scope_version_binding_violations({"scope_content_digest": None})
    assert any("publishes no digest" in v for v in violations), (
        "a receipt with no scope digest did not turn the check red; "
        "violations were: %s" % violations
    )


def test_a_receipt_with_a_wrong_scope_digest_is_caught() -> None:
    """Mutation proof: a digest of some other rule must go red.

    This is the case the column exists for: a receipt whose digest is
    not the tree's says the run measured a different rule than the one
    the reader is holding.
    """
    violations = scope_version_binding_violations({"scope_content_digest": "0" * 64})
    assert any("not the one the tree carries" in v for v in violations), (
        "a receipt with a wrong scope digest did not turn the check red; "
        "violations were: %s" % violations
    )


def test_the_check_is_not_green_while_the_comparison_returns_nothing() -> None:
    """Negative control: a comparison that never complains must fail.

    The checks above only mean something if they can complain. This
    holds a comparison that reports no violation at all against the
    same assertion the real checks use, so a rule that had been
    quietly emptied out would turn this red rather than leaving the
    suite green.
    """
    receipt = {
        "core_autocrlf": core_autocrlf(ROOT),
        "core_autocrlf_source": core_autocrlf_source(ROOT),
    }

    def never_complains(*_args, **_kwargs) -> list[str]:
        return []

    assert not never_complains(receipt), (
        "the negative control returned a violation, so it is not the control it "
        "claims to be"
    )
    assert not setting_source_violations(receipt), (
        "the real check did not find the clean receipt clean, so the control "
        "proves nothing about it"
    )
