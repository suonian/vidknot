"""The preimage spec declares how the independent digest is computed.

PREIMAGE.md is named the single authority for the digest preimage by the
criterion file and by the fixture README. It states nine machine-readable
claims, and two guards now read three of them: the coverage count with
the file names and their order, the preimage version, and the algorithm
the three published files are digested with.

The claim that defines the independent digest -- the digest of the
manifest file's own bytes, which is the fourth published number -- was
still only a sentence. Nothing compared it against the algorithm the
published independent digest was actually produced with, and nothing
recomputed that published number from the manifest at all: it appeared in
the fixture README as a number, and the README is read by nobody.

So the authority could say the independent digest is SHA-512 while the
manifest was digested with SHA-256, and the whole suite would stay
green: the manifest's own digest is not in any published artifact, so
nothing that runs would notice. The published independent digest would
stay byte-identical while the document that says what it means says
something else, and a reader who follows the document computes a number
that is not the one we published.

This is the same shape as the algorithm gap one level down, and one
level out: the scope guard made the file be opened, the algorithm guard
made one of its claims have a consumer, and this makes the claim that
decides the fourth published number have one.

The comparisons are pure functions so the checks can be proven to go red
on a drifted spec rather than only ever confirming a right one.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "agent_reliability"
PREIMAGE_PATH = FIXTURE_DIR / "PREIMAGE.md"
MANIFEST_PATH = FIXTURE_DIR / "manifest.sha256"
FIXTURE_README_PATH = FIXTURE_DIR / "README.md"

# The algorithm the independent digest is actually produced with. This is
# the implementation's own choice, written down here so the spec can be
# compared with it instead of only with itself. Two declarations that
# agree by coincidence are still two declarations.
IMPLEMENTED_ALGORITHM = "sha256"

# The line the spec states the independent digest on: the digest of the
# manifest file's own bytes.
INDEPENDENT_RE = re.compile(r"^独立摘要\s*=\s*该清单文件自身字节的\s*([A-Za-z0-9\-]+)")

# The fixture README publishes the independent digest as a number. That
# number is the fourth published artifact, so it is a claim and not a
# caption.
PUBLISHED_RE = re.compile(r"独立摘要\s*\(`manifest\.sha256`\)\s*—\s*`([0-9a-f]{64})`")


def _normalise(name: str) -> str:
    """Fold the spellings of an algorithm name into one form."""
    return name.strip().lower().replace("-", "").replace("_", "")


def declared_independent_algorithm(text: str) -> str | None:
    """Read the algorithm the spec declares for the independent digest.

    The spec is prose with a machine-readable core, and this is the core:
    one line naming the algorithm the manifest's own bytes are digested
    with. Only that line is read here, because no assertion can be made
    about prose without inventing a second way to write it.
    """
    for line in text.splitlines():
        stripped = line.strip().lstrip("#").strip()
        match = INDEPENDENT_RE.match(stripped)
        if match:
            return match.group(1)
    return None


def independent_algorithm_violations(
    text: str,
    implemented: str = IMPLEMENTED_ALGORITHM,
) -> list[str]:
    """Every way the spec's independent-digest claim can fail to hold up.

    Returns an empty list when the spec names the algorithm the
    independent digest is actually produced with, and one message per
    defect otherwise.
    """
    violations: list[str] = []
    declared = declared_independent_algorithm(text)
    if declared is None:
        violations.append("the preimage spec states no independent digest algorithm")
    elif _normalise(declared) != _normalise(implemented):
        violations.append(
            "the preimage spec declares the independent digest as %s but the manifest is digested with %s"
            % (declared, implemented)
        )
    return violations


def _manifest_digest() -> str:
    """The independent digest, computed from the manifest's own bytes."""
    return hashlib.sha256(MANIFEST_PATH.read_bytes()).hexdigest()


def published_independent_digest_violations(readme_text: str, actual: str) -> list[str]:
    """Every way the published independent digest can fail to match.

    The number is published, so a reader takes it for the digest of the
    manifest they are holding. If it is stale, or was never the manifest's
    digest at all, the reader checks it against their own bytes and gets
    a contradiction they cannot resolve.
    """
    violations: list[str] = []

    match = PUBLISHED_RE.search(readme_text)
    if match is None:
        violations.append("the fixture README publishes no independent digest")
        return violations

    published = match.group(1)
    if published != actual:
        violations.append(
            "the fixture README publishes the independent digest %s but the manifest hashes to %s"
            % (published, actual)
        )
    return violations


