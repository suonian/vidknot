"""Record one executed suite run as a machine-readable receipt.

The README badge states a number of tests, and until now the only thing
that verified that number was a collection-only run: a count of the tests
that exist, not a count of the tests that passed. Those two counts come
apart the moment something fails, so a badge whose label says "passed"
while its guard proves only "collected" states more than the evidence
behind it.

This script produces the missing evidence. It runs the suite, reads the
counters out of the run's own summary line, and prints them as one JSON
object: collected, passed, failed, skipped, plus the commit and a digest
of the product tree the run was taken on.

The parser lives here rather than inside a test because a parser is where
this kind of receipt usually goes wrong. A summary line that says nothing
about failures reads exactly like a summary line from a run where nothing
failed, unless the reader can be shown to notice the difference. The
assertions in tests/test_suite_run_receipt.py run a scratch suite in which
one test does fail and one test does skip, so a counter that cannot move
is caught by the check that depends on it.

Run it with:  python3 scripts/record_suite_run.py
It prints one JSON object and writes nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# The scope rule is a data file, so the rule and the code that applies it
# are one thing rather than two that can drift apart.
SCOPE_DECLARATION_PATH = "tests/digest_scope.json"

# The published criterion, whose version the receipt names.
CRITERION_PATH = "tests/fixtures/agent_reliability/criterion_v0_3.yaml"

# The file that declares how text files are checked out. Without it, a
# reader who clones with core.autocrlf=true gets CRLF bytes, and every
# digest we publish describes the reader's checkout policy rather than
# the tree. The receipt records what was declared at measurement time, so
# a reader can tell a declared tree from an undeclared one.
EOL_POLICY_PATH = ".gitattributes"

COLLECTED_RE = re.compile(r"(\d+) tests collected")
PASSED_RE = re.compile(r"(\d+) passed")
FAILED_RE = re.compile(r"(\d+) failed")
SKIPPED_RE = re.compile(r"(\d+) skipped")
ERROR_RE = re.compile(r"(\d+) errors?")
DESELECTED_RE = re.compile(r"(\d+) deselected")

# The one test that reads the receipt cannot be part of the run the
# receipt describes: its result is not knowable before the receipt
# exists, which is the same shape as a test that judges its own output.
# It is deselected rather than skipped, so the receipt still accounts
# for every collected item.
RECEIPT_TEST = "tests/test_repo_readme_badge.py::test_the_badge_word_passed_is_backed_by_a_run_of_this_tree"


def parse_collected(output: str) -> int | None:
    """The number of test items a collection-only run reported."""
    match = COLLECTED_RE.search(output)
    return int(match.group(1)) if match else None


def _summary_line(output: str) -> str:
    """The last line of the output that carries the run's counters.

    The counters are only trustworthy on pytest's own summary line. A
    failure message earlier in the output can carry the same words, so
    the last matching line is the one that belongs to the run.
    """
    for line in reversed(output.splitlines()):
        stripped = line.strip()
        if "passed" in stripped or "no tests ran" in stripped or "deselected" in stripped:
            return stripped
    return ""


def parse_summary(output: str) -> dict[str, int]:
    """The counters out of a pytest run's summary line.

    A counter the summary line does not mention is zero, but only because
    the reader knows how to read it: the scratch-run assertions in
    tests/test_suite_run_receipt.py feed this parser a run where a test
    failed and a test skipped, so a parser that always answered zero would
    be caught there.

    Only the run's own summary line is read. A failure message can
    contain the same words ("2 failed tests", "1 skipped tests"), and a
    reader that took the first match would report a count that never
    happened.
    """
    line = _summary_line(output)
    if not line or "no tests ran" in line:
        return {"passed": 0, "failed": 0, "skipped": 0, "errors": 0, "deselected": 0}

    counters = {
        "passed": PASSED_RE.search(line),
        "failed": FAILED_RE.search(line),
        "skipped": SKIPPED_RE.search(line),
        "errors": ERROR_RE.search(line),
        "deselected": DESELECTED_RE.search(line),
    }
    return {name: int(match.group(1)) if match else 0 for name, match in counters.items()}


def _scope_declaration(root: Path) -> dict:
    """The scope rule, read from its own file.

    The rule that says what a run measures lives in a data file, so the
    code that measures it cannot drift away from the rule that describes
    it. A scope written only in a docstring is a declaration nobody can
    check; a scope written only in code is a declaration a reader cannot
    find.
    """
    path = root / SCOPE_DECLARATION_PATH
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _glob_to_regex(pattern: str) -> re.Pattern:
    """A path glob, where '**' spans any number of path segments."""
    out = ["^"]
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if pattern[index : index + 3] == "**/":
            out.append("(?:[^/]+/)*")
            index += 3
            continue
        if pattern[index : index + 2] == "**":
            out.append(".*")
            index += 2
            continue
        if char == "*":
            out.append("[^/]*")
            index += 1
            continue
        if char == "?":
            out.append("[^/]")
            index += 1
            continue
        out.append(re.escape(char))
        index += 1
    out.append("$")
    return re.compile("".join(out))


def _excluded(rel: str, declaration: dict) -> bool:
    """Whether the declaration puts a path outside the scope."""
    if rel in set(declaration.get("exclude_paths") or ()):
        return True
    for pattern in declaration.get("exclude_path_patterns") or ():
        if _glob_to_regex(pattern).match(rel):
            return True
    return False


def _scope_paths_for(root: Path, declaration: dict) -> list[str]:
    """The tracked files a declaration covers, in a stable order.

    Tracked only, and only what git knows about. A file that git does
    not track is not part of the tree a receipt names, so a build
    artefact that happens to sit under src/ must not move the digest:
    otherwise the digest describes the machine rather than the tree,
    and no receipt could ever be reproduced by someone else. The same
    reason excludes ignored files: they are by definition local.

    The scope is whatever tests/digest_scope.json declares, read from
    there rather than restated here. It used to be src/ and scripts/ in
    full, plus the suite's own python files, which left the published
    fixture artifacts outside it: a change to the criterion or to the
    arm set did not move the digest, so a commit that changed only the
    criterion was a twin of its parent in scope, and the receipt named
    a tree it had not fully measured. A run measures the published
    artifacts, because the assertions in the suite read them, so they
    are in scope now.

    The receipt itself is out of scope, because a receipt that contained
    its own digest could never be written. That exclusion is declared
    in the same file as everything else, so it is visible rather than
    implied.

    The declaration is a parameter, not read from the tree, so the same
    tree can be counted under an older rule. That is what lets a
    reader separate a scope change from a tree change.
    """
    roots = list(declaration.get("include_roots") or ())
    files = list(declaration.get("include_paths") or ())
    if not roots and not files:
        return []
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--", *roots, *files],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []
    paths = []
    for raw in proc.stdout.split("\0"):
        if not raw:
            continue
        rel = raw.replace("\\", "/")
        if _excluded(rel, declaration):
            continue
        paths.append(rel)
    return sorted(paths)


def _scope_paths(root: Path) -> list[str]:
    """The tracked files a run measures, in a stable order."""
    return _scope_paths_for(root, _scope_declaration(root))


def scope_version(root: Path) -> str | None:
    """The version the scope declaration states, or None when it states none."""
    value = _scope_declaration(root).get("scope_version")
    return value if isinstance(value, str) and value else None


def criterion_version(root: Path) -> str | None:
    """The version the criterion file states, or None when it states none.

    The criterion is a published artifact, so its version belongs next
    to the receipt that measured it: a reader who holds the receipt can
    then tell which criterion the run was judged against, instead of
    inferring it from a tree whose contents they would have to resolve
    themselves.
    """
    path = root / CRITERION_PATH
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("criterion_version:"):
            return line.split(":", 1)[1].strip() or None
    return None


def _digest_over(paths: list[str], data_for) -> str:
    """A digest over named paths, hashing path and bytes for each."""
    digest = hashlib.sha256()
    for rel in paths:
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(data_for(rel))
        digest.update(b"\0")
    return digest.hexdigest()


def product_tree_digest(root: Path) -> str:
    """A digest over the tree the run measured, so a receipt names it.

    Only tracked files count, so the digest is a property of the tree
    rather than of the machine that happens to hold it. A build
    artefact under src/ no longer moves it.
    """
    def read(rel: str) -> bytes:
        path = root / rel
        try:
            return path.read_bytes()
        except OSError:
            return b""

    return _digest_over(_scope_paths(root), read)


def _commit_scope_entries(root: Path, commit: str) -> list[tuple[str, str]]:
    """The scope as that commit has it: path and blob id for each file.

    The scope is resolved with the declaration as that commit has it, so
    the commit and the working tree are measured by the same rule. If the
    declaration itself changed in that commit, the old rule would still
    be applied to the new tree, and the two digests would be computed
    over different file sets -- which is the same shape as comparing two
    readings that came from different definitions.
    """
    declaration = _commit_scope_declaration(root, commit)
    roots = list(declaration.get("include_roots") or ())
    files = list(declaration.get("include_paths") or ())
    if not roots and not files:
        return []
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-tree", "-r", "-z", commit, "--", *roots, *files],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []
    entries = []
    for record in proc.stdout.split("\0"):
        if not record:
            continue
        meta, _, path = record.partition("\t")
        parts = meta.split()
        if len(parts) < 3:
            continue
        rel = path.replace("\\", "/")
        if _excluded(rel, declaration):
            continue
        entries.append((rel, parts[2]))
    return sorted(entries)


def _commit_scope_declaration(root: Path, commit: str) -> dict:
    """The scope declaration as that commit has it."""
    proc = subprocess.run(
        ["git", "-C", str(root), "cat-file", "blob", "%s:%s" % (commit, SCOPE_DECLARATION_PATH)],
        capture_output=True,
    )
    if proc.returncode != 0:
        return {}
    try:
        data = json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def commit_tree_digest(root: Path, commit: str) -> str | None:
    """The digest of the scope as that commit has it, or None if it cannot be resolved.

    This is the other half of the receipt's binding. A receipt names a
    commit and a digest; the digest says which bytes were measured. When
    the two are read together they have to agree, and this function is
    what turns "agree" into something checkable: it re-derives the
    digest from the commit alone, with no working tree involved, so
    anyone holding that commit can reproduce it.
    """
    entries = _commit_scope_entries(root, commit)
    if not entries:
        return None
    shas = [sha for _, sha in entries]
    proc = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch"],
        input=("\n".join(shas) + "\n").encode("utf-8"),
        capture_output=True,
    )
    if proc.returncode != 0:
        return None
    blobs: dict[str, bytes] = {}
    out = proc.stdout
    pos = 0
    for sha in shas:
        newline = out.find(b"\n", pos)
        if newline == -1:
            return None
        parts = out[pos:newline].decode("utf-8", "replace").split()
        if len(parts) < 3:
            return None
        size = int(parts[2])
        start = newline + 1
        blobs[sha] = out[start : start + size]
        pos = start + size + 1
    by_path = dict(entries)

    def data(rel: str) -> bytes:
        return blobs.get(by_path.get(rel, ""), b"")

    return _digest_over([rel for rel, _ in entries], data)


def commit_binding_violations(receipt: dict, resolved_digest: str | None) -> list[str]:
    """Every way the receipt's commit can fail to name the tree it measured.

    A receipt carries two facts: a commit and a digest. Checked on their
    own they are two well-formed strings. Checked against each other
    they are a claim about which tree was measured, and that claim is
    the one thing a reader cannot make up, because the commit can be
    resolved to its own bytes by anyone.

    So the check is independent of both columns: the commit is resolved
    to a digest on its own, and the digest the receipt recorded has to
    be that one. A receipt whose commit and digest disagree is invalid
    rather than failed: the receipt does not describe anything, so
    there is no run to blame.
    """
    violations: list[str] = []
    if not receipt.get("commit"):
        return ["the receipt names no commit"]
    if resolved_digest is None:
        return ["the receipt names a commit that cannot be resolved to a tree"]
    if receipt.get("product_tree_digest") != resolved_digest:
        violations.append(
            "the receipt names a commit whose tree is not the tree the receipt measured"
        )
    if "commit_tree_digest" not in receipt:
        violations.append("the receipt does not record the tree of the commit it names")
    elif receipt["commit_tree_digest"] != resolved_digest:
        violations.append(
            "the receipt's own record of its commit's tree does not match that commit"
        )
    return violations


_tree_digest = product_tree_digest


def _git_commit(root: Path) -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    )
    commit = proc.stdout.strip()
    return commit if proc.returncode == 0 and commit else None


def collect_count(root: Path = ROOT) -> int | None:
    """How many test items the suite collects, without running any of them."""
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-o", "addopts=", "-p", "no:cacheprovider"],
        cwd=str(root),
        capture_output=True,
        text=True,
    )
    return parse_collected(proc.stdout + proc.stderr)


def run_suite(root: Path = ROOT) -> tuple[int, str]:
    """Run the suite and return its exit code and its combined output.

    The one test that reads the receipt is deselected: its verdict is
    not knowable before the receipt exists, and a test that judges its
    own run is the same shape as a detector with no negative control. It
    is deselected rather than skipped, so the run still accounts for
    every collected item.
    """
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            "--deselect",
            RECEIPT_TEST,
        ],
        cwd=str(root),
        capture_output=True,
        text=True,
    )
    return proc.returncode, proc.stdout + proc.stderr


def _previous_scope_declaration(root: Path) -> dict | None:
    """The scope rule as it stood before the current one, or None.

    Read from the history rather than restated here, so the older rule
    that a reader needs in order to compare two readings is the one
    that was actually in force, not a copy of it that can drift.

    The commits that touched the declaration are walked newest first,
    and the first one carrying a different rule is the previous rule.
    The commit that last changed the declaration carries the current
    rule and is skipped.
    """
    proc = subprocess.run(
        ["git", "-C", str(root), "log", "--format=%H", "--", SCOPE_DECLARATION_PATH],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    current = _scope_declaration(root)
    for commit in proc.stdout.split():
        older = _commit_scope_declaration(root, commit)
        if older and older != current:
            return older
    return None


def declared_eol_policy(root: Path) -> str | None:
    """The line-ending policy the tree declares, or None when it declares none.

    The declaration is read from the tree itself, so a reader holding the
    tree can recompute it and compare it with the receipt. A tree that
    declares nothing is not the same as a tree that declares LF, and the
    receipt has to be able to tell the two apart: the first is a tree
    whose bytes depend on the reader's checkout settings, the second is
    a tree whose bytes do not.
    """
    path = root / EOL_POLICY_PATH
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "eol=" in stripped:
            return stripped
    return None


def core_autocrlf(root: Path) -> str | None:
    """The core.autocrlf setting in force here, or None when it is unset.

    It is a reading of the machine, not a property of the tree, and it is
    recorded for exactly that reason: it is the setting that rewrites
    bytes between the tree and the working tree when the tree declares
    no policy of its own.
    """
    proc = subprocess.run(
        ["git", "-C", str(root), "config", "--get", "core.autocrlf"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


# The places a git setting can be read from. It is a closed set on
# purpose: a reader who sees one of these names knows what was read,
# and a name outside the set means the reading came from somewhere this
# code does not know how to name.
SETTING_SOURCES = (
    "unset",
    "system",
    "global",
    "local",
    "command-line",
    "environment",
    "other",
)


def setting_source(
    local: str | None,
    global_: str | None,
    system: str | None,
    command_line: bool,
    from_environment: bool,
) -> str:
    """The place the value in force came from, out of a closed set.

    Git's precedence is system, then global, then local, then the
    command line and the environment, so the value in force is the one
    the closest scope to the command line supplied. That is why the
    search runs from the closest scope backwards: a local setting
    shadows a global one even when they disagree, and the name that
    comes back has to be the one whose value actually won.

    "unset" is a reading, not a gap: a setting that is set nowhere is
    a fact about the machine, and a reader who cannot tell it apart
    from "we did not look" has to assume the worst. So the set that
    contains no value names itself.

    Pure, so a check built on it can be proven to go red on a wrong
    answer rather than only ever confirming a right one.
    """
    if command_line:
        return "environment" if from_environment else "command-line"
    for name, value in (("local", local), ("global", global_), ("system", system)):
        if value is not None:
            return name
    return "unset"


def _config_reading(root: Path, scope: str | None, key: str = "core.autocrlf") -> str | None:
    """One setting read from one scope, or None when that scope sets none."""
    args = ["git", "-C", str(root), "config"]
    if scope is not None:
        args.append("--%s" % scope)
    args += ["--get", key]
    proc = subprocess.run(args, capture_output=True, text=True)
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


def _config_origin(root: Path, key: str = "core.autocrlf") -> str | None:
    """Where git says the value in force came from, or None when it is unset."""
    proc = subprocess.run(
        ["git", "-C", str(root), "config", "--show-origin", "--get", key],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    origin = proc.stdout.split("\t", 1)[0].strip()
    return origin or None


def _environment_config_value(key: str) -> str | None:
    """A setting the environment injects, or None when it injects none.

    Git reads GIT_CONFIG_COUNT pairs of keys and values as settings,
    and they sit above every file in precedence. A reading taken on a
    machine where the environment injects a value is a reading of that
    environment, not of the files, so the two have to be told apart.
    """
    count = os.environ.get("GIT_CONFIG_COUNT")
    if not count:
        return None
    try:
        entries = int(count)
    except ValueError:
        return None
    for index in range(entries):
        if os.environ.get("GIT_CONFIG_KEY_%d" % index) == key:
            return os.environ.get("GIT_CONFIG_VALUE_%d" % index)
    return None


def core_autocrlf_source(root: Path = ROOT) -> str:
    """Where the recorded core.autocrlf reading came from.

    The value alone does not say who set it: the same setting read from
    a repository's own config, from the user's config, or from the
    environment produces the same number and a different conclusion
    about who is responsible for the bytes it rewrites. So the receipt
    records the name of the place as well as the value.
    """
    local = _config_reading(root, "local")
    global_ = _config_reading(root, "global")
    system = _config_reading(root, "system")
    effective = _config_reading(root, None)
    if effective is None:
        return "unset"
    origin = _config_origin(root)
    if origin is not None and origin.startswith("command line"):
        env_value = _environment_config_value("core.autocrlf")
        from_environment = env_value is not None and env_value == effective
        return setting_source(local, global_, system, True, from_environment)
    for name, value in (("local", local), ("global", global_), ("system", system)):
        if value is not None:
            return setting_source(local, global_, system, False, False)
    return "other"


def setting_source_violations(receipt: dict) -> list[str]:
    """Every way the receipt's reading and its source can fail to agree.

    Two failures have the same shape: a source with no reading, and a
    reading with no source. Both read as complete while saying nothing
    about which of the two halves is missing, and the second one is
    the failure that matters: a value whose origin is unnamed is a
    value whose owner is unknown.

    Pure, so the checks built on it can be proven to go red on a wrong
    receipt rather than only ever confirming a right one.
    """
    violations: list[str] = []
    source = receipt.get("core_autocrlf_source")
    value = receipt.get("core_autocrlf")

    if source is None:
        violations.append("the receipt names no source for the local reading")
        return violations
    if source not in SETTING_SOURCES:
        violations.append(
            "the receipt names a source for the local reading that is not one of %r"
            % (SETTING_SOURCES,)
        )
        return violations

    if source == "unset" and value is not None:
        violations.append(
            "the receipt records a local reading of %r but names its source as unset"
            % (value,)
        )
    if source != "unset" and value is None:
        violations.append(
            "the receipt names the source of the local reading as %r but records no value"
            % (source,)
        )
    return violations


def scope_content_digest(root: Path = ROOT) -> str | None:
    """The digest of the scope declaration's own bytes, or None when unreadable.

    A version number is a name, and a name can be reused: a reader
    holding two receipts that both say the same scope version cannot
    tell whether the rule behind it was the same rule. The declaration's
    own digest settles that, because it is a property of the bytes
    rather than of the label.
    """
    path = root / SCOPE_DECLARATION_PATH
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def scope_version_binding_violations(receipt: dict, root: Path = ROOT) -> list[str]:
    """Every way the receipt's scope version can fail to name its rule.

    The receipt names the scope version it measured under, and that
    version is a label. A reader who wants to know whether two receipts
    were measured under the same rule has to compare the labels, and
    labels can be reused. So the receipt also carries the digest of the
    declaration itself, and the two have to agree with the tree.

    Pure in the receipt, so a check built on it can be proven to go red
    on a wrong receipt rather than only ever confirming a right one.
    """
    violations: list[str] = []
    recorded = receipt.get("scope_content_digest")
    if not recorded:
        violations.append(
            "the receipt publishes no digest for the scope declaration it measured under"
        )
        return violations
    current = scope_content_digest(root)
    if current is None:
        violations.append("the tree carries no scope declaration to digest")
        return violations
    if recorded != current:
        violations.append(
            "the receipt's scope declaration digest is not the one the tree carries"
        )
    return violations


def eol_policy_violations(receipt: dict, root: Path = ROOT) -> list[str]:
    """Every way the receipt's bytes depend on something it did not declare.

    The two digest columns say which bytes were measured. If the tree
    does not declare how its text files are checked out, those bytes are
    not a property of the tree: a reader with core.autocrlf=true gets
    different bytes from the same tree, and a receipt that asserts the
    two digests are equal is asserting something about the reader's
    machine rather than about the tree.

    So the check reads the declaration out of the tree and compares it
    with what the receipt recorded. A receipt that records no policy, or
    records one the tree does not carry, is a receipt whose equality
    claim is undeclared rather than verified.
    """
    violations: list[str] = []
    recorded = receipt.get("eol_policy")
    if not recorded:
        violations.append(
            "the receipt does not declare the line-ending policy it measured under"
        )
        return violations
    current = declared_eol_policy(root)
    if current is None:
        violations.append(
            "the tree declares no line-ending policy, so the receipt's bytes "
            "depend on the reader's checkout settings"
        )
    elif current != recorded:
        violations.append(
            "the receipt records the line-ending policy %r but the tree declares %r"
            % (recorded, current)
        )
    return violations


def commit_tree_object_id(root: Path, commit: str) -> str | None:
    """The git tree object id of a commit, or None when it has none.

    The scope digest answers a narrower question than a reader thinks
    it answers. It says two trees cover the same files with the same
    bytes under the same rule; it does not say they are the same tree.
    Two commits can differ in a file outside the scope -- a README, a
    license -- and still resolve to one scope digest. That is not a
    defect in the digest, it is what the digest is for, but a receipt
    that carries only the digest leaves a reader unable to tell which
    of the two trees a run actually measured.

    So the receipt carries the tree object id as a second, independent
    column. A reader who holds the commit can resolve the tree object
    from the commit alone, with no working tree involved, and check the
    two columns against each other: equal digests with different tree
    object ids mean the scope agreed while the tree did not, and the
    receipt is describing one of them rather than both.
    """
    if not commit:
        return None
    proc = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "%s^{tree}" % commit],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    value = proc.stdout.strip()
    return value or None


def scope_publication(root: Path = ROOT) -> dict:
    """The scope, published as data: what the count covers and what it excludes.

    A count on its own cannot be checked. A reader who holds the tree
    computes the count under their own reading of the scope, and if the
    two numbers differ there is no way to tell whether the scope changed
    or the tree did. So the receipt publishes the count together with
    the two lists that produce it, and a scope version bump that moves
    either list moves the count with it.

    The count is also published against the previous rule, so the delta
    between the two is readable rather than inferred. A reader comparing
    two readings can then separate the two causes: a count that moved
    with an unchanged scope is a tree change, and a count that moved
    with a changed scope is a scope change, and the published delta
    says how much of the move the scope accounts for.
    """
    declaration = _scope_declaration(root)
    publication = {
        "scope_file_count": len(_scope_paths(root)),
        "scope_include_roots": list(declaration.get("include_roots") or ()),
        "scope_include_paths": list(declaration.get("include_paths") or ()),
        "scope_exclude_paths": list(declaration.get("exclude_paths") or ()),
        "scope_exclude_path_patterns": list(declaration.get("exclude_path_patterns") or ()),
    }
    previous = _previous_scope_declaration(root)
    if previous:
        previous_count = len(_scope_paths_for(root, previous))
        publication["scope_previous_version"] = previous.get("scope_version")
        publication["scope_file_count_previous_rule"] = previous_count
        publication["scope_file_count_delta"] = publication["scope_file_count"] - previous_count
    return publication


def scope_publication_violations(receipt: dict, expected: dict) -> list[str]:
    """Every way the receipt can fail to publish the scope it measured.

    Pure, so the checks built on it can be proven to go red on a wrong
    receipt instead of only ever confirming a right one.
    """
    violations: list[str] = []
    for key, value in expected.items():
        if key not in receipt:
            violations.append("the receipt does not publish %s" % key)
        elif receipt[key] != value:
            violations.append(
                "the receipt publishes a %s that is not the one the run measured" % key
            )
    return violations


def receipt(root: Path = ROOT) -> dict:
    """One receipt: what the suite collected, and what actually happened."""
    returncode, output = run_suite(root)
    counters = parse_summary(output)
    commit = _git_commit(root)
    measured = product_tree_digest(root)
    committed = commit_tree_digest(root, commit) if commit else None
    receipt_data = {
        "collected": collect_count(root),
        "passed": counters["passed"],
        "failed": counters["failed"],
        "skipped": counters["skipped"],
        "errors": counters["errors"],
        "deselected": counters["deselected"],
        "deselected_tests": [RECEIPT_TEST] if counters["deselected"] else [],
        "deselected_reason": (
            "this test reads the receipt, so its verdict is not knowable before the "
            "receipt exists; a test that judges its own run is a detector with no "
            "negative control"
        ),
        "returncode": returncode,
        "commit": commit,
        "product_tree_digest": measured,
        "commit_tree_digest": committed,
        "commit_tree_object_id": commit_tree_object_id(root, commit) if commit else None,
        "eol_policy": declared_eol_policy(root),
        "core_autocrlf": core_autocrlf(root),
        "core_autocrlf_source": core_autocrlf_source(root),
        "scope_version": scope_version(root),
        "scope_content_digest": scope_content_digest(root),
        "criterion_version": criterion_version(root),
        "workspace_clean": bool(committed) and committed == measured,
    }
    receipt_data.update(scope_publication(root))
    return receipt_data


def write_receipt(root: Path = ROOT) -> dict:
    """Run the suite and record the receipt next to the suite's own files.

    The receipt is written after the run, so it can only ever describe a
    run that actually happened. A run that failed still gets written:
    the point of the receipt is to carry what happened, and a failed run
    is exactly what the badge must not be allowed to claim.

    A receipt is refused when the working tree is not the commit it
    names. The two facts it carries have to describe one tree: the
    commit says which tree, and the digest says which bytes were
    measured. Recording them while the tree carries uncommitted changes
    puts two different trees in one receipt, and then the commit is a
    claim nobody can check. So the recording is refused instead of
    written, which is a smaller lie than a receipt that points at
    something other than the tree it measured.
    """
    data = receipt(root)
    if not data.get("workspace_clean"):
        raise SystemExit(
            "refusing to record a receipt: the working tree is not the commit it names "
            "(commit %s, tree %s, measured %s). Commit the changes first, then record."
            % (data.get("commit"), data.get("commit_tree_digest"), data.get("product_tree_digest"))
        )
    path = root / "tests" / "suite_run_receipt.json"
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return data


def main() -> int:
    if "--write" in sys.argv[1:]:
        data = write_receipt()
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0 if data["returncode"] == 0 and data["failed"] == 0 else 1
    data = receipt()
    print(json.dumps(data, indent=2, sort_keys=True))
    return 0 if data["returncode"] == 0 and data["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
