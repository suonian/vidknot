"""The preimage spec must name the same files the criterion declares.

PREIMAGE.md is named the single authority for the digest preimage by the
criterion file and by the fixture README: both say that the declaration
in the criterion and the preimage spec must write the same set of files,
and the README says the count is asserted by a machine check. Until now
nothing read it.

The scope checks compared the criterion against the manifest and stopped
there. The document that says what the digests *mean* -- which bytes,
in which order, counted how, with what excluded -- was never opened by
any assertion. So a preimage spec that claimed a different file set, a
different count, or a different order left the whole suite green, and
the published digests stayed byte-identical while the rule that produced
them quietly changed. That is the same shape this repo keeps finding
in other implementations: the carrier exists, and no consumer reads it.

This module closes it. The preimage spec is parsed, its declared coverage
and order are compared against the criterion's declared scope and against
the manifest, and the comparison is a pure function so the check can be
proven to go red on a drifted spec rather than only ever confirming a
right one.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "agent_reliability"
PREIMAGE_PATH = FIXTURE_DIR / "PREIMAGE.md"

CN_NUMERALS = {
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
    "十": 10,
}

COVERAGE_RE = re.compile(r"摘要覆盖([一二两三四五六七八九十]+)件")
VERSION_RE = re.compile(r"^预像版本:\s*(\S+)\s*$")
ENTRY_RE = re.compile(r"^(\d+)\.\s+(\S+)\s*$")


def _parse_preimage(text: str) -> tuple[int | None, list[str], str | None]:
    """Read the coverage count, the covered files, and the version.

    The spec is prose with a machine-readable core: a Chinese-numeral
    count, a numbered list of the covered files in a fixed order, and a
    version string. Only that core is parsed here; the rest is a
    statement of intent, and no assertion can be made about prose
    without inventing a second way to write it.
    """
    lines = text.splitlines()
    count: int | None = None
    files: list[str] = []
    version: str | None = None

    for index, line in enumerate(lines):
        stripped = line.strip().lstrip("#").strip()

        match = VERSION_RE.match(stripped)
        if match:
            version = match.group(1)

        match = COVERAGE_RE.search(stripped)
        if match:
            count = CN_NUMERALS.get(match.group(1))
            # The covered files are the numbered entries that follow, up to
            # the next section heading. Anything past that heading is a
            # different claim about a different thing.
            for follow in lines[index + 1 :]:
                entry = follow.strip().lstrip("#").strip()
                if entry.startswith("---"):
                    break
                match = ENTRY_RE.match(entry)
                if match:
                    files.append(match.group(2))
            break

    return count, files, version


def preimage_violations(
    text: str,
    declared: list[str],
    manifest_names: list[str],
) -> list[str]:
    """Every way the preimage spec can fail to match the published set.

    Returns an empty list when the spec, the criterion's declaration and
    the manifest all name the same files in the same order, and one
    message per defect otherwise.
    """
    count, files, version = _parse_preimage(text)
    violations: list[str] = []

    if version is None:
        violations.append("the preimage spec states no version")
    elif not version.startswith("nf-preimage-"):
        violations.append(
            f"the preimage spec states version {version!r}, which is not an nf-preimage version"
        )

    if count is None:
        violations.append("the preimage spec states no coverage count")
    if not files:
        violations.append("the preimage spec lists no covered files")

    if count is not None and files and count != len(files):
        violations.append(
            f"the preimage spec states it covers {count} file(s) but lists {len(files)} ({files})"
        )

    if files and declared and files != declared:
        violations.append(
            f"the preimage spec covers {files} but the criterion declares {declared}"
        )

    if files and manifest_names and files != manifest_names:
        violations.append(
            f"the preimage spec covers {files} but the manifest digests {manifest_names}"
        )

    return violations


def _declared_scope() -> list[str]:
    """Read criterion_digest_scope out of the criterion file."""
    lines = (FIXTURE_DIR / "criterion_v0_3.yaml").read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    in_scope = False
    for line in lines:
        if line.startswith("criterion_digest_scope:"):
            in_scope = True
            continue
        if in_scope:
            stripped = line.strip()
            if not stripped.startswith("- "):
                break
            out.append(stripped[2:].strip())
    return out


def _manifest_names() -> list[str]:
    """Read the file names listed in manifest.sha256, in manifest order."""
    raw = (FIXTURE_DIR / "manifest.sha256").read_text(encoding="utf-8")
    names = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = line.split("  ", 1)
        assert len(parts) == 2, f"manifest line is not digest + two spaces + name: {line!r}"
        names.append(parts[1].strip())
    return names


def test_the_published_preimage_spec_agrees_with_the_criterion_and_the_manifest() -> None:
    """The document that says what the digests mean must say it about them.

    This is the check that was missing. The criterion file and the fixture
    README both name PREIMAGE.md as the authority for the digest scope
    and both state that the count is machine-checked, so the spec was
    read by nobody. A spec that claimed a different file set, a different
    count or a different order passed the entire suite.
    """
    text = PREIMAGE_PATH.read_text(encoding="utf-8")
    declared = _declared_scope()
    manifest = _manifest_names()
    assert declared, "the criterion declares no digest scope"
    assert manifest, "the manifest digests no file"

    violations = preimage_violations(text, declared, manifest)
    assert not violations, (
        "the preimage spec does not agree with the published set:\n" + "\n".join(violations)
    )


def test_a_preimage_spec_that_drops_a_covered_file_is_caught() -> None:
    """Mutation proof: dropping a file from the coverage list must turn red."""
    text = PREIMAGE_PATH.read_text(encoding="utf-8")
    declared = _declared_scope()
    manifest = _manifest_names()
    assert not preimage_violations(text, declared, manifest), "the published spec must be clean to start from"

    mutated = text.replace("#   3. arms_ext_v0.3.jsonl\n", "")
    assert mutated != text, "the third covered file was not found, so the mutation did nothing"
    violations = preimage_violations(mutated, declared, manifest)
    assert any("covers" in v for v in violations), (
        f"dropping a covered file did not turn the check red; violations were: {violations}"
    )


def test_a_preimage_spec_that_miscounts_its_coverage_is_caught() -> None:
    """Mutation proof: a wrong coverage count must turn the check red."""
    text = PREIMAGE_PATH.read_text(encoding="utf-8")
    declared = _declared_scope()
    manifest = _manifest_names()
    assert not preimage_violations(text, declared, manifest), "the published spec must be clean to start from"

    mutated = text.replace("摘要覆盖三件", "摘要覆盖两件")
    assert mutated != text, "the coverage count was not found, so the mutation did nothing"
    violations = preimage_violations(mutated, declared, manifest)
    assert any("states it covers" in v for v in violations), (
        f"a wrong coverage count did not turn the check red; violations were: {violations}"
    )


def test_a_preimage_spec_that_renames_a_covered_file_is_caught() -> None:
    """Mutation proof: naming a file the criterion does not declare must turn red."""
    text = PREIMAGE_PATH.read_text(encoding="utf-8")
    declared = _declared_scope()
    manifest = _manifest_names()
    assert not preimage_violations(text, declared, manifest), "the published spec must be clean to start from"

    mutated = text.replace("#   2. arms.jsonl\n", "#   2. arms_v2.jsonl\n")
    assert mutated != text, "the second covered file was not found, so the mutation did nothing"
    violations = preimage_violations(mutated, declared, manifest)
    assert any("covers" in v for v in violations), (
        f"renaming a covered file did not turn the check red; violations were: {violations}"
    )


def test_a_preimage_spec_that_reorders_its_coverage_is_caught() -> None:
    """Mutation proof: the order is part of the spec, so a swap must turn red.

    The spec says the covered files are listed in a fixed order, and the
    manifest is in that order, so a reordered spec describes a different
    preimage even though it names the same three files.
    """
    text = PREIMAGE_PATH.read_text(encoding="utf-8")
    declared = _declared_scope()
    manifest = _manifest_names()
    assert not preimage_violations(text, declared, manifest), "the published spec must be clean to start from"

    mutated = text.replace(
        "#   1. criterion_v0_3.yaml\n#   2. arms.jsonl\n",
        "#   1. arms.jsonl\n#   2. criterion_v0_3.yaml\n",
    )
    assert mutated != text, "the first two covered files were not found, so the mutation did nothing"
    violations = preimage_violations(mutated, declared, manifest)
    assert any("covers" in v for v in violations), (
        f"reordering the covered files did not turn the check red; violations were: {violations}"
    )


def test_a_preimage_spec_with_no_version_is_caught() -> None:
    """Mutation proof: the version is the claim that the rule did not change.

    The whole point of the spec is to tell a reader apart two causes of a
    digest mismatch: the content changed, or the rule changed. A spec
    with no version cannot do that, so a spec with no version is caught.
    """
    text = PREIMAGE_PATH.read_text(encoding="utf-8")
    declared = _declared_scope()
    manifest = _manifest_names()
    assert not preimage_violations(text, declared, manifest), "the published spec must be clean to start from"

    mutated = re.sub(r"^# 预像版本:.*$", "", text, count=1, flags=re.MULTILINE)
    assert mutated != text, "the version line was not found, so the mutation did nothing"
    violations = preimage_violations(mutated, declared, manifest)
    assert any("no version" in v for v in violations), (
        f"removing the version did not turn the check red; violations were: {violations}"
    )
