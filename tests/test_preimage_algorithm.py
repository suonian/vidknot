"""The preimage spec declares the digest algorithm, and nothing read it.

PREIMAGE.md is named the single authority for the digest preimage by the
criterion file and by the fixture README. The guard for the scope opens
that file and checks three of its claims: the coverage count, the covered
files with their order, and the preimage version. The file states more
than that, and the rest of it had no consumer.

One of those unconsumed claims decides what the published digests *mean*:

    # 摘要算法: SHA-256。

The manifest is digested with sha256 over the raw bytes on disk, and the
four digests are published. So the authority for the preimage could say
the digests are SHA-512, and the whole suite would stay green: the
manifest digests are computed the way the code computes them, and nothing
ever compared that against what the file claims. The published digests
stay byte-identical while the document that says what they mean says
something else, and a reader who follows the document computes a number
that is not the one we published.

This is the same shape as the scope gap, one level down. Closing the scope
made the file be opened; this makes every machine-readable claim in it
have a consumer. A guard that reads three of the four claims is still
leaving the fourth one a declaration.

The comparison is a pure function so the check can be proven to go red on
a drifted spec rather than only ever confirming a right one.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "agent_reliability"
PREIMAGE_PATH = FIXTURE_DIR / "PREIMAGE.md"

# The algorithm the manifest is actually digested with. This is the
# implementation's own choice, written down here so the spec can be
# compared with it instead of only with itself. Two declarations that
# agree by coincidence are still two declarations.
IMPLEMENTED_ALGORITHM = "sha256"

ALGORITHM_RE = re.compile(r"^摘要算法:\s*([A-Za-z0-9\-]+)[。.]?$")


def _normalise(name: str) -> str:
    """Fold the spellings of an algorithm name into one form."""
    return name.strip().lower().replace("-", "").replace("_", "")


def declared_algorithm(text: str) -> str | None:
    """Read the digest algorithm the spec declares, or None if it declares none.

    The spec is prose with a machine-readable core, and this is the core:
    one line naming the algorithm. Only that line is read here, because no
    assertion can be made about prose without inventing a second way to
    write it.
    """
    for line in text.splitlines():
        stripped = line.strip().lstrip("#").strip()
        match = ALGORITHM_RE.match(stripped)
        if match:
            return match.group(1)
    return None


def algorithm_violations(
    text: str,
    implemented: str = IMPLEMENTED_ALGORITHM,
) -> list[str]:
    """Every way the spec's algorithm claim can fail to hold up.

    Returns an empty list when the spec names the algorithm the artifacts
    are actually digested with, and one message per defect otherwise.
    """
    violations: list[str] = []
    declared = declared_algorithm(text)
    if declared is None:
        violations.append("the preimage spec states no digest algorithm")
    elif _normalise(declared) != _normalise(implemented):
        violations.append(
            "the preimage spec declares %s but the manifest is digested with %s"
            % (declared, implemented)
        )
    return violations


def test_the_published_preimage_spec_declares_the_algorithm_the_manifest_uses() -> None:
    """The document that says what the digests mean must say it about them.

    The manifest is digested with sha256 over the bytes on disk. If the
    spec names a different algorithm, then the published digests and the
    document that defines them disagree, and a reader following the
    document cannot reproduce what we published. That disagreement must
    turn a check red rather than sit there as a sentence.
    """
    text = PREIMAGE_PATH.read_text(encoding="utf-8")

    violations = algorithm_violations(text)
    assert not violations, (
        "the preimage spec does not agree with the artifacts it describes:\n"
        + "\n".join(violations)
    )


def test_a_preimage_spec_that_declares_a_different_algorithm_is_caught() -> None:
    """Mutation proof: naming another algorithm must turn the check red."""
    text = PREIMAGE_PATH.read_text(encoding="utf-8")
    assert not algorithm_violations(text), "the published spec must be clean to start from"

    mutated = text.replace("摘要算法: SHA-256", "摘要算法: SHA-512")
    assert mutated != text, "the declared algorithm was not found, so the mutation did nothing"
    violations = algorithm_violations(mutated)
    assert any("declares SHA-512" in v for v in violations), (
        f"declaring another algorithm did not turn the check red; violations were: {violations}"
    )


def test_a_preimage_spec_that_declares_no_algorithm_is_caught() -> None:
    """Mutation proof: a spec that states no algorithm must not pass.

    A spec with no algorithm cannot tell a reader how to reproduce the
    digests, so it is the same defect as a spec that states the wrong
    one: the document does not carry the claim it is named for.
    """
    text = PREIMAGE_PATH.read_text(encoding="utf-8")
    assert not algorithm_violations(text), "the published spec must be clean to start from"

    mutated = re.sub(r"^# 摘要算法:.*$", "", text, count=1, flags=re.MULTILINE)
    assert mutated != text, "the algorithm line was not found, so the mutation did nothing"
    violations = algorithm_violations(mutated)
    assert any("states no digest algorithm" in v for v in violations), (
        f"removing the declared algorithm did not turn the check red; violations were: {violations}"
    )
