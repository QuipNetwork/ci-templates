"""Find CI jobs that could run on a tag before the dependency gate passes.

A job with a ``needs:`` list starts as soon as its listed jobs finish, so stage
order no longer holds it behind the ``.pre`` stage. Such a job must also need
``dependency-gate``. The input is the merged YAML from the GitLab CI lint API,
which is block style, so a line scanner is enough.
"""

import re

from dep_gate.models import ConfigError

GATE_JOBS = frozenset({"dependency-gate", "dependency-report"})
_RESERVED = frozenset(
    {
        "default",
        "stages",
        "variables",
        "workflow",
        "include",
        "image",
        "services",
        "cache",
        "before_script",
        "after_script",
    }
)
_JOB_KEY = re.compile(r"""^(?:"([^"]+)"|'([^']+)'|(\S.*?)):(?:\s|$)""")
_PROPERTY_KEY = re.compile(r"^  ([A-Za-z_][\w-]*):(?:\s+(.*))?$")
_GATE_NAME = re.compile(r"(?<![\w.-])dependency-gate(?![\w.-])")
_TAGS_WORD = re.compile(r"(?<![\w.-])tags(?![\w.-])")


def _split_jobs(merged: str) -> dict[str, dict[str, str]]:
    """Map each top-level key to its two-space-indented properties and their text."""
    jobs: dict[str, dict[str, str]] = {}
    job: dict[str, str] | None = None
    prop: str | None = None
    for line in merged.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            match = _JOB_KEY.match(line)
            job, prop = None, None
            if match and not line.startswith(("-", "---")):
                name = match.group(1) or match.group(2) or match.group(3)
                job = jobs.setdefault(name, {})
            continue
        if job is None:
            continue
        match = _PROPERTY_KEY.match(line)
        if match:
            prop = match.group(1)
            job[prop] = match.group(2) or ""
        elif prop is not None:
            job[prop] += "\n" + line
    return jobs


def _runs_on_tag(job: dict[str, str]) -> bool:
    return "CI_COMMIT_TAG" in job.get("rules", "") or bool(_TAGS_WORD.search(job.get("only", "")))


def find_unguarded_jobs(merged: str) -> list[str]:
    """Return names of tag jobs that use ``needs`` without naming ``dependency-gate``.

    Raises ConfigError when the input holds no top-level keys.
    """
    jobs = _split_jobs(merged)
    if not jobs:
        raise ConfigError("merged YAML holds no top-level keys")
    unguarded = []
    for name, job in jobs.items():
        if name.startswith(".") or name in GATE_JOBS or name in _RESERVED:
            continue
        if "needs" in job and _runs_on_tag(job) and not _GATE_NAME.search(job["needs"]):
            unguarded.append(name)
    return unguarded
