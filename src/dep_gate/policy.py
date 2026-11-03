"""Policy: which dependencies are problems, the first-party exemption, and the allowlist."""

import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any, get_args

from dep_gate.gitremote import GitRemote
from dep_gate.models import ConfigError, Dep, Ecosystem, Problem, ProblemKind
from dep_gate.registries import Registry
from dep_gate.versions import is_prerelease, is_stable_tag, normalize_git_url, normalize_pypi

_ECOSYSTEMS: tuple[str, ...] = get_args(Ecosystem)
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
# SonarSource publishes every npm release as X.Y.Z-<build number>, with no gitHead.
_SONAR_BUILD = re.compile(r"^\d+\.\d+\.\d+-\d+$")
_ALLOW_FIELDS = ("ecosystem", "name", "version", "commit", "reason")
_SHORT = 12


@dataclass(frozen=True)
class AllowEntry:
    """One allowlisted release: younger than the minimum age, or a prerelease."""

    ecosystem: Ecosystem
    name: str
    version: str
    commit: str
    reason: str


@dataclass(frozen=True)
class FirstParty:
    """Packages that the organization publishes. They are exempt from the age rule."""

    npm_scopes: frozenset[str]
    names: Mapping[Ecosystem, frozenset[str]]
    git_prefixes: tuple[str, ...]

    def contains(self, dep: Dep) -> bool:
        """Return True when dep is a first-party package."""
        names = self.names.get(dep.ecosystem, frozenset())
        if dep.ecosystem == "npm":
            scope = dep.name.split("/", 1)[0] if dep.name.startswith("@") else None
            return (scope is not None and scope in self.npm_scopes) or dep.name in names
        if dep.ecosystem == "cargo":
            return dep.name in names
        if dep.ecosystem == "pypi":
            return normalize_pypi(dep.name) in {normalize_pypi(n) for n in names}
        if dep.ecosystem == "go":
            return any(dep.name.startswith(prefix) for prefix in names)
        if dep.ecosystem == "git":
            try:
                url = normalize_git_url(dep.name)
            except ValueError:
                return False
            # Host and namespace names are case-insensitive on GitHub and GitLab.
            return url.lower().startswith(tuple(prefix.lower() for prefix in self.git_prefixes))
        return False


def _normalize_name(ecosystem: str, name: str) -> str:
    if ecosystem == "pypi":
        return normalize_pypi(name)
    if ecosystem == "git":
        return normalize_git_url(name)
    return name


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path}: {error}") from error


def load_allowlist(path: Path) -> list[AllowEntry]:
    """Read the allowlist. A missing file gives an empty list."""
    if not path.exists():
        return []
    raw = _read_toml(path).get("allow", [])
    if not isinstance(raw, list):
        raise ConfigError(f"{path}: allow must be an array of tables")
    entries: list[AllowEntry] = []
    seen: set[tuple[str, str, str]] = set()
    for index, item in enumerate(raw):
        where = f"{path}: allow[{index}]"
        for field in _ALLOW_FIELDS:
            if not isinstance(item.get(field), str) or not item[field]:
                raise ConfigError(f"{where}: missing field {field}")
        if item["ecosystem"] not in _ECOSYSTEMS:
            raise ConfigError(f"{where}: unknown ecosystem {item['ecosystem']!r}")
        if not _COMMIT.match(item["commit"]):
            raise ConfigError(f"{where}: commit must be 40 lowercase hex characters")
        try:
            key = (
                item["ecosystem"],
                _normalize_name(item["ecosystem"], item["name"]),
                item["version"],
            )
        except ValueError as error:
            raise ConfigError(f"{where}: {error}") from error
        if key in seen:
            raise ConfigError(f"{where}: duplicate entry for {key[0]} {item['name']} {key[2]}")
        seen.add(key)
        entries.append(AllowEntry(**{f: item[f] for f in _ALLOW_FIELDS}))
    return entries


def load_first_party(path: Path | None = None) -> FirstParty:
    """Read the first-party list. Without a path, read the packaged default."""
    if path is None:
        text = resources.files("dep_gate").joinpath("first_party.toml").read_text("utf-8")
        data = tomllib.loads(text)
        label = "first_party.toml"
    else:
        data = _read_toml(path)
        label = str(path)
    raw_names = data.get("names", {})
    unknown = sorted(set(raw_names) - set(_ECOSYSTEMS))
    if unknown:
        raise ConfigError(f"{label}: unknown ecosystem in names: {', '.join(unknown)}")
    return FirstParty(
        npm_scopes=frozenset(data.get("npm_scopes", [])),
        names={eco: frozenset(values) for eco, values in raw_names.items()},
        git_prefixes=tuple(data.get("git_prefixes", [])),
    )


