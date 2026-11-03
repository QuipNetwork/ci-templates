"""Render the dependency gate report as text and as GitLab Code Quality JSON."""

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from dep_gate.models import Problem, ProblemKind

Mode = Literal["stable", "warn"]

_KIND_ORDER: tuple[ProblemKind, ...] = (
    "prerelease",
    "too-new",
    "unverifiable",
    "allowlist-mismatch",
)

_TITLES: dict[ProblemKind, str] = {
    "prerelease": "Prerelease dependencies",
    "too-new": "Dependencies published less than {n} days ago",
    "unverifiable": "Dependencies the gate could not verify",
    "allowlist-mismatch": "Allowlist entries whose commit does not match the registry",
}

_CURES: dict[ProblemKind, str] = {
    "prerelease": (
        "Pin a stable release. For a git dependency, pin a commit that a stable tag "
        'points to (`tag = "vX.Y.Z"`).'
    ),
    "too-new": (
        "Pin an older release, wait until the date shown, or add an entry to "
        "`.dependency-allowlist.toml` with the upstream source commit and a reason."
    ),
    "unverifiable": (
        "Rerun the job. If the problem stays, pin a registry release or a commit that a "
        "stable tag points to. For a registry release with no publish time, you can add "
        "an allowlist entry."
    ),
    "allowlist-mismatch": (
        "Correct the `commit` field to the upstream commit that the release was built from."
    ),
}


def _line(problem: Problem) -> str:
    dep = problem.dep
    manifests = ", ".join(problem.manifests)
    return f"{dep.ecosystem} {dep.name} {dep.version}  {problem.detail}  [{manifests}]"


def render_text(
    problems: Sequence[Problem],
    mode: Mode,
    tag: str | None,
    min_age_days: int,
    checked: int = 0,
) -> str:
    """Return the report text. checked is the number of distinct dependencies examined."""
    if not problems:
        return (
            f"Dependency gate passed: {checked} dependencies checked, none prerelease, "
            f"none newer than {min_age_days} days.\n"
        )
    if mode == "stable":
        header = (
            f"DEPENDENCY GATE FAILED for stable tag {tag or '(no tag)'}.\n"
            "A stable release must not ship prerelease dependencies or dependencies "
            f"published less than {min_age_days} days ago.\n"
            "Fix every problem below, then tag again.\n"
        )
    else:
        header = (
            f"WARNING: {len(problems)} dependency problem(s) found.\n"
            "This pipeline continues, but a stable release tag (for example v1.2.0) "
            "will FAIL until these are fixed.\n"
        )
    sections = [header]
    for kind in _KIND_ORDER:
        of_kind = [p for p in problems if p.kind == kind]
        if not of_kind:
            continue
        lines = [_TITLES[kind].format(n=min_age_days)]
        lines.extend(f"  {_line(p)}" for p in of_kind)
        lines.append(_CURES[kind])
        sections.append("\n".join(lines) + "\n")
    return "\n".join(sections)


def write_codequality(problems: Sequence[Problem], path: Path, mode: Mode = "warn") -> None:
    """Write GitLab Code Quality items. An empty list is written when there are no problems."""
    severity = "major" if mode == "stable" else "minor"
    items = []
    for p in problems:
        key = f"{p.dep.ecosystem}:{p.dep.name}:{p.dep.version}:{p.kind}"
        items.append(
            {
                "description": _line(p),
                "check_name": f"dep-gate/{p.kind}",
                "fingerprint": hashlib.sha256(key.encode()).hexdigest(),
                "severity": severity,
                "location": {"path": p.manifests[0], "lines": {"begin": 1}},
            }
        )
    path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")
