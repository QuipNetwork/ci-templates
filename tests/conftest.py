"""Shared pytest fixtures."""

import subprocess
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

_GIT_IDENTITY = ["-c", "user.name=test", "-c", "user.email=test@example.com"]


def run_git(repo: Path, *args: str) -> None:
    """Run a git command in repo, failing the test on a non-zero exit."""
    subprocess.run(["git", "-C", str(repo), *_GIT_IDENTITY, *args], check=True, capture_output=True)


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """An empty git repository with one commit."""
    run_git(tmp_path, "init", "-q")
    run_git(tmp_path, "commit", "-q", "--allow-empty", "-m", "init")
    return tmp_path
