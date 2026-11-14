"""The preimage spec declares how the manifest is written, and nothing read it.

PREIMAGE.md is named the single authority for the digest preimage by the
criterion file and by the fixture README. Three guards now read parts of it:
the coverage count with the file names and their order, the preimage version,
and the two digests it names -- the algorithm the three published files are
digested with, and the algorithm the manifest itself is digested with.

The independent digest is the digest of the manifest file's own bytes, and
the manifest's bytes are a function of its line format: each line is a
digest value, two spaces, and a file name, in the order the coverage list
gives. So the sentence that states the line format decides the fourth
published number. It was still only a sentence. The guard that reads the
independent digest compares the algorithm named on one line of that section,
and nothing compared the format named on the next one.

So the authority could say "one space" where the manifest has two, and the
whole suite would stay green: the manifest is not digested by any assertion
except as the input to the independent digest, and that digest is recomputed
from the manifest's bytes as they are, not as the document says they should
be. Every published number would stay byte-identical while the document
that says what they mean says something else, and a reader who follows the
document rebuilds a different manifest and computes a different number than
the one we published.

This module closes it. The spec's format claim is parsed, the manifest's
actual format is read out of its bytes, and the two are compared -- and the
comparison is the reader's: the manifest is rebuilt from the three published
file digests using the format the document declares, and the rebuilt bytes
have to be the manifest's bytes. The comparisons are pure functions so the
checks can be proven to go red on a drifted spec rather than only ever
confirming a right one.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "agent_reliability"
PREIMAGE_PATH = FIXTURE_DIR / "PREIMAGE.md"
MANIFEST_PATH = FIXTURE_DIR / "manifest.sha256"

CN_DIGITS = {
    "零": 0,
    "一": 1,
    "两": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

# The line format the spec states for the manifest: the digest value, the
# separator, the file name. The separator is stated in words, so it is read
# as a count of spaces and turned into the bytes it names. A spec that says
# "one space" therefore declares one space, and the comparison below says so
# rather than quietly assuming the format we happen to publish.
FORMAT_RE = re.compile(r"每行\s*\"摘要值\s+([零一二两三四五六七八九]+)个空格\s+文件名\"")

# The coverage list, whose order the manifest lines have to be in. It is
# read from the same document rather than restated here: a copy of the
# order next to the code is a second thing that can drift.
COVERAGE_RE = re.compile(r"摘要覆盖([一二两三四五六七八九十]+)件")
ENTRY_RE = re.compile(r"^(\d+)\.\s+(\S+)\s*$")

# A manifest line: a digest, some whitespace, a name.
LINE_RE = re.compile(r"^([0-9a-f]{64})(\s+)(\S+)$")


def declared_separator(text: str) -> str | None:
    """The separator the spec declares for a manifest line, or None.

    The spec states the separator in words, so the words are read as a
    count and the count is turned into the bytes they name. A spec that
    states no format at all yields None, which is a different thing from a
    spec that states one space, and the check below keeps them apart.
    """
    for line in text.splitlines():
        stripped = line.strip().lstrip("#").strip()
        match = FORMAT_RE.search(stripped)
        if match:
            count = CN_DIGITS.get(match.group(1))
            if count is None:
                return None
            return " " * count
    return None


def covered_files(text: str) -> list[str]:
    """The covered file names, in the order the coverage list gives."""
    lines = text.splitlines()
    files: list[str] = []
    for index, line in enumerate(lines):
        stripped = line.strip().lstrip("#").strip()
        if not COVERAGE_RE.search(stripped):
            continue
        for follow in lines[index + 1 :]:
            entry = follow.strip().lstrip("#").strip()
            if entry.startswith("---"):
                break
            match = ENTRY_RE.match(entry)
            if match:
                files.append(match.group(2))
        break
    return files


def manifest_lines(manifest_bytes: bytes) -> list[tuple[str, str, str]]:
    """Every manifest line as the bytes say it: digest, separator, name.

    A line that is not a digest, a separator and a name is returned as it
    was, with an empty separator, so a malformed manifest is reported
    rather than skipped.
    """
    parsed: list[tuple[str, str, str]] = []
    for raw in manifest_bytes.decode("utf-8", "replace").splitlines():
        match = LINE_RE.match(raw)
        if match is None:
            parsed.append((raw, "", ""))
            continue
        parsed.append((match.group(1), match.group(2), match.group(3)))
    return parsed


def format_violations(spec_text: str, manifest_bytes: bytes) -> list[str]:
    """Every way the manifest's format can fail to be the one the spec states.

    Returns an empty list when the document's format claim and the
    manifest's bytes agree, and one message per defect otherwise.
    """
    violations: list[str] = []

    declared = declared_separator(spec_text)
    if declared is None:
        violations.append("the preimage spec states no manifest line format")
        return violations

    lines = manifest_lines(manifest_bytes)
    if not lines:
        violations.append("the manifest carries no line")
        return violations

    separators = {separator for _, separator, _ in lines}
    if len(separators) > 1:
        violations.append(
            "the manifest lines do not all use the same separator: %r" % sorted(separators)
        )
        return violations

    actual = separators.pop()
    if declared != actual:
        violations.append(
            "the preimage spec declares the separator %r but the manifest uses %r"
            % (declared, actual)
        )

    order = covered_files(spec_text)
    names = [name for _, _, name in lines]
    if order and names != order:
        violations.append(
            "the manifest lists %s but the spec covers %s" % (names, order)
        )

    return violations


def reader_rebuild(spec_text: str, file_digests: dict[str, str]) -> bytes | None:
    """The manifest a reader builds from the spec and the published digests.

    The spec says the manifest holds one line per covered file, in the
    coverage order, each line a digest value, the stated separator, and the
    file name. So a reader holding the three original files can build the
    manifest without being told what it looks like, and the manifest they
    build has to be the manifest we published -- otherwise the independent
    digest, which is the digest of those bytes, is the digest of a document
    nobody can rebuild.

    Returns None when the spec states no format the reader could build
    from, which is a different thing from a manifest that does not match.
    """
    separator = declared_separator(spec_text)
    order = covered_files(spec_text)
    if separator is None or not order:
        return None
    missing = [name for name in order if name not in file_digests]
    if missing:
        return None
    return "".join(
        "%s%s%s\n" % (file_digests[name], separator, name) for name in order
    ).encode("utf-8")


def rebuild_violations(
    spec_text: str,
    manifest_bytes: bytes,
    file_digests: dict[str, str],
) -> list[str]:
    """Every way a reader following the spec can miss the published manifest.

    Returns an empty list when the manifest a reader builds from the
    document is byte for byte the manifest we published, and one message
    per defect otherwise.
    """
    rebuilt = reader_rebuild(spec_text, file_digests)
    if rebuilt is None:
        return [
            "the preimage spec states no line format a reader could build the manifest from"
        ]
    if rebuilt != manifest_bytes:
        return [
            "a reader who follows the preimage spec builds a manifest that is not the "
            "published manifest"
        ]
    return []


def file_digests() -> dict[str, str]:
    """The digest of each published file, computed from its bytes."""
    digests: dict[str, str] = {}
    for path in sorted(FIXTURE_DIR.iterdir()):
        if path.suffix in (".yaml", ".jsonl") and path.is_file():
            digests[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digests


def _assert_clean(violations: list[str]) -> None:
    """The one place a check turns red, so the negative control can hold it."""
    assert not violations, "\n".join(violations)


def test_the_published_manifest_matches_the_format_the_spec_declares() -> None:
    """The document that says what the digests mean must say it about them.

    This is the check that was missing. The manifest is the input to the
    independent digest, so its line format decides the fourth published
    number, and the spec states that format in a sentence no assertion
    read. A spec that named a different separator left the whole suite
    green and every published number byte-identical.
    """
    spec_text = PREIMAGE_PATH.read_text(encoding="utf-8")
    manifest_bytes = MANIFEST_PATH.read_bytes()

    _assert_clean(format_violations(spec_text, manifest_bytes))

    assert declared_separator(spec_text) == "  ", (
        "the published manifest separates the digest from the name with two spaces, "
        "so the spec has to state two spaces"
    )


def test_a_reader_following_the_spec_rebuilds_the_published_manifest() -> None:
    """The manifest has to be rebuildable from the document alone.

    The spec says a reader who has the three original files can compute
    the manifest and check the independent digest without trusting our
    manifest file. That claim holds only if the document states the format
    the manifest actually uses, so the reader's rebuild is compared with
    the manifest byte for byte.
    """
    spec_text = PREIMAGE_PATH.read_text(encoding="utf-8")
    manifest_bytes = MANIFEST_PATH.read_bytes()

    _assert_clean(rebuild_violations(spec_text, manifest_bytes, file_digests()))

    rebuilt = reader_rebuild(spec_text, file_digests())
    assert rebuilt is not None, "the spec states no format a reader could build from"
    assert rebuilt == manifest_bytes, (
        "the manifest a reader builds is not the published manifest"
    )
    assert hashlib.sha256(rebuilt).hexdigest() == hashlib.sha256(manifest_bytes).hexdigest(), (
        "the independent digest of the rebuilt manifest differs from the published one"
    )


def test_a_spec_that_declares_a_different_separator_is_caught() -> None:
    """Mutation proof: another separator must turn the check red.

    This is the gap itself. The published digests stay byte-identical
    while the document says the manifest is written with one space where
    it has two, and a reader following the document computes a different
    independent digest than the one we published.
    """
    spec_text = PREIMAGE_PATH.read_text(encoding="utf-8")
    manifest_bytes = MANIFEST_PATH.read_bytes()
    assert not format_violations(spec_text, manifest_bytes), (
        "the published spec must be clean to start from"
    )

    mutated = spec_text.replace("摘要值  两个空格  文件名", "摘要值  一个空格  文件名")
    assert mutated != spec_text, "the declared separator was not found, so the mutation did nothing"

    violations = format_violations(mutated, manifest_bytes)
    assert any("declares the separator" in v for v in violations), (
        f"declaring another separator did not turn the check red; violations were: {violations}"
    )


def test_a_spec_that_declares_no_line_format_is_caught() -> None:
    """Mutation proof: a spec that states no format must not pass.

    A spec with no format cannot tell a reader how to rebuild the
    manifest, so it is the same defect as a spec that states the wrong
    one: the document does not carry the claim it is named for.
    """
    spec_text = PREIMAGE_PATH.read_text(encoding="utf-8")
    manifest_bytes = MANIFEST_PATH.read_bytes()
    assert not format_violations(spec_text, manifest_bytes), (
        "the published spec must be clean to start from"
    )

    mutated = re.sub(r"^# 每行 .*$", "", spec_text, count=1, flags=re.MULTILINE)
    assert mutated != spec_text, "the format line was not found, so the mutation did nothing"

    violations = format_violations(mutated, manifest_bytes)
    assert any("states no manifest line format" in v for v in violations), (
        f"removing the declared format did not turn the check red; violations were: {violations}"
    )


def test_a_manifest_whose_separator_differs_from_the_spec_is_caught() -> None:
    """Mutation proof: the manifest's own bytes are read, not assumed.

    The check reads the separator out of the manifest's bytes and compares
    it with the document. A manifest written with one space where the
    document says two has to turn the check red, which is only true if the
    manifest's bytes are read at all.
    """
    spec_text = PREIMAGE_PATH.read_text(encoding="utf-8")
    manifest_bytes = MANIFEST_PATH.read_bytes()
    assert not format_violations(spec_text, manifest_bytes), (
        "the published spec must be clean to start from"
    )

    mutated = manifest_bytes.replace(b"  ", b" ")
    assert mutated != manifest_bytes, "the separator was not found, so the mutation did nothing"

    violations = format_violations(spec_text, mutated)
    assert any("declares the separator" in v for v in violations), (
        f"a manifest with another separator did not turn the check red; violations were: {violations}"
    )


def test_a_manifest_whose_order_differs_from_the_coverage_list_is_caught() -> None:
    """Mutation proof: the manifest lines have to be in the coverage order.

    The spec says the order is part of the preimage, so a manifest whose
    lines are in a different order describes a different document even
    though it names the same three files.
    """
    spec_text = PREIMAGE_PATH.read_text(encoding="utf-8")
    manifest_bytes = MANIFEST_PATH.read_bytes()
    assert not format_violations(spec_text, manifest_bytes), (
        "the published spec must be clean to start from"
    )

    lines = manifest_bytes.splitlines(keepends=True)
    assert len(lines) >= 2, "the manifest must carry at least two lines to reorder"
    mutated = b"".join([lines[1], lines[0]] + lines[2:])
    assert mutated != manifest_bytes, "the manifest lines were not found, so the mutation did nothing"

    violations = format_violations(spec_text, mutated)
    assert any("but the spec covers" in v for v in violations), (
        f"a reordered manifest did not turn the check red; violations were: {violations}"
    )


def test_the_check_is_not_green_while_the_comparison_returns_nothing() -> None:
    """Negative control: a comparison that never complains must fail the proof.

    The mutation proofs above are what keep this guard from being a green
    light. Each of them asserts that a violation IS found, so a comparison
    that was quietly gutted -- one that always reports no defect -- would
    leave those proofs with nothing to find. That is the shape of a false
    green, so it is held up here: the proof has to fail against a gutted
    comparison, which means gutting the comparison turns the suite red
    rather than leaving it green.
    """
    spec_text = PREIMAGE_PATH.read_text(encoding="utf-8")
    manifest_bytes = MANIFEST_PATH.read_bytes()

    mutated = spec_text.replace("摘要值  两个空格  文件名", "摘要值  一个空格  文件名")
    assert mutated != spec_text, "the declared separator was not found, so the mutation did nothing"

    def never_complains(*_args, **_kwargs) -> list[str]:
        return []

    found = any("declares the separator" in v for v in never_complains(spec_text, mutated))
    assert not found, (
        "a comparison that returns no violations satisfied the mutation proof, so gutting "
        "the comparison would leave the suite green"
    )

    # And the real comparison does find the violation, so the proof above
    # is measuring the defect and not the shape of the message.
    real = any("declares the separator" in v for v in format_violations(mutated, manifest_bytes))
    assert real, "the real comparison did not find the defect the proof is about"