def test_the_published_preimage_spec_declares_the_independent_digest_algorithm() -> None:
    """The document that says what the digests mean must say it about them.

    The manifest is digested with sha256 over its own bytes, and that
    digest is the fourth number we publish. If the spec names a
    different algorithm, then the published number and the document that
    defines it disagree, and a reader following the document cannot
    reproduce what we published. That disagreement must turn a check red
    rather than sit there as a sentence.
    """
    text = PREIMAGE_PATH.read_text(encoding="utf-8")

    violations = independent_algorithm_violations(text)
    assert not violations, (
        "the preimage spec does not agree with the artifacts it describes:\n"
        + "\n".join(violations)
    )


def test_a_preimage_spec_that_declares_a_different_independent_algorithm_is_caught() -> None:
    """Mutation proof: naming another algorithm must turn the check red.

    This is the gap itself. The published independent digest stays
    byte-identical while the document says the manifest was digested
    with something else, so a reader computes a number that is not the
    one we published, and nothing in the suite notices.
    """
    text = PREIMAGE_PATH.read_text(encoding="utf-8")
    assert not independent_algorithm_violations(text), "the published spec must be clean to start from"

    mutated = text.replace("独立摘要 = 该清单文件自身字节的 SHA-256", "独立摘要 = 该清单文件自身字节的 SHA-512")
    assert mutated != text, "the declared algorithm was not found, so the mutation did nothing"
    violations = independent_algorithm_violations(mutated)
    assert any("declares the independent digest as SHA-512" in v for v in violations), (
        f"declaring another algorithm did not turn the check red; violations were: {violations}"
    )


def test_a_preimage_spec_that_declares_no_independent_algorithm_is_caught() -> None:
    """Mutation proof: a spec that states no algorithm must not pass.

    A spec with no algorithm cannot tell a reader how to reproduce the
    independent digest, so it is the same defect as a spec that states
    the wrong one: the document does not carry the claim it is named for.
    """
    text = PREIMAGE_PATH.read_text(encoding="utf-8")
    assert not independent_algorithm_violations(text), "the published spec must be clean to start from"

    mutated = re.sub(r"^# 独立摘要 =.*$", "", text, count=1, flags=re.MULTILINE)
    assert mutated != text, "the algorithm line was not found, so the mutation did nothing"
    violations = independent_algorithm_violations(mutated)
    assert any("states no independent digest algorithm" in v for v in violations), (
        f"removing the declared algorithm did not turn the check red; violations were: {violations}"
    )


def test_the_published_independent_digest_is_the_manifests_own_digest() -> None:
    """The fourth published number must be the digest of the manifest.

    It is published so a reader can check it against the manifest they
    are holding. If it is not that digest, the reader checks it and gets
    a contradiction, and nothing in the suite notices because the number
    lives in a document nobody reads back.
    """
    readme = FIXTURE_README_PATH.read_text(encoding="utf-8")

    violations = published_independent_digest_violations(readme, _manifest_digest())
    assert not violations, (
        "the published independent digest does not match the manifest:\n"
        + "\n".join(violations)
    )


def test_a_published_independent_digest_that_is_stale_is_caught() -> None:
    """Mutation proof: a published number that is not the digest goes red.

    The number is copied into the README by hand, so it drifts the way
    any hand-copied number drifts: silently, and without turning
    anything red until something reads it back.
    """
    readme = FIXTURE_README_PATH.read_text(encoding="utf-8")
    actual = _manifest_digest()
    assert not published_independent_digest_violations(readme, actual), (
        "the published document must be clean to start from"
    )

    stale = "0" * 64
    assert stale != actual, "the stale digest must differ from the real one"
    violations = published_independent_digest_violations(readme, stale)
    assert any("but the manifest hashes to" in v for v in violations), (
        f"a stale published independent digest did not turn the check red; violations were: {violations}"
    )