def _git_problem(dep: Dep, git: GitRemote) -> tuple[ProblemKind, str] | None:
    """Reachability and prerelease rules for a git dependency."""
    if dep.version.startswith("branch:"):
        return (
            "prerelease",
            f"branch {dep.version.removeprefix('branch:')} is not a stable release tag",
        )
    if not git.reachable(dep.name):
        return "unverifiable", f"cannot list tags of {dep.name}"
    if _COMMIT.match(dep.version):
        if git.stable_tag_for(dep.name, dep.version) is None:
            return "prerelease", f"commit {dep.version[:_SHORT]} is not a stable release tag"
    elif not is_stable_tag(dep.version):
        return "prerelease", f"tag {dep.version} is not a stable release tag"
    return None


def _early_problem(dep: Dep, git: GitRemote) -> tuple[ProblemKind, str] | None:
    if dep.ecosystem == "url":
        return "unverifiable", f"direct URL dependency {dep.version}"
    if dep.ecosystem == "git":
        return _git_problem(dep, git)
    if is_prerelease(dep.ecosystem, dep.version) and not _is_sonar_build(dep):
        return "prerelease", f"{dep.version} is a prerelease"
    return None


def _is_sonar_build(dep: Dep) -> bool:
    return (
        dep.ecosystem == "npm"
        and dep.name.startswith("@sonarsource/")
        and _SONAR_BUILD.match(dep.version) is not None
    )


def _age_problem(
    dep: Dep,
    published: datetime | None,
    registry: Registry,
    allow: Mapping[tuple[str, str, str], AllowEntry],
    now: datetime,
    min_age: timedelta,
) -> tuple[ProblemKind, str] | None:
    if published is None:
        return "unverifiable", f"publish time unavailable from {dep.ecosystem}"
    if now - published >= min_age:
        return None
    entry = allow.get(_allow_key(dep))
    if entry is None:
        return (
            "too-new",
            f"published {published:%Y-%m-%d}, allowed from {published + min_age:%Y-%m-%d}",
        )
    return _commit_problem(dep, registry, entry)


def _allow_key(dep: Dep) -> tuple[str, str, str]:
    return (dep.ecosystem, _normalize_name(dep.ecosystem, dep.name), dep.version)


def _commit_problem(
    dep: Dep, registry: Registry, entry: AllowEntry
) -> tuple[ProblemKind, str] | None:
    """Compare the allowlisted commit with the one the registry reports."""
    reported = registry.source_commit(dep)
    if reported is not None and reported != entry.commit:
        return (
            "allowlist-mismatch",
            f"allowlist commit {entry.commit[:_SHORT]} but registry reports {reported[:_SHORT]}",
        )
    return None


def evaluate(
    deps: Sequence[Dep],
    registry: Registry,
    git: GitRemote,
    first_party: FirstParty,
    allowlist: Sequence[AllowEntry],
    now: datetime,
    min_age: timedelta,
) -> list[Problem]:
    """Apply the policy. Problems are deduped, with manifests merged, and sorted."""
    allow: dict[tuple[str, str, str], AllowEntry] = {
        (e.ecosystem, _normalize_name(e.ecosystem, e.name), e.version): e for e in allowlist
    }
    resolved_keys = {_allow_key(d) for d in deps if d.resolved}
    found: list[tuple[Dep, ProblemKind, str]] = []
    needs_age: list[Dep] = []
    for dep in deps:
        early = _early_problem(dep, git)
        # An entry excuses a registry prerelease, never a git pin: the provider can
        # always tag a stable release. A manifest specifier is excused only when a
        # lockfile resolves the same version, because that copy gets the commit check.
        dep_key = _allow_key(dep)
        entry = allow.get(dep_key) if dep.ecosystem != "git" else None
        if early is not None and early[0] == "prerelease" and entry is not None:
            if dep.resolved:
                early = _commit_problem(dep, registry, entry)
            elif dep_key in resolved_keys:
                early = None
        if early is not None:
            found.append((dep, *early))
        elif dep.resolved and not first_party.contains(dep):
            needs_age.append(dep)

    times = registry.published(needs_age) if needs_age else {}
    for dep in needs_age:
        late = _age_problem(dep, times.get(dep), registry, allow, now, min_age)
        if late is not None:
            found.append((dep, *late))

    merged: dict[tuple[str, str, str, ProblemKind], tuple[Dep, str, set[str]]] = {}
    for dep, kind, detail in found:
        key = (dep.ecosystem, dep.name, dep.version, kind)
        _, _, manifests = merged.setdefault(key, (dep, detail, set()))
        manifests.add(dep.manifest)
    problems = [
        Problem(dep, kind, detail, tuple(sorted(manifests)))
        for (_, _, _, kind), (dep, detail, manifests) in merged.items()
    ]
    return sorted(problems, key=lambda p: (p.kind, p.dep.ecosystem, p.dep.name))
