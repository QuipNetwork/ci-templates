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


_RULE_START = re.compile(r"^(\s*)-(?:\s|$)")
_BRANCH_OR_MR = re.compile(
    r"CI_COMMIT_BRANCH|CI_MERGE_REQUEST_|CI_PIPELINE_SOURCE\s*==\s*[\"']merge_request_event[\"']"
)
_SCHEDULE = re.compile(r"CI_PIPELINE_SOURCE\s*==\s*[\"']schedule[\"']")
_ONLY_NON_TAG = frozenset(
    {
        "branches",
        "merge_requests",
        "external_pull_requests",
        "schedules",
        "pushes",
        "web",
        "api",
        "triggers",
        "pipelines",
        "chat",
    }
)
_ONLY_STRUCTURE = frozenset({"refs", "variables", "changes", "kubernetes"})


def _split_rules(text: str) -> list[str]:
    """Split the text of a ``rules:`` block into one string per list item."""
    lines = [line for line in text.splitlines() if line.strip()]
    starts = [_RULE_START.match(line) for line in lines]
    indents = [len(m.group(1)) for m in starts if m]
    if not indents:
        return []
    top = min(indents)
    items: list[list[str]] = []
    for line, match in zip(lines, starts, strict=True):
        if match and len(match.group(1)) == top:
            items.append([line])
        elif items:
            items[-1].append(line)
    return ["\n".join(item) for item in items]


def _rule_can_run_on_tag(rule: str) -> bool:
    """A rule can match a tag unless its ``if:`` limits it to branches, MRs, or schedules."""
    match = re.search(r"(?m)(?:^|[\s-])if:\s*(.*)$", rule)
    if match is None:
        return True  # A rule without an ``if:`` matches every pipeline.
    expression = match.group(1)
    if "CI_COMMIT_TAG" in expression:
        return True
    # A schedule test limits the rule only when no ``||`` offers another way to match.
    if _SCHEDULE.search(expression) and "||" not in expression:
        return False
    return not _BRANCH_OR_MR.search(expression)


def _only_can_run_on_tag(text: str) -> bool:
    entries = [
        token
        for token in re.split(r"[\s,\[\]{}:]+", text.replace("- ", " "))
        if token and token not in _ONLY_STRUCTURE
    ]
    if not entries:
        return True
    return any(entry not in _ONLY_NON_TAG for entry in entries)


def _runs_on_tag(job: dict[str, str]) -> bool:
    """True unless the job's ``rules`` or ``only`` limit it to branches or merge requests."""
    if "rules" in job:
        rules = _split_rules(job["rules"])
        return not rules or any(_rule_can_run_on_tag(rule) for rule in rules)
    if "only" in job:
        return _only_can_run_on_tag(job["only"])
    return True


def find_unguarded_jobs(merged: str) -> list[str]:
    """Return names of tag jobs that use ``needs`` without naming ``dependency-gate``.

    A job can run on a tag unless every rule limits it to branches or merge requests.
    Raises ConfigError when no job yields a property, so an unknown shape cannot pass.
    """
    jobs = _split_jobs(merged)
    if not any(jobs.values()):
        raise ConfigError("cannot parse merged YAML: no job properties found")
    unguarded = []
    for name, job in jobs.items():
        if name.startswith(".") or name in GATE_JOBS or name in _RESERVED:
            continue
        if "needs" in job and _runs_on_tag(job) and not _GATE_NAME.search(job["needs"]):
            unguarded.append(name)
    return unguarded
