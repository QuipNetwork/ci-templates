"""Tests for the dependency policy."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

from dep_gate.gitremote import GitRemote
from dep_gate.models import ConfigError, Dep, Problem
from dep_gate.policy import AllowEntry, FirstParty, evaluate, load_allowlist, load_first_party
from dep_gate.registries import Registry

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
WEEK = timedelta(days=7)
OLD = NOW - timedelta(days=30)
SHA_A = "a" * 40
SHA_B = "b" * 40
URL = "https://github.com/o/r"


class FakeRegistry:
    def __init__(
        self,
        times: dict[Dep, datetime | None] | None = None,
        commits: dict[Dep, str | None] | None = None,
    ) -> None:
        self.times = times or {}
        self.commits = commits or {}
        self.published_calls: list[list[Dep]] = []

    def published(self, deps: Sequence[Dep]) -> dict[Dep, datetime | None]:
        self.published_calls.append(list(deps))
        return {d: self.times.get(d) for d in deps}

    def source_commit(self, dep: Dep) -> str | None:
        return self.commits.get(dep)


class FakeGit:
    def __init__(
        self, tags: dict[tuple[str, str], str] | None = None, reachable: bool = True
    ) -> None:
        self.tags = tags or {}
        self._reachable = reachable

    def reachable(self, url: str) -> bool:
        return self._reachable

    def stable_tag_for(self, url: str, commit: str) -> str | None:
        return self.tags.get((url, commit))


FIRST_PARTY = FirstParty(
    npm_scopes=frozenset({"@quip.network"}),
    names={
        "cargo": frozenset({"pqhybridsign"}),
        "pypi": frozenset({"quip-solver-core"}),
        "go": frozenset({"gitlab.com/quip.network/"}),
    },
    git_prefixes=("https://gitlab.com/quip.network/", "https://github.com/quipnetwork/"),
)


def dep(
    ecosystem: str = "cargo",
    name: str = "serde",
    version: str = "1.0.0",
    manifest: str = "Cargo.lock",
    resolved: bool = True,
) -> Dep:
    return Dep(ecosystem, name, version, manifest, resolved)  # type: ignore[arg-type]


def run(
    deps: Sequence[Dep],
    registry: FakeRegistry | None = None,
    git: FakeGit | None = None,
    allowlist: Sequence[AllowEntry] = (),
) -> list[Problem]:
    return evaluate(
        deps,
        cast(Registry, registry or FakeRegistry()),
        cast(GitRemote, git or FakeGit()),
        FIRST_PARTY,
        allowlist,
        NOW,
        WEEK,
    )


def kinds(problems: list[Problem]) -> list[str]:
    return [p.kind for p in problems]


def entry(d: Dep, commit: str = SHA_A) -> AllowEntry:
    return AllowEntry(d.ecosystem, d.name, d.version, commit, "reason")


def test_prerelease_flagged() -> None:
    d = dep(version="1.0.0-rc1")
    problems = run([d], FakeRegistry({d: OLD}))
    assert kinds(problems) == ["prerelease"]
    assert problems[0].detail == "1.0.0-rc1 is a prerelease"


def test_sonarsource_build_number_is_stable() -> None:
    d = dep("npm", "@sonarsource/analyzer-commons-configurations", "2.31.0-5284", "bun.lock")
    assert run([d], FakeRegistry({d: OLD})) == []


@pytest.mark.parametrize(
    ("name", "version"),
    [
        ("@sonarsource/analyzer-commons-configurations", "2.31.0-rc1"),
        ("@sonarsource/analyzer-commons-configurations", "2.31.0-5284.1"),
        ("@other/pkg", "2.31.0-5284"),
        ("sonarsource-lookalike", "2.31.0-5284"),
    ],
)
def test_sonarsource_rule_is_narrow(name: str, version: str) -> None:
    d = dep("npm", name, version, "bun.lock")
    assert kinds(run([d], FakeRegistry({d: OLD}))) == ["prerelease"]


def test_allowlisted_prerelease_passes() -> None:
    d = dep("npm", "gensync", "1.0.0-beta.2", "package-lock.json")
    registry = FakeRegistry({d: OLD}, {d: SHA_A})
    assert run([d], registry, allowlist=[entry(d)]) == []


def test_allowlisted_prerelease_commit_mismatch() -> None:
    d = dep("npm", "gensync", "1.0.0-beta.2", "package-lock.json")
    registry = FakeRegistry({d: OLD}, {d: SHA_B})
    problems = run([d], registry, allowlist=[entry(d)])
    assert kinds(problems) == ["allowlist-mismatch"]


def test_allowlist_other_version_does_not_cover_prerelease() -> None:
    d = dep("npm", "gensync", "1.0.0-beta.2", "package-lock.json")
    other = AllowEntry("npm", "gensync", "1.0.0-beta.1", SHA_A, "r")
    assert kinds(run([d], FakeRegistry({d: OLD}), allowlist=[other])) == ["prerelease"]


def test_allowlisted_prerelease_specifier_needs_resolved_copy() -> None:
    spec = dep("npm", "gensync", "1.0.0-beta.2", "package.json", resolved=False)
    locked = dep("npm", "gensync", "1.0.0-beta.2", "package-lock.json")
    registry = FakeRegistry({locked: OLD}, {locked: SHA_A})
    assert run([spec, locked], registry, allowlist=[entry(locked)]) == []
    assert kinds(run([spec], registry, allowlist=[entry(locked)])) == ["prerelease"]


def test_allowlisted_first_party_prerelease_skips_age() -> None:
    d = dep(name="pqhybridsign", version="0.1.0-rc1")
    registry = FakeRegistry({d: NOW}, {d: SHA_A})
    assert run([d], registry, allowlist=[entry(d)]) == []
    assert registry.published_calls == []


def test_allowlisted_prerelease_too_new_passes() -> None:
    d = dep("npm", "gensync", "1.0.0-beta.2", "package-lock.json")
    registry = FakeRegistry({d: NOW}, {d: SHA_A})
    assert run([d], registry, allowlist=[entry(d)]) == []


def test_allowlisted_prerelease_mismatch_merges_manifests() -> None:
    a = dep("npm", "gensync", "1.0.0-beta.2", "a/package-lock.json")
    b = dep("npm", "gensync", "1.0.0-beta.2", "b/package-lock.json")
    registry = FakeRegistry({a: OLD, b: OLD}, {a: SHA_B, b: SHA_B})
    problems = run([a, b], registry, allowlist=[entry(a)])
    assert kinds(problems) == ["allowlist-mismatch"]
    assert problems[0].manifests == ("a/package-lock.json", "b/package-lock.json")


def test_git_prerelease_not_allowlistable() -> None:
    d = dep("git", URL, SHA_A, "pyproject.toml")
    allow = AllowEntry("git", URL, SHA_A, SHA_A, "r")
    assert kinds(run([d], FakeRegistry({d: OLD}), allowlist=[allow])) == ["prerelease"]


def test_first_party_prerelease_still_flagged() -> None:
    d = dep(name="pqhybridsign", version="=0.0.0-rc9")
    assert kinds(run([d])) == ["prerelease"]


def test_first_party_exempt_from_age() -> None:
    d = dep(name="pqhybridsign")
    registry = FakeRegistry({d: NOW})
    assert run([d], registry) == []
    assert registry.published_calls in ([], [[]])


def test_first_party_pypi_normalized() -> None:
    d = dep("pypi", "Quip_Solver_Core", "1.0.0", "uv.lock")
    assert run([d], FakeRegistry({d: NOW})) == []


def test_first_party_npm_scope_and_go_prefix() -> None:
    n = dep("npm", "@quip.network/x", "1.0.0", "package-lock.json")
    g = dep("go", "gitlab.com/quip.network/sub/mod", "v1.0.0", "go.sum")
    assert run([n, g], FakeRegistry({n: NOW, g: NOW})) == []


def test_first_party_git_ssh_url() -> None:
    d = dep("git", "git@gitlab.com:quip.network/quip-validator.git", SHA_A, "x")
    assert FIRST_PARTY.contains(d)
    soldeer = dep("soldeer", "quip-network/x", "1.0.0", "foundry.toml")
    assert not FIRST_PARTY.contains(soldeer)


def test_first_party_git_prefix_ignores_case() -> None:
    github = dep("git", "https://github.com/QuipNetwork/polkadot-sdk", SHA_A, "Cargo.lock")
    gitlab = dep("git", "https://gitlab.com/Quip.Network/x.git", SHA_A, "Cargo.lock")
    assert FIRST_PARTY.contains(github)
    assert FIRST_PARTY.contains(gitlab)


def test_git_dep_on_stable_tag_passes() -> None:
    d = dep("git", URL, SHA_A, "pyproject.toml")
    git = FakeGit({(URL, SHA_A): "v1.2.3"})
    assert run([d], FakeRegistry({d: OLD}), git) == []


def test_git_dep_untagged_is_prerelease() -> None:
    d = dep("git", URL, SHA_A, "pyproject.toml")
    problems = run([d], FakeRegistry({d: OLD}))
    assert kinds(problems) == ["prerelease"]
    assert problems[0].detail == f"commit {SHA_A[:12]} is not a stable release tag"


def test_git_tag_dep_prerelease_by_tag_name() -> None:
    bad = dep("git", URL, "v1.0.0-rc1", "pyproject.toml")
    good = dep("git", URL, "v1.0.0", "pyproject.toml")
    problems = run([bad, good], FakeRegistry({bad: OLD, good: OLD}))
    assert kinds(problems) == ["prerelease"]
    assert problems[0].dep == bad
    assert problems[0].detail == "tag v1.0.0-rc1 is not a stable release tag"


def test_git_dep_unreachable_is_unverifiable() -> None:
    d = dep("git", URL, SHA_A, "pyproject.toml")
    problems = run([d], FakeRegistry({d: OLD}), FakeGit(reachable=False))
    assert kinds(problems) == ["unverifiable"]
    assert problems[0].detail == f"cannot list tags of {URL}"


def test_git_branch_and_head_are_prereleases_even_when_named_like_a_tag() -> None:
    branch = dep("git", URL, "branch:v1.2.3", "foundry.toml")
    head = dep("git", URL, "HEAD", "foundry.toml")
    problems = run([branch, head], FakeRegistry({branch: OLD, head: OLD}))
    assert kinds(problems) == ["prerelease", "prerelease"]
    details = {p.dep.version: p.detail for p in problems}
    assert details["branch:v1.2.3"] == "branch v1.2.3 is not a stable release tag"
    assert details["HEAD"] == "tag HEAD is not a stable release tag"


def test_url_dep_is_unverifiable_without_registry_lookup() -> None:
    address = "https://example.com/pkg-1.0.0.tgz"
    d = dep("url", "pkg", address, "package-lock.json")
    registry = FakeRegistry()
    problems = run([d], registry, FakeGit(reachable=False))
    assert kinds(problems) == ["unverifiable"]
    assert problems[0].detail == f"direct URL dependency {address}"
    assert registry.published_calls == []


def test_url_dep_is_not_excused_by_first_party_or_allowlist() -> None:
    d = dep("url", "quip-solver-core", "https://example.com/x.tgz", "uv.lock")
    problems = run([d], allowlist=[entry(d)])
    assert kinds(problems) == ["unverifiable"]


def test_too_new_not_allowlisted() -> None:
    d = dep()
    published = NOW - timedelta(days=2)
    problems = run([d], FakeRegistry({d: published}))
    assert kinds(problems) == ["too-new"]
    assert problems[0].detail == "published 2026-10-28, allowed from 2026-11-04"


def test_exactly_min_age_passes() -> None:
    d = dep()
    assert run([d], FakeRegistry({d: NOW - WEEK})) == []
    assert kinds(run([d], FakeRegistry({d: NOW - WEEK + timedelta(seconds=1)}))) == ["too-new"]


def test_allowlisted_matching_commit_passes() -> None:
    d = dep()
    registry = FakeRegistry({d: NOW}, {d: SHA_A})
    assert run([d], registry, allowlist=[entry(d)]) == []


def test_allowlisted_commit_unknown_passes() -> None:
    d = dep("pypi", "Some_Pkg", "1.0.0", "uv.lock")
    allow = AllowEntry("pypi", "some-pkg", "1.0.0", SHA_A, "r")
    assert run([d], FakeRegistry({d: NOW}), allowlist=[allow]) == []


def test_allowlist_commit_mismatch() -> None:
    d = dep()
    registry = FakeRegistry({d: NOW}, {d: SHA_B})
    problems = run([d], registry, allowlist=[entry(d)])
    assert kinds(problems) == ["allowlist-mismatch"]
    assert problems[0].detail == f"allowlist commit {SHA_A[:12]} but registry reports {SHA_B[:12]}"


def test_allowlist_wrong_version_does_not_cover() -> None:
    d = dep()
    other = AllowEntry("cargo", "serde", "2.0.0", SHA_A, "r")
    assert kinds(run([d], FakeRegistry({d: NOW}), allowlist=[other])) == ["too-new"]


def test_unverifiable_when_publish_time_none() -> None:
    d = dep()
    problems = run([d], FakeRegistry({d: None}))
    assert kinds(problems) == ["unverifiable"]
    assert problems[0].detail == "publish time unavailable from cargo"


def test_unresolved_specifier_only_prerelease_rule() -> None:
    plain = dep("npm", "left-pad", "^1.0.0", "package.json", resolved=False)
    pre = dep("npm", "right-pad", "^1.0.0-beta.1", "package.json", resolved=False)
    registry = FakeRegistry()
    assert kinds(run([plain, pre], registry)) == ["prerelease"]
    assert registry.published_calls in ([], [[]])


def test_registry_called_once_with_all_deps() -> None:
    a, b = dep(name="a"), dep(name="b")
    registry = FakeRegistry({a: OLD, b: OLD})
    run([a, b], registry)
    assert registry.published_calls == [[a, b]]


def test_dedupe_merges_manifests() -> None:
    a = dep(manifest="b/Cargo.lock")
    b = dep(manifest="a/Cargo.lock")
    problems = run([a, b], FakeRegistry({a: NOW, b: NOW}))
    assert len(problems) == 1
    assert problems[0].manifests == ("a/Cargo.lock", "b/Cargo.lock")


def test_problems_sorted_by_kind_ecosystem_name() -> None:
    new_b = dep(name="b")
    new_a = dep(name="a")
    pre = dep("npm", "z", "1.0.0-rc1", "package-lock.json")
    problems = run([new_b, new_a, pre], FakeRegistry({new_a: NOW, new_b: NOW}))
    assert [(p.kind, p.dep.name) for p in problems] == [
        ("prerelease", "z"),
        ("too-new", "a"),
        ("too-new", "b"),
    ]


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".dependency-allowlist.toml"
    path.write_text(text)
    return path


def allow_block(**overrides: str) -> str:
    fields = {
        "ecosystem": "cargo",
        "name": "tokio",
        "version": "1.54.1",
        "commit": SHA_A,
        "reason": "fix",
    }
    fields.update(overrides)
    body = "\n".join(f'{k} = "{v}"' for k, v in fields.items())
    return f"[[allow]]\n{body}\n"


def test_load_allowlist_reads_entries(tmp_path: Path) -> None:
    assert load_allowlist(write(tmp_path, allow_block())) == [
        AllowEntry("cargo", "tokio", "1.54.1", SHA_A, "fix")
    ]


def test_load_allowlist_rejects_short_commit(tmp_path: Path) -> None:
    text = allow_block() + allow_block(name="x") + allow_block(name="y", commit="abc")
    with pytest.raises(ConfigError, match=r"allow\[2\]: commit must be 40 lowercase hex"):
        load_allowlist(write(tmp_path, text))


def test_load_allowlist_rejects_uppercase_commit(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="40 lowercase hex"):
        load_allowlist(write(tmp_path, allow_block(commit="A" * 40)))


def test_load_allowlist_rejects_duplicate(tmp_path: Path) -> None:
    text = allow_block() + allow_block()
    with pytest.raises(ConfigError, match=r"allow\[1\]: duplicate"):
        load_allowlist(write(tmp_path, text))


def test_load_allowlist_rejects_unknown_ecosystem(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"allow\[0\]: unknown ecosystem"):
        load_allowlist(write(tmp_path, allow_block(ecosystem="maven")))


def test_load_allowlist_rejects_missing_field(tmp_path: Path) -> None:
    text = '[[allow]]\necosystem = "cargo"\nname = "x"\n'
    with pytest.raises(ConfigError, match=r"allow\[0\]: missing field version"):
        load_allowlist(write(tmp_path, text))


def test_load_allowlist_rejects_invalid_toml(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=".dependency-allowlist.toml"):
        load_allowlist(write(tmp_path, "[[allow"))


def test_load_allowlist_missing_file_empty(tmp_path: Path) -> None:
    assert load_allowlist(tmp_path / "nope.toml") == []


def test_load_first_party_packaged_default() -> None:
    first_party = load_first_party()
    assert "@quip.network" in first_party.npm_scopes
    assert "quip-id" in first_party.names["cargo"]
    assert first_party.contains(dep("go", "gitlab.com/quip.network/x", "v1.0.0", "go.sum"))
    assert not first_party.contains(dep("cargo", "serde"))


@pytest.mark.parametrize(
    "crate", ["ising-generators", "pqhybridsign-abi", "pqhybridsign-core", "pqhybridsign-shrincs"]
)
def test_packaged_default_has_published_workspace_crates(crate: str) -> None:
    """Crates that quip-solver-core and pqhybridsign publish to crates.io."""
    assert load_first_party().contains(dep("cargo", crate))


def test_load_first_party_custom_file(tmp_path: Path) -> None:
    path = tmp_path / "fp.toml"
    path.write_text('npm_scopes = ["@a"]\ngit_prefixes = []\n[names]\npypi = ["Foo_Bar"]\n')
    first_party = load_first_party(path)
    assert first_party.contains(dep("pypi", "foo.bar", "1.0.0", "uv.lock"))
    assert first_party.contains(dep("npm", "@a/x", "1.0.0", "package.json"))
