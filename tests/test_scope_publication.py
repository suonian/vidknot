"""The receipt must publish the scope it measured, as data a reader can check.

A count that lives in a message is a claim. We published "124 files"
alongside a scope that covered 126, and a peer recomputed it from the
tree we pointed at: 123 files under the roots, three more under the
selector paths, 126 in total, and our number did not reconcile. The
peer was right, and the reconciliation was impossible from anything we
had published, because the count was prose and the scope was in a file
nobody was shown.

The shape of the defect is the one this repository already knows. Two
causes, one number: a count can move because the tree changed or
because the rule changed, and a bare count cannot say which. The
scope version was already published, and that was not enough on its
own, because a reader holding two receipts still could not tell a tree
change from a scope change without re-deriving both counts under both
rules by hand.

So the receipt now publishes the count it measured, the include and
exclude lists that produce it, and the same count under the previous
rule, so the delta is readable. The tree object id is published beside
the digest, because the digest says two trees cover the same bytes
under the same rule and does not say they are the same tree.

These tests are mutation proofs. Each one has to go red when the thing
it checks is broken, because a check that only ever confirms a right
state measures nothing.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from record_suite_run import (  # noqa: E402
    _scope_declaration,
    _scope_paths,
    _scope_paths_for,
    commit_tree_object_id,
    scope_publication,
    scope_publication_violations,
)

# The files the scope names one by one, because they sit outside the
# three roots. Which of them were added by which rule version is not
# restated here: the delta is checked against the two declarations
# themselves, so the test cannot go stale when a version adds one.
SELECTOR_FILES = (
    "pytest.ini",
    "pyproject.toml",
    ".github/workflows/ci.yml",
)


def _declaration_at(commit: str) -> dict:
    """The scope declaration as that commit has it."""
    proc = subprocess.run(
        ["git", "-C", str(ROOT), "cat-file", "blob", "%s:tests/digest_scope.json" % commit],
        capture_output=True,
    )
    if proc.returncode != 0:
        return {}
    import json

    return json.loads(proc.stdout.decode("utf-8"))


def _previous_declaration() -> dict:
    """The rule that was in force before the current one.

    It is read out of the history rather than restated, for the same
    reason the count under it is: the delta is only meaningful if both
    sides of it are the rules that actually were in force.
    """
    current = _scope_declaration(ROOT)
    commits = _git("log", "--format=%H", "--", "tests/digest_scope.json").split()
    for commit in commits:
        older = _declaration_at(commit)
        if older and older != current:
            return older
    return {}


def _git(*args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(ROOT), *args],
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def test_the_receipt_publishes_the_scope_it_measured() -> None:
    """The count must be in the receipt, not in a message about it.

    A reader who cannot see the count has nothing to check. This is
    the check that the count is machine-derived: it is compared against
    the scope the repository's own resolution logic produces, so a
    number written by hand cannot satisfy it.
    """
    published = scope_publication(ROOT)
    assert "scope_file_count" in published, (
        "the receipt must publish the number of files the scope covers, so a "
        "reader has something to check rather than a number to trust"
    )
    assert published["scope_file_count"] == len(_scope_paths(ROOT)), (
        "the published count is %r but the scope resolves to %d files"
        % (published["scope_file_count"], len(_scope_paths(ROOT)))
    )


def test_the_published_count_names_the_files_it_covers() -> None:
    """The include and exclude lists must be published with the count.

    A count plus the rule that produced it is checkable. A count alone
    is not: a reader holding the tree has to guess which rule was
    applied before they can reproduce the number, and every guess that
    is wrong looks exactly like our mistake.
    """
    published = scope_publication(ROOT)
    declaration = _scope_declaration(ROOT)
    assert published["scope_include_roots"] == list(declaration.get("include_roots") or ()), (
        "the published include roots must be the ones the declaration names"
    )
    assert published["scope_include_paths"] == list(declaration.get("include_paths") or ()), (
        "the published include paths must be the ones the declaration names"
    )
    assert published["scope_exclude_paths"] == list(declaration.get("exclude_paths") or ()), (
        "the published exclude paths must be the ones the declaration names"
    )
    assert published["scope_exclude_path_patterns"] == list(
        declaration.get("exclude_path_patterns") or ()
    ), "the published exclude patterns must be the ones the declaration names"


def test_a_receipt_that_omits_the_scope_is_caught() -> None:
    """Mutation proof: a receipt with no scope published must go red.

    The check has to have teeth, so it is run against a receipt whose
    scope columns have been removed. If the removal is not noticed,
    then the guard only ever confirms a receipt that happens to carry
    the fields, and it would let the next reader through the same gap.
    """
    published = scope_publication(ROOT)
    assert not scope_publication_violations(published, published), (
        "the clean baseline must be clean to start from"
    )

    stripped = dict(published)
    for key in list(stripped):
        if key.startswith("scope_"):
            stripped.pop(key)
    violations = scope_publication_violations(stripped, published)
    assert any("does not publish" in v for v in violations), (
        "a receipt that publishes no scope did not turn the check red; "
        "violations were: %s" % violations
    )


def test_a_receipt_with_a_wrong_scope_count_is_caught() -> None:
    """Mutation proof: a count that does not match the scope must go red.

    This is the check that our own error would have failed. A count
    that is off by one, or off by two, is exactly what we published and
    exactly what a peer caught. If a wrong count passes this check,
    the check is not checking the count.
    """
    published = scope_publication(ROOT)
    assert not scope_publication_violations(published, published), (
        "the clean baseline must be clean to start from"
    )

    wrong = dict(published)
    wrong["scope_file_count"] = published["scope_file_count"] - 2
    violations = scope_publication_violations(wrong, published)
    assert any("not the one the run measured" in v for v in violations), (
        "a receipt with a wrong scope count did not turn the check red; "
        "violations were: %s" % violations
    )


def test_a_scope_change_is_separable_from_a_tree_change() -> None:
    """The delta must say how much of the count the scope accounts for.

    Two causes, one number. A reader comparing two receipts has to be
    able to tell a tree change from a scope change, and the only way
    to do that is to publish the count under both rules. So the
    receipt carries the count under the previous rule, and the delta
    between the two, and both are derived from the repository's own
    scope resolution rather than asserted here.
    """
    published = scope_publication(ROOT)
    assert "scope_file_count_previous_rule" in published, (
        "the receipt must publish the count under the previous rule, so a "
        "reader can separate a scope change from a tree change"
    )
    previous = published["scope_file_count_previous_rule"]
    current = published["scope_file_count"]
    delta = published["scope_file_count_delta"]

    assert delta == current - previous, (
        "the published delta is %r but the two counts differ by %d"
        % (delta, current - previous)
    )

    # The delta must say what it is made of, and what it is made of is
    # the difference between the two rules. So it is derived from the
    # declarations rather than restated: a restated list goes stale the
    # moment a version adds a file, and a stale list turns this check
    # into one that only ever confirms the shape it was written for.
    older = _previous_declaration()
    assert older, "the history must carry a previous scope rule to compare against"
    added = [
        name
        for name in _scope_declaration(ROOT).get("include_paths") or ()
        if name not in (older.get("include_paths") or ())
    ]
    added_roots = [
        name
        for name in _scope_declaration(ROOT).get("include_roots") or ()
        if name not in (older.get("include_roots") or ())
    ]
    assert added or added_roots, (
        "the two rules must differ, or the delta accounts for nothing and "
        "the reader cannot tell a scope change from a tree change"
    )
    assert delta == len(added) + len(added_roots), (
        "the scope change added %d named path(s) and %d root(s), and the "
        "published delta is %r; the two must agree or a reader cannot tell "
        "what the scope change accounts for"
        % (len(added), len(added_roots), delta)
    )


def test_the_scope_version_moved_when_the_selector_was_added() -> None:
    """The two rules must be told apart by their versions.

    The previous rule is read out of the history, so the version it
    carries has to be the one that was in force. If the two versions
    were the same string, a reader holding both counts could not tell
    which rule produced which count, and the separation would be
    worthless.
    """
    published = scope_publication(ROOT)
    current = _scope_declaration(ROOT).get("scope_version")
    assert published.get("scope_previous_version"), (
        "the receipt must name the version of the previous rule it counts under"
    )
    assert published["scope_previous_version"] != current, (
        "the previous rule must carry a different version from the current "
        "one, or the two counts cannot be told apart"
    )


def test_the_previous_rule_is_read_from_the_history_not_restated() -> None:
    """The previous rule must be the one that was actually in force.

    A copy of the old rule written next to the code is another thing
    that can drift. Reading it out of the history means the count under
    the previous rule is the count that rule would actually produce on
    this tree, which is the whole point of publishing it.
    """
    current = _scope_declaration(ROOT)
    scope = _scope_paths(ROOT)
    previous_paths = None

    commits = _git("log", "--format=%H", "--", "tests/digest_scope.json").split()
    for commit in commits:
        proc = subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "blob", "%s:tests/digest_scope.json" % commit],
            capture_output=True,
        )
        if proc.returncode != 0:
            continue
        import json

        older = json.loads(proc.stdout.decode("utf-8"))
        if older != current:
            previous_paths = _scope_paths_for(ROOT, older)
            break

    assert previous_paths is not None, (
        "the history must carry a previous scope rule to compare against"
    )
    published = scope_publication(ROOT)
    assert published["scope_file_count_previous_rule"] == len(previous_paths), (
        "the published count under the previous rule is %r but that rule "
        "covers %d files on this tree"
        % (published["scope_file_count_previous_rule"], len(previous_paths))
    )
    # The current scope is a superset of the previous one here: the
    # selector files were added, not any file removed.
    assert set(previous_paths).issubset(set(scope)), (
        "the previous rule's files must still be inside the current scope"
    )


def test_the_receipt_publishes_the_tree_object_id_of_its_commit() -> None:
    """The receipt must name the tree, not only the digest over it.

    The digest says two trees cover the same bytes under the same rule.
    It does not say they are the same tree, and a receipt that carries
    only the digest cannot tell a reader which tree was measured. The
    tree object id is resolvable from the commit alone, so a reader who
    holds the commit can check it.
    """
    commit = _git("rev-parse", "HEAD")
    assert commit, "the repository must have a HEAD commit to check"
    tree = commit_tree_object_id(ROOT, commit)
    assert tree, (
        "the tree object id of the commit must resolve, so the receipt can "
        "name the tree it measured"
    )
    expected = _git("rev-parse", "%s^{tree}" % commit)
    assert tree == expected, (
        "the resolved tree object id is %r but the commit resolves to %r"
        % (tree, expected)
    )


def test_a_commit_with_no_tree_object_id_is_caught() -> None:
    """Mutation proof: a commit that resolves to no tree must not pass.

    The check must be able to say "no tree" rather than returning an
    empty string that reads like an answer.
    """
    assert commit_tree_object_id(ROOT, "") is None, (
        "a commit that is empty must resolve to no tree object id"
    )
    assert commit_tree_object_id(ROOT, "0" * 40) is None, (
        "a commit that does not exist must resolve to no tree object id"
    )
