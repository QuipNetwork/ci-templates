"""Tests that the CI template stays in step with the package."""

import re
from pathlib import Path

import dep_gate
from dep_gate.versions import STABLE_TAG_PATTERN

TEMPLATE = Path(__file__).parent.parent / "templates" / "dependency-gate.yml"


def test_template_regex_matches_python_pattern() -> None:
    patterns = re.findall(r"CI_COMMIT_TAG =~ /(.*)/\s*$", TEMPLATE.read_text(), re.MULTILINE)
    assert len(patterns) == 2
    assert all(pattern == STABLE_TAG_PATTERN for pattern in patterns)


def test_template_image_tag_matches_package_version() -> None:
    match = re.search(r"^\s*image: \S+/dep-gate:(\S+)$", TEMPLATE.read_text(), re.MULTILINE)
    assert match is not None
    assert match.group(1) == f"v{dep_gate.__version__}"


def test_base_job_resets_inherited_scripts() -> None:
    """A project's ``default:`` scripts would run in the dep-gate image, which lacks their tools."""
    base = TEMPLATE.read_text().split("\ndependency-gate:")[0]
    assert re.search(r"^  before_script: \[\]$", base, re.MULTILINE)
    assert re.search(r"^  after_script: \[\]$", base, re.MULTILINE)
