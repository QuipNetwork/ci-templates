"""Tests for scripts/audit-tag-pipelines.sh with a fake glab on PATH."""

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts" / "audit-tag-pipelines.sh"

FAKE_GLAB = """#!/usr/bin/env bash
case "$*" in
  *groups/*) printf '[{"id": 7, "path_with_namespace": "g/app", "default_branch": "main"}]' ;;
  *ci/lint*) printf '%s' "$LINT_RESPONSE" ;;
  *) exit 1 ;;
esac
"""


def run_audit(tmp_path: Path, lint_response: str) -> subprocess.CompletedProcess[str]:
    glab = tmp_path / "glab"
    glab.write_text(FAKE_GLAB)
    glab.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    env["LINT_RESPONSE"] = lint_response
    return subprocess.run(
        ["bash", str(SCRIPT), "g"], env=env, capture_output=True, text=True, check=False
    )


def test_lint_response_without_merged_yaml_is_an_error(tmp_path: Path) -> None:
    result = run_audit(tmp_path, '{"valid": false, "errors": ["boom"]}')
    assert result.stdout == "ERROR  g/app: lint returned no merged_yaml\n"
    assert result.returncode == 1


def test_project_without_the_gate_is_skipped(tmp_path: Path) -> None:
    result = run_audit(tmp_path, '{"merged_yaml": "build:\\n  script: make\\n"}')
    assert result.stdout == ""
    assert result.returncode == 0
