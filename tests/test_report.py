"""Tests for the text and Code Quality reports."""

import hashlib
import json
from pathlib import Path

from dep_gate.models import Dep, Problem, ProblemKind
from dep_gate.report import render_text, write_codequality

STABLE_HEADER = (
    "DEPENDENCY GATE FAILED for stable tag v1.2.0.\n"
    "A stable release must not ship prerelease dependencies or dependencies published "
    "less than 7 days ago.\n"
    "Fix every problem below, then tag again.\n"
)
WARN_HEADER = (
    "WARNING: 2 dependency problem(s) found.\n"
    "This pipeline continues, but a stable release tag (for example v1.2.0) "
    "will FAIL until these are fixed.\n"
)


def problem(
    kind: ProblemKind = "prerelease",
    name: str = "hashsigs-rs",
    version: str = "0.2.1-rc6",
    manifests: tuple[str, ...] = ("Cargo.lock",),
) -> Problem:
    dep = Dep("cargo", name, version, manifests[0])
    return Problem(dep, kind, "detail text", manifests)


def test_stable_header_exact() -> None:
    text = render_text([problem()], "stable", "v1.2.0", 7)
    assert text.startswith(STABLE_HEADER)


def test_stable_header_without_tag() -> None:
    text = render_text([problem()], "stable", None, 7)
    assert text.startswith("DEPENDENCY GATE FAILED for stable tag (no tag).\n")


def test_warn_header_exact() -> None:
    text = render_text([problem(), problem(name="other")], "warn", None, 7)
    assert text.startswith(WARN_HEADER)


def test_sections_only_for_present_kinds() -> None:
    text = render_text([problem("prerelease"), problem("too-new", "x", "1.0.0")], "warn", None, 3)
    assert "Prerelease dependencies\n" in text
    assert "Dependencies published less than 3 days ago\n" in text
    assert "could not verify" not in text
    assert "Allowlist entries" not in text
    assert "  cargo hashsigs-rs 0.2.1-rc6  detail text  [Cargo.lock]\n" in text
    assert "Pin a stable release." in text
    assert "wait until the date shown" in text


def test_unverifiable_title_and_cure() -> None:
    text = render_text([problem("unverifiable")], "warn", None, 7)
    assert "Dependencies the gate could not verify\n" in text
    assert (
        "Rerun the job. If the problem stays, pin a registry release or a commit that a "
        "stable tag points to. For a registry release with no publish time, you can add "
        "an allowlist entry."
    ) in text


def test_manifests_joined() -> None:
    text = render_text([problem(manifests=("a.lock", "b.lock"))], "warn", None, 7)
    assert "[a.lock, b.lock]" in text


def test_pass_line() -> None:
    text = render_text([], "stable", "v1.0.0", 7, checked=12)
    assert text == (
        "Dependency gate passed: 12 dependencies checked, none prerelease, "
        "none newer than 7 days.\n"
    )


def test_codequality_schema_and_fingerprint_stable(tmp_path: Path) -> None:
    path = tmp_path / "cq.json"
    write_codequality([problem(manifests=("a.lock", "b.lock"))], path, "stable")
    first = path.read_text()
    write_codequality([problem(manifests=("a.lock", "b.lock"))], path, "stable")
    assert path.read_text() == first
    [item] = json.loads(first)
    assert item["check_name"] == "dep-gate/prerelease"
    assert item["severity"] == "major"
    assert item["location"] == {"path": "a.lock", "lines": {"begin": 1}}
    assert item["description"] == "cargo hashsigs-rs 0.2.1-rc6  detail text  [a.lock, b.lock]"
    expected = hashlib.sha256(b"cargo:hashsigs-rs:0.2.1-rc6:prerelease").hexdigest()
    assert item["fingerprint"] == expected


def test_codequality_warn_severity_and_empty(tmp_path: Path) -> None:
    path = tmp_path / "cq.json"
    write_codequality([problem()], path, "warn")
    assert json.loads(path.read_text())[0]["severity"] == "minor"
    write_codequality([], path, "warn")
    assert json.loads(path.read_text()) == []
