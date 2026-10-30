"""Tests for the dep-gate command line. No test makes a network call."""

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from dep_gate import cli, policy
from dep_gate.models import Dep, Problem

CAPTURED: dict[str, Any] = {}


def make_problem() -> Problem:
    return Problem(Dep("cargo", "x", "1.0.0-rc1", "Cargo.lock"), "prerelease", "d", ("Cargo.lock",))


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> list[Problem]:
    """Replace the network factory and the policy. Returns the list of problems to report."""
    problems: list[Problem] = []
    CAPTURED.clear()

    def build(cache_dir: Path, now: datetime, min_age: timedelta) -> tuple[Any, Any]:
        CAPTURED["now"] = now
        CAPTURED["min_age"] = min_age
        return object(), object()

    def evaluate(*args: Any, **kwargs: Any) -> list[Problem]:
        return list(problems)

    monkeypatch.setattr(cli, "_build_registry", build)
    monkeypatch.setattr(policy, "evaluate", evaluate)
    for var in ("CI_COMMIT_TAG", "CI_PIPELINE_CREATED_AT", "DEP_GATE_MIN_AGE_DAYS"):
        monkeypatch.delenv(var, raising=False)
    return problems


def run(repo: Path, tmp_path: Path, *extra: str) -> int:
    argv: Sequence[str] = [
        "check",
        "--repo",
        str(repo),
        "--report-dir",
        str(tmp_path / "out" / "report"),
        "--cache-dir",
        str(tmp_path / "cache"),
        *extra,
    ]
    return cli.main(argv)


def test_auto_mode_stable_on_stable_tag(
    git_repo: Path, tmp_path: Path, fakes: list[Problem], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_COMMIT_TAG", "v0.3.0")
    fakes.append(make_problem())
    assert run(git_repo, tmp_path) == 1
    text = (tmp_path / "out" / "report" / "report.txt").read_text()
    assert text.startswith("DEPENDENCY GATE FAILED for stable tag v0.3.0.")
    severity = json.loads((tmp_path / "out" / "report" / "codequality.json").read_text())
    assert severity[0]["severity"] == "major"


def test_auto_mode_warn_on_rc_tag_and_no_tag(
    git_repo: Path,
    tmp_path: Path,
    fakes: list[Problem],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fakes.append(make_problem())
    assert run(git_repo, tmp_path) == 1
    assert capsys.readouterr().out.startswith("WARNING: 1 dependency problem(s) found.")
    monkeypatch.setenv("CI_COMMIT_TAG", "v0.3.0-rc1")
    assert run(git_repo, tmp_path) == 1
    assert capsys.readouterr().out.startswith("WARNING:")


def test_mode_stable_without_tag(git_repo: Path, tmp_path: Path, fakes: list[Problem]) -> None:
    fakes.append(make_problem())
    assert run(git_repo, tmp_path, "--mode", "stable") == 1
    assert "stable tag (no tag)" in (tmp_path / "out" / "report" / "report.txt").read_text()


def test_exit_1_on_problems_both_modes(
    git_repo: Path, tmp_path: Path, fakes: list[Problem]
) -> None:
    fakes.append(make_problem())
    assert run(git_repo, tmp_path, "--mode", "stable") == 1
    assert run(git_repo, tmp_path, "--mode", "warn") == 1


def test_exit_0_clean(
    git_repo: Path,
    tmp_path: Path,
    fakes: list[Problem],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(git_repo, tmp_path) == 0
    assert capsys.readouterr().out.startswith("Dependency gate passed: 0 dependencies checked")
    report = tmp_path / "out" / "report"
    assert json.loads((report / "codequality.json").read_text()) == []
    assert (report / "report.txt").read_text().startswith("Dependency gate passed")


def test_exit_2_on_bad_allowlist(
    git_repo: Path,
    tmp_path: Path,
    fakes: list[Problem],
    capsys: pytest.CaptureFixture[str],
) -> None:
    (git_repo / ".dependency-allowlist.toml").write_text("allow = 3\n")
    assert run(git_repo, tmp_path) == 2
    assert "allow must be an array" in capsys.readouterr().err


def test_exit_2_on_unexpected_error(
    git_repo: Path,
    tmp_path: Path,
    fakes: list[Problem],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def boom(*args: Any, **kwargs: Any) -> list[Problem]:
        raise RuntimeError("boom")

    monkeypatch.setattr(policy, "evaluate", boom)
    assert run(git_repo, tmp_path) == 2
    assert "Traceback" in capsys.readouterr().err


def test_exit_2_on_bad_now(git_repo: Path, tmp_path: Path, fakes: list[Problem]) -> None:
    assert run(git_repo, tmp_path, "--now", "yesterday") == 2


def test_now_from_ci_pipeline_created_at(
    git_repo: Path, tmp_path: Path, fakes: list[Problem], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI_PIPELINE_CREATED_AT", "2026-10-01T12:00:00Z")
    assert run(git_repo, tmp_path) == 0
    assert CAPTURED["now"] == datetime.fromisoformat("2026-10-01T12:00:00+00:00")


def test_min_age_from_env(
    git_repo: Path, tmp_path: Path, fakes: list[Problem], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEP_GATE_MIN_AGE_DAYS", "3")
    assert run(git_repo, tmp_path) == 0
    assert CAPTURED["min_age"] == timedelta(days=3)


def test_default_subcommand_is_check(
    git_repo: Path,
    fakes: list[Problem],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--repo", str(git_repo), "--cache-dir", str(tmp_path / "c")]) == 0
    assert (tmp_path / "dep-gate-report" / "report.txt").exists()


@pytest.mark.parametrize("value", ["0", "-3", "abc", "1.5"])
def test_min_age_flag_must_be_positive_integer(
    git_repo: Path, tmp_path: Path, fakes: list[Problem], value: str
) -> None:
    assert run(git_repo, tmp_path, "--min-age-days", value) == 2


@pytest.mark.parametrize("value", ["0", "-3", "abc"])
def test_min_age_env_must_be_positive_integer(
    git_repo: Path,
    tmp_path: Path,
    fakes: list[Problem],
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    monkeypatch.setenv("DEP_GATE_MIN_AGE_DAYS", value)
    assert run(git_repo, tmp_path) == 2
