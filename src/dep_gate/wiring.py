"""Find CI jobs that could run on a tag before the dependency gate passes.

A job with a ``needs:`` list starts as soon as its listed jobs finish, so stage
order no longer holds it behind the ``.pre`` stage. Such a job must also need
``dependency-gate``. A job in the gate's stage or an earlier one runs before the
gate finishes, so it must need the gate too. The input is the merged YAML from
the GitLab CI lint API, which is block style, so a line scanner is enough.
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
_NESTED_RULE_START = re.compile(r"^\s*-\s+-(?:\s|$)")
_WHEN_NEVER = re.compile(r"""when:\s*["']?never["']?\s*""")
_NON_TAG_VARIABLE = re.compile(r"\$(CI_COMMIT_BRANCH|CI_MERGE_REQUEST_\w+)")
_NON_TAG_SOURCE = re.compile(r"""["'](merge_request_event|schedule)["']""")
_SOURCE_VARIABLE = "$CI_PIPELINE_SOURCE"
_EMPTY = frozenset({"null", '""', "''"})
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
    rules = []
    for item in items:
        # A nested list (from ``!reference``) starts with ``- -``; split it into its own rules.
        if _NESTED_RULE_START.match(item[0]):
            rules.extend(_split_rules("\n".join([item[0].replace("-", " ", 1), *item[1:]])))
        else:
            rules.append("\n".join(item))
    return rules


def _is_when_never(rule: str) -> bool:
    """True when the rule's own ``when`` key, not a key nested under it, is ``never``."""
    first, *rest = rule.splitlines()
    marker = re.match(r"^(\s*-\s+)(.*)$", first)
    if marker is None:
        return False
    column = len(marker.group(1))
    lines = [
        marker.group(2),
        *(line[column:] for line in rest if len(line) - len(line.lstrip()) == column),
    ]
    return any(_WHEN_NEVER.fullmatch(line) for line in lines)


def _unquote(expression: str) -> str:
    """Remove the quotes that wrap a whole YAML scalar, and the escapes inside it."""
    quote = expression[:1]
    if quote in ("'", '"') and expression.endswith(quote) and len(expression) > 1:
        inner = expression[1:-1]
        if not re.search(rf"(?<!\\){quote}", inner):
            return inner.replace(f"\\{quote}", quote)
    return expression


def _is_non_tag_term(term: str) -> bool:
    """True for a positive branch, merge request, or schedule test, which a tag never meets."""
    term = term.strip()
    if _NON_TAG_VARIABLE.fullmatch(term):
        return True
    match = re.fullmatch(r"(.+?)\s*(==|=~)\s*(.+)", term)
    if match is None:
        return False
    left, operator, right = (group.strip() for group in match.groups())
    # Only == is symmetric; the regex of =~ always sits on the right.
    sides = [(left, right), (right, left)] if operator == "==" else [(left, right)]
    for variable, other in sides:
        if other in _EMPTY:
            continue
        if _NON_TAG_VARIABLE.fullmatch(variable):
            return True
        if variable == _SOURCE_VARIABLE and _NON_TAG_SOURCE.fullmatch(other):
            return operator == "=="
    return False


def _rule_can_run_on_tag(rule: str) -> bool:
    """A rule can match a tag unless every way its ``if:`` is true needs a non-tag pipeline."""
    match = re.search(r"(?m)(?:^|[\s-])if:\s*(.*)$", rule)
    if match is None:
        return True  # A rule without an ``if:`` matches every pipeline.
    expression = _unquote(match.group(1).strip())
    if "CI_COMMIT_TAG" in expression or "(" in expression:
        return True  # Parentheses are not parsed, so assume the worst.
    return any(
        not any(_is_non_tag_term(term) for term in alternative.split("&&"))
        for alternative in expression.split("||")
    )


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
        # A ``when: never`` rule stops the job, so it cannot start one on a tag.
        return not rules or any(
            _rule_can_run_on_tag(rule) for rule in rules if not _is_when_never(rule)
        )
    if "only" in job:
        return _only_can_run_on_tag(job["only"])
    return True


def _stage(job: dict[str, str]) -> str:
    """The job's stage. A job with no ``stage`` runs in GitLab's default, ``test``."""
    return job.get("stage", "").strip().strip("\"'") or "test"


_DEFAULT_STAGES = (".pre", "build", "test", "deploy", ".post")
_STAGE_ITEM = re.compile(r"""^\s*-\s+["']?([^"'\s]+)["']?\s*$""")


def _stage_order(merged: str) -> list[str]:
    """The pipeline's stages in run order, from the top-level ``stages:`` list.

    GitLab always runs ``.pre`` first and ``.post`` last, declared or not.
    """
    lines = merged.splitlines()
    if "stages:" not in lines:
        return list(_DEFAULT_STAGES)
    declared = []
    for line in lines[lines.index("stages:") + 1 :]:
        match = _STAGE_ITEM.match(line)
        if match is None:
            break
        declared.append(match.group(1))
    middle = [stage for stage in declared if stage not in (".pre", ".post")]
    return [".pre", *middle, ".post"]


def find_unguarded_jobs(merged: str) -> list[str]:
    """Return names of tag jobs that can start before ``dependency-gate`` passes.

    A job with ``needs`` must name ``dependency-gate``. A job without ``needs`` is
    unguarded when its stage runs before or with the gate's stage (default
    ``.pre``), or when its stage is not in the pipeline's stage list.
    A job can run on a tag unless every rule limits it to branches or merge requests.
    Raises ConfigError when no job yields a property, so an unknown shape cannot pass.
    """
    jobs = _split_jobs(merged)
    if not any(jobs.values()):
        raise ConfigError("cannot parse merged YAML: no job properties found")
    gate = jobs.get("dependency-gate")
    order = _stage_order(merged)
    gate_stage = _stage(gate) if gate is not None else ".pre"
    # An unknown gate stage cannot be placed, so every stage counts as before it.
    gate_index = order.index(gate_stage) if gate_stage in order else len(order)
    unguarded = []
    for name, job in jobs.items():
        if name.startswith(".") or name in GATE_JOBS or name in _RESERVED:
            continue
        # A job with no ``needs`` waits for the gate only when its stage runs later.
        stage = _stage(job)
        if "needs" not in job and stage in order and order.index(stage) > gate_index:
            continue
        if _runs_on_tag(job) and not _GATE_NAME.search(job.get("needs", "")):
            unguarded.append(name)
    return unguarded
