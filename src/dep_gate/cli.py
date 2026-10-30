"""The dep-gate command line."""

import argparse
import os
import sys
import traceback
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from dep_gate import lockfiles, policy
from dep_gate.gitremote import GitRemote
from dep_gate.http import UrllibHttp
from dep_gate.models import ConfigError, Dep
from dep_gate.registries import Registry
from dep_gate.report import Mode, render_text, write_codequality
from dep_gate.versions import is_stable_tag

DEFAULT_MIN_AGE_DAYS = 7


def _build_registry(
    cache_dir: Path, now: datetime, min_age: timedelta
) -> tuple[Registry, GitRemote]:
    """Create the network-backed registry and git remote. Tests replace this."""
    http = UrllibHttp()
    git = GitRemote(http)
    return Registry(http, git, cache_dir, now, min_age), git


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dep-gate", description="Dependency stability gate.")
    sub = parser.add_subparsers(dest="command")
    check = sub.add_parser("check", help="check dependencies (the default)")
    check.add_argument("--repo", type=Path, default=Path("."))
    check.add_argument("--mode", choices=["auto", "stable", "warn"], default="auto")
    check.add_argument("--min-age-days", type=int, default=None)
    check.add_argument("--allowlist", type=Path, default=None)
    check.add_argument("--report-dir", type=Path, default=Path("dep-gate-report"))
    check.add_argument("--cache-dir", type=Path, default=Path(".dep-gate-cache"))
    check.add_argument("--now", default=None)
    return parser


def _parse_now(value: str | None) -> datetime:
    text = value or os.environ.get("CI_PIPELINE_CREATED_AT")
    if not text:
        return datetime.now(UTC)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as error:
        raise ConfigError(f"invalid time {text!r}: {error}") from error
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _min_age_days(value: int | None) -> int:
    if value is not None:
        return value
    text = os.environ.get("DEP_GATE_MIN_AGE_DAYS", "")
    if not text:
        return DEFAULT_MIN_AGE_DAYS
    try:
        return int(text)
    except ValueError as error:
        raise ConfigError(f"invalid DEP_GATE_MIN_AGE_DAYS {text!r}") from error


def _resolve_mode(requested: str, tag: str | None) -> Mode:
    if requested == "stable":
        return "stable"
    if requested == "warn":
        return "warn"
    return "stable" if tag and is_stable_tag(tag) else "warn"


def _check(args: argparse.Namespace) -> int:
    repo: Path = args.repo
    tag = os.environ.get("CI_COMMIT_TAG") or None
    mode = _resolve_mode(args.mode, tag)
    days = _min_age_days(args.min_age_days)
    min_age = timedelta(days=days)
    now = _parse_now(args.now)
    allowlist_path: Path = args.allowlist or repo / ".dependency-allowlist.toml"
    allowlist = policy.load_allowlist(allowlist_path)
    first_party = policy.load_first_party()

    deps: list[Dep] = []
    for path in lockfiles.discover(repo):
        deps.extend(lockfiles.parse(repo, path))

    registry, git = _build_registry(args.cache_dir, now, min_age)
    problems = policy.evaluate(deps, registry, git, first_party, allowlist, now, min_age)

    checked = len({(d.ecosystem, d.name, d.version) for d in deps})
    text = render_text(problems, mode, tag, days, checked=checked)
    report_dir: Path = args.report_dir
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "report.txt").write_text(text, encoding="utf-8")
    write_codequality(problems, report_dir / "codequality.json", mode)
    sys.stdout.write(text)
    return 1 if problems else 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line. Returns the exit code."""
    args_in = list(sys.argv[1:] if argv is None else argv)
    if not args_in or (args_in[0].startswith("-") and args_in[0] not in ("-h", "--help")):
        args_in.insert(0, "check")
    try:
        args = _build_parser().parse_args(args_in)
        return _check(args)
    except ConfigError as error:
        sys.stderr.write(f"error: {error}\n")
        return 2
    except Exception:
        traceback.print_exc()
        return 2
