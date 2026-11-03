"""Tests for lockfile discovery and parsing."""

import json
import shutil
from pathlib import Path

import pytest

from conftest import FIXTURES, run_git
from dep_gate.lockfiles import _strip_trailing_commas as strip_trailing_commas
from dep_gate.lockfiles import discover, parse
from dep_gate.models import ConfigError, Dep


def parse_fixture(name: str, filename: str) -> list[Dep]:
    directory = FIXTURES / name
    return parse(directory, directory / filename)


def test_bun_lock_trailing_commas_and_workspace_skipped() -> None:
    assert parse_fixture("bun", "bun.lock") == [
        Dep("npm", "@adraffy/ens-normalize", "1.10.1", "bun.lock"),
        Dep("npm", "@quip.network/ethereum-sdk", "0.3.0-beta.8", "bun.lock"),
        Dep("npm", "ethers", "6.16.0", "bun.lock"),
        Dep("npm", "ox", "0.9.3", "bun.lock"),
        Dep("npm", "@adraffy/ens-normalize", "1.11.1", "bun.lock"),
        Dep("git", "https://github.com/example/legacy-pkg", "abc1234", "bun.lock"),
    ]


def test_bun_lock_scoped_name() -> None:
    deps = parse_fixture("bun", "bun.lock")
    sdk = next(dep for dep in deps if dep.name.endswith("ethereum-sdk"))
    assert sdk.name == "@quip.network/ethereum-sdk"
    assert sdk.version == "0.3.0-beta.8"


def test_bun_lock_comma_inside_string_is_kept(tmp_path: Path) -> None:
    lock = tmp_path / "bun.lock"
    lock.write_text(
        '{ "packages": { "a": ["a@1.0.0", "", { "note": "x,}" },], "b": ["b@2.0.0", ""], } }'
    )
    assert parse(tmp_path, lock) == [
        Dep("npm", "a", "1.0.0", "bun.lock"),
        Dep("npm", "b", "2.0.0", "bun.lock"),
    ]


def test_bun_lock_escaped_quote_keeps_string_open(tmp_path: Path) -> None:
    lock = tmp_path / "bun.lock"
    lock.write_text('{ "packages": { "a": ["a@1.0.0", "", { "note": "say \\"hi,}\\" ok" },], } }')
    assert strip_trailing_commas(lock.read_text()) == (
        '{ "packages": { "a": ["a@1.0.0", "", { "note": "say \\"hi,}\\" ok" }] } }'
    )
    assert parse(tmp_path, lock) == [Dep("npm", "a", "1.0.0", "bun.lock")]


def test_bun_lock_escaped_backslash_then_closing_quote(tmp_path: Path) -> None:
    lock = tmp_path / "bun.lock"
    lock.write_text('{ "packages": { "a": ["a@1.0.0", "", { "note": "end\\\\", },], } }')
    assert strip_trailing_commas(lock.read_text()) == (
        '{ "packages": { "a": ["a@1.0.0", "", { "note": "end\\\\" }] } }'
    )
    assert parse(tmp_path, lock) == [Dep("npm", "a", "1.0.0", "bun.lock")]


def test_package_lock_nested_node_modules_name() -> None:
    deps = parse_fixture("package-lock", "package-lock.json")
    assert Dep("npm", "@s/b", "2.0.0-rc.1", "package-lock.json") in deps


def test_package_lock_link_skipped() -> None:
    names = [dep.name for dep in parse_fixture("package-lock", "package-lock.json")]
    assert "linked" not in names
    assert "bundled" not in names
    assert "file-dep" not in names
    assert "code-frame" not in names
    assert names == [
        "@astrojs/check",
        "astro",
        "clsx",
        "netlify-cli",
        "react",
        "a",
        "@s/b",
        "string-width",
    ]


def test_cargo_lock_git_source() -> None:
    deps = parse_fixture("cargo", "Cargo.lock")
    assert (
        Dep(
            "git",
            "https://gitlab.com/quip.network/quip-validator",
            "48383a91449e13522b223727e47d1ae7b5603dc4",
            "Cargo.lock",
        )
        in deps
    )
    assert deps == [
        Dep("cargo", "Inflector", "0.11.4", "Cargo.lock"),
        Dep(
            "git",
            "https://gitlab.com/quip.network/quip-validator",
            "48383a91449e13522b223727e47d1ae7b5603dc4",
            "Cargo.lock",
        ),
        Dep(
            "git",
            "https://github.com/QuipNetwork/polkadot-sdk",
            "845eb9986c7131056b077d14ad7249f9d65ca111",
            "Cargo.lock",
        ),
    ]


def test_cargo_lock_path_package_skipped() -> None:
    names = [dep.name for dep in parse_fixture("cargo", "Cargo.lock")]
    assert "local-crate" not in names


def test_uv_lock_registry_and_git() -> None:
    assert parse_fixture("uv", "uv.lock") == [
        Dep("pypi", "dimod", "0.12.22", "uv.lock"),
        Dep("pypi", "numpy", "2.4.6", "uv.lock"),
        Dep("pypi", "numpy", "2.5.2", "uv.lock"),
        Dep(
            "git",
            "https://github.com/example/some-git-pkg",
            "0123456789abcdef0123456789abcdef01234567",
            "uv.lock",
        ),
    ]


def test_go_mod_require_block_and_local_replace_skipped() -> None:
    assert parse_fixture("go", "go.mod") == [
        Dep("go", "golang.org/x/time", "v0.15.0", "go.mod"),
        Dep("go", "gopkg.in/yaml.v3", "v3.0.1", "go.mod"),
        Dep("go", "modernc.org/sqlite", "v1.52.0", "go.mod"),
        Dep("go", "github.com/google/uuid", "v1.6.0", "go.mod"),
    ]


def test_requirements_only_exact_pins() -> None:
    assert parse_fixture("requirements", "requirements.txt") == [
        Dep("pypi", "amazon-braket-sdk", "1.127.1", "requirements.txt"),
        Dep("pypi", "numpy", "2.5.3", "requirements.txt"),
        Dep("pypi", "pycryptodome", "3.23.0", "requirements.txt"),
        Dep("pypi", "flask-cors", "4.0.0", "requirements.txt"),
    ]


def test_pyproject_prerelease_specifier_unresolved() -> None:
    deps = parse_fixture("pyproject", "pyproject.toml")
    assert deps == [Dep("pypi", "hashsigs-rs", "0.0.1rc2", "pyproject.toml", resolved=False)]
    assert deps[0].resolved is False
    assert deps[0].version == "0.0.1rc2"


def test_pyproject_ignored_when_uv_lock_present(tmp_path: Path) -> None:
    shutil.copy(FIXTURES / "pyproject" / "pyproject.toml", tmp_path)
    (tmp_path / "uv.lock").write_text("version = 1\n")
    assert parse(tmp_path, tmp_path / "pyproject.toml") == []


def test_soldeer_lock_registry_entry() -> None:
    deps = parse_fixture("soldeer", "soldeer.lock")
    assert Dep("soldeer", "@openzeppelin-contracts", "5.6.0-rc.1", "soldeer.lock") in deps
    assert deps == [
        Dep("soldeer", "@openzeppelin-contracts", "5.6.0-rc.1", "soldeer.lock"),
        Dep(
            "git",
            "https://gitlab.com/quip.network/hashsigs-solidity",
            "672cb903d711c327b0c9b47233c78963723510b9",
            "soldeer.lock",
        ),
        Dep("soldeer", "forge-std", "1.14.0", "soldeer.lock"),
        Dep("git", "https://github.com/pcaversaccio/createx", "v1.0.0", "soldeer.lock"),
        Dep("soldeer", "solady", "0.1.26", "soldeer.lock"),
    ]


def test_foundry_git_rev() -> None:
    deps = parse_fixture("foundry", "foundry.toml")
    assert (
        Dep(
            "git",
            "https://gitlab.com/quip.network/hashsigs-solidity",
            "672cb903d711c327b0c9b47233c78963723510b9",
            "foundry.toml",
        )
        in deps
    )


def test_foundry_git_tag_kept_as_tag() -> None:
    deps = parse_fixture("foundry", "foundry.toml")
    assert deps == [
        Dep("soldeer", "forge-std", "1.14.0", "foundry.toml"),
        Dep("git", "https://github.com/pcaversaccio/createx", "v1.0.0", "foundry.toml"),
        Dep(
            "git",
            "https://gitlab.com/quip.network/hashsigs-solidity",
            "672cb903d711c327b0c9b47233c78963723510b9",
            "foundry.toml",
        ),
    ]


def test_foundry_skips_entries_already_in_soldeer_lock(tmp_path: Path) -> None:
    shutil.copy(FIXTURES / "foundry" / "foundry.toml", tmp_path)
    shutil.copy(FIXTURES / "soldeer" / "soldeer.lock", tmp_path)
    assert parse(tmp_path, tmp_path / "foundry.toml") == []


def test_gitmodules_commit_from_ls_tree(git_repo: Path) -> None:
    sha = "0123456789abcdef0123456789abcdef01234567"
    (git_repo / ".gitmodules").write_text(
        '[submodule "lib/forge-std"]\n'
        "\tpath = lib/forge-std\n"
        "\turl = git@github.com:foundry-rs/forge-std.git\n"
    )
    run_git(git_repo, "add", ".gitmodules")
    run_git(git_repo, "update-index", "--add", "--cacheinfo", f"160000,{sha},lib/forge-std")
    run_git(git_repo, "commit", "-q", "-m", "add submodule")
    assert parse(git_repo, git_repo / ".gitmodules") == [
        Dep("git", "https://github.com/foundry-rs/forge-std", sha, ".gitmodules")
    ]


@pytest.mark.parametrize("name", ["yarn.lock", "pnpm-lock.yaml", "bun.lockb", "poetry.lock"])
def test_unsupported_lockfile_raises(tmp_path: Path, name: str) -> None:
    lock = tmp_path / name
    lock.write_bytes(b"")
    with pytest.raises(ConfigError, match=f"unsupported lockfile: {name}"):
        parse(tmp_path, lock)


def test_malformed_lockfile_raises_config_error(tmp_path: Path) -> None:
    lock = tmp_path / "package-lock.json"
    lock.write_text("{not json")
    with pytest.raises(ConfigError, match="package-lock.json"):
        parse(tmp_path, lock)


def test_discover_ignores_untracked_and_node_modules(git_repo: Path) -> None:
    tracked = ["go.mod", "sub/requirements-dev.txt", "node_modules/x/package-lock.json", "notes.md"]
    for rel in [*tracked, "untracked/Cargo.lock"]:
        path = git_repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    run_git(git_repo, "add", *tracked)
    assert discover(git_repo) == [git_repo / "go.mod", git_repo / "sub" / "requirements-dev.txt"]


def test_package_lock_alias_uses_real_name() -> None:
    deps = parse_fixture("package-lock", "package-lock.json")
    assert Dep("npm", "string-width", "4.2.3", "package-lock.json") in deps
    assert "string-width-cjs" not in [dep.name for dep in deps]


def test_soldeer_lock_without_dependencies(tmp_path: Path) -> None:
    (tmp_path / "soldeer.lock").write_text("")
    (tmp_path / "foundry.toml").write_text(
        '[dependencies]\nx = { git = "https://github.com/a/b", rev = "abc" }\n'
    )
    assert parse(tmp_path, tmp_path / "soldeer.lock") == []
    assert parse(tmp_path, tmp_path / "foundry.toml") == [
        Dep("git", "https://github.com/a/b", "abc", "foundry.toml")
    ]


def test_gitmodules_path_starting_with_dash(git_repo: Path) -> None:
    (git_repo / ".gitmodules").write_text(
        '[submodule "x"]\n\tpath = --help\n\turl = https://github.com/a/b\n'
    )
    assert parse(git_repo, git_repo / ".gitmodules") == []


def test_requirements_hash_pinned_lines(tmp_path: Path) -> None:
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "alpha==1.0 \\\n"
        "    --hash=sha256:aaa \\\n"
        "    --hash=sha256:bbb\n"
        "beta==2.0 --hash=sha256:ccc\n"
        'gamma==3.0; python_version < "3.9"\n'
        "delta==4.0  # pinned\n"
        "epsilon==5.0\\\n"
        "    --hash=sha256:ddd\n"
    )
    assert parse(tmp_path, requirements) == [
        Dep("pypi", "alpha", "1.0", "requirements.txt"),
        Dep("pypi", "beta", "2.0", "requirements.txt"),
        Dep("pypi", "gamma", "3.0", "requirements.txt"),
        Dep("pypi", "delta", "4.0", "requirements.txt"),
        Dep("pypi", "epsilon", "5.0", "requirements.txt"),
    ]


def test_pyproject_upper_bound_rc_not_flagged(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "x"\n'
        'dependencies = ["a<2.0rc1", "b<=2.0rc1", "c!=2.0rc1", "d>=1.0rc1"]\n'
    )
    assert parse(tmp_path, pyproject) == [Dep("pypi", "d", "1.0rc1", "pyproject.toml", False)]


def test_cargo_git_source_without_commit_raises(tmp_path: Path) -> None:
    lock = tmp_path / "Cargo.lock"
    lock.write_text(
        '[[package]]\nname = "nosha"\nversion = "1.0.0"\n'
        'source = "git+https://github.com/a/b?branch=main"\n'
    )
    with pytest.raises(ConfigError, match="git source without commit: nosha"):
        parse(tmp_path, lock)


def write_package_lock(tmp_path: Path, packages: dict[str, dict[str, object]]) -> list[Dep]:
    lock = tmp_path / "package-lock.json"
    lock.write_text(json.dumps({"lockfileVersion": 3, "packages": {"": {}, **packages}}))
    return parse(tmp_path, lock)


def test_package_lock_version_1_raises(tmp_path: Path) -> None:
    lock = tmp_path / "package-lock.json"
    lock.write_text('{"lockfileVersion": 1, "dependencies": {}}')
    with pytest.raises(
        ConfigError,
        match="unsupported package-lock.json lockfileVersion 1: package-lock.json; "
        "regenerate it with npm 7 or newer",
    ):
        parse(tmp_path, lock)


def test_package_lock_url_and_git_resolved(tmp_path: Path) -> None:
    sha = "0123456789abcdef0123456789abcdef01234567"
    deps = write_package_lock(
        tmp_path,
        {
            "node_modules/tarball": {
                "version": "1.0.0",
                "resolved": "https://example.com/tarball-1.0.0.tgz",
            },
            "node_modules/viassh": {
                "version": "1.0.0",
                "resolved": f"git+ssh://git@github.com/o/viassh.git#{sha}",
            },
            "node_modules/viahttps": {
                "version": "1.0.0",
                "resolved": f"git+https://github.com/o/viahttps.git#{sha}",
            },
            "node_modules/viagit": {
                "version": "1.0.0",
                "resolved": f"git://github.com/o/viagit.git#{sha}",
            },
            "node_modules/viascp": {
                "version": "1.0.0",
                "resolved": f"git@github.com:o/viascp.git#{sha}",
            },
            "node_modules/viashort": {
                "version": "1.0.0",
                "resolved": f"github:o/viashort#{sha}",
            },
        },
    )
    assert deps == [
        Dep("url", "tarball", "https://example.com/tarball-1.0.0.tgz", "package-lock.json"),
        Dep("git", "https://github.com/o/viassh", sha, "package-lock.json"),
        Dep("git", "https://github.com/o/viahttps", sha, "package-lock.json"),
        Dep("git", "https://github.com/o/viagit", sha, "package-lock.json"),
        Dep("git", "https://github.com/o/viascp", sha, "package-lock.json"),
        Dep("git", "https://github.com/o/viashort", sha, "package-lock.json"),
    ]


@pytest.mark.parametrize(
    "entry",
    [
        {"version": "1.0.0", "resolved": "git+ssh://git@github.com/o/r.git"},
        {"version": "1.0.0", "resolved": "ftp://example.com/x.tgz"},
        {"version": "1.0.0"},
    ],
)
def test_package_lock_unclassifiable_entry_raises(tmp_path: Path, entry: dict[str, object]) -> None:
    with pytest.raises(ConfigError, match=r"package-lock\.json.*node_modules/bad"):
        write_package_lock(tmp_path, {"node_modules/bad": entry})


def test_package_lock_missing_resolved_skipped_under_shrinkwrap_or_bundle(tmp_path: Path) -> None:
    registry = "https://registry.npmjs.org/@s/a/-/a-1.0.0.tgz"
    assert write_package_lock(
        tmp_path,
        {
            "node_modules/@s/a": {"version": "1.0.0", "resolved": registry, "hasShrinkwrap": True},
            "node_modules/@s/a/node_modules/b/node_modules/c": {"version": "1.0.0"},
            "node_modules/d": {"version": "1.0.0", "inBundle": True},
        },
    ) == [Dep("npm", "@s/a", "1.0.0", "package-lock.json")]


def parse_bun(tmp_path: Path, packages: dict[str, list[object]]) -> list[Dep]:
    lock = tmp_path / "bun.lock"
    lock.write_text(json.dumps({"lockfileVersion": 1, "packages": packages}))
    return parse(tmp_path, lock)


def test_bun_lock_non_registry_specs(tmp_path: Path) -> None:
    deps = parse_bun(
        tmp_path,
        {
            "a": ["a@git+ssh://git@github.com/o/a.git#abc", {}, "o-a-abc"],
            "b": ["@s/b@git://github.com/o/b.git#def", {}, "o-b-def"],
            "c": ["c@https://example.com/c-1.0.0.tgz", {}, "sha"],
            "d": ["@s/d@http://example.com/d-1.0.0.tgz", {}, "sha"],
            "e": ["@s/e@github:o/e#v1.0.0", {}, "o-e-v1.0.0"],
            "f": ["f@workspace:packages/f"],
            "g": ["g@file:../g", {}],
            "h": ["h@link:../h"],
            "i": ["@s/i@1.0.0", "", {}, "sha"],
        },
    )
    assert deps == [
        Dep("git", "https://github.com/o/a", "abc", "bun.lock"),
        Dep("git", "https://github.com/o/b", "def", "bun.lock"),
        Dep("url", "c", "https://example.com/c-1.0.0.tgz", "bun.lock"),
        Dep("url", "@s/d", "http://example.com/d-1.0.0.tgz", "bun.lock"),
        Dep("git", "https://github.com/o/e", "v1.0.0", "bun.lock"),
        Dep("npm", "@s/i", "1.0.0", "bun.lock"),
    ]


@pytest.mark.parametrize(
    "entry",
    [
        ["a@git+ssh://git@github.com/o/a.git", {}],
        ["a@npm:other@1.0.0", {}],
        ["a@ftp://example.com/a.tgz", {}],
        ["a-no-spec"],
    ],
)
def test_bun_lock_unclassifiable_entry_raises(tmp_path: Path, entry: list[object]) -> None:
    with pytest.raises(ConfigError, match=r"bun\.lock.*a"):
        parse_bun(tmp_path, {"a": entry})


def parse_go(tmp_path: Path, text: str) -> list[Dep]:
    go_mod = tmp_path / "go.mod"
    go_mod.write_text(text)
    return parse(tmp_path, go_mod)


def test_go_mod_replace_emits_the_replacement(tmp_path: Path) -> None:
    assert parse_go(
        tmp_path,
        "module m\n"
        "require (\n"
        "\texample.com/a v1.0.0\n"
        "\texample.com/b v1.0.0\n"
        "\texample.com/c v1.0.0\n"
        "\texample.com/d v1.0.0\n"
        ")\n"
        "replace example.com/a => example.com/fork-a v1.2.3\n"
        "replace example.com/b v1.0.0 => example.com/fork-b v2.0.0-rc.1\n"
        "replace example.com/c v0.9.0 => example.com/fork-c v1.0.0\n"
        "replace (\n"
        "\texample.com/d => ../d\n"
        ")\n",
    ) == [
        Dep("go", "example.com/fork-a", "v1.2.3", "go.mod"),
        Dep("go", "example.com/fork-b", "v2.0.0-rc.1", "go.mod"),
        Dep("go", "example.com/c", "v1.0.0", "go.mod"),
    ]


def test_go_mod_versioned_local_replace_applies_only_to_that_version(tmp_path: Path) -> None:
    assert parse_go(
        tmp_path,
        "require example.com/a v1.0.0\nrequire example.com/b v1.0.0\n"
        "replace example.com/a v1.0.0 => ./a\nreplace example.com/b v0.1.0 => ./b\n",
    ) == [Dep("go", "example.com/b", "v1.0.0", "go.mod")]


def test_go_mod_replace_without_target_version_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"go\.mod.*example\.com/a"):
        parse_go(tmp_path, "require example.com/a v1.0.0\nreplace example.com/a => example.com/b\n")


def test_uv_lock_source_kinds(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text(
        "version = 1\n"
        '[[package]]\nname = "Self"\nversion = "0.1.0"\n'
        '[[package]]\nname = "Wheel_Url"\nversion = "1.0.0"\n'
        'source = { url = "https://example.com/wheel-1.0.0.whl" }\n'
        '[[package]]\nname = "p"\nversion = "1.0.0"\nsource = { path = "../p" }\n'
        '[[package]]\nname = "d"\nversion = "1.0.0"\nsource = { directory = "../d" }\n'
        '[[package]]\nname = "e"\nversion = "1.0.0"\nsource = { editable = "." }\n'
        '[[package]]\nname = "v"\nversion = "1.0.0"\nsource = { virtual = "." }\n'
    )
    assert parse(tmp_path, lock) == [
        Dep("url", "wheel-url", "https://example.com/wheel-1.0.0.whl", "uv.lock")
    ]


def test_uv_lock_unknown_source_raises(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text('[[package]]\nname = "odd"\nversion = "1.0.0"\nsource = { mirror = "x" }\n')
    with pytest.raises(ConfigError, match=r"uv\.lock.*odd"):
        parse(tmp_path, lock)


def test_requirements_git_and_url_lines(tmp_path: Path) -> None:
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "git+https://github.com/o/a.git@v1.0.0#egg=a\n"
        "-e git+ssh://git@github.com/o/b.git@abcdef0123#egg=b\n"
        "git+https://github.com/o/c.git#egg=c\n"
        "-e git+https://github.com/o/d\n"
        "e @ git+https://github.com/o/e.git@main\n"
        "F_g[extra] @ https://example.com/f-1.0.0.tar.gz ; python_version > '3.8'\n"
        "-e .\n"
        "--index-url https://example.com/simple\n"
        "\n"
        "# git+https://github.com/o/commented.git@v1\n"
        "loose>=1.0\n"
    )
    assert parse(tmp_path, requirements) == [
        Dep("git", "https://github.com/o/a", "v1.0.0", "requirements.txt"),
        Dep("git", "https://github.com/o/b", "abcdef0123", "requirements.txt"),
        Dep("git", "https://github.com/o/c", "HEAD", "requirements.txt"),
        Dep("git", "https://github.com/o/d", "HEAD", "requirements.txt"),
        Dep("git", "https://github.com/o/e", "main", "requirements.txt"),
        Dep("url", "f-g", "https://example.com/f-1.0.0.tar.gz", "requirements.txt"),
    ]


def test_pyproject_exact_stable_pin_is_resolved(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "x"\n'
        'dependencies = ["A_b==1.2.3", "c===2.0", "d==1.*", "e>=1.0,==1.5", "f~=1.0",'
        ' "g==1.0rc1"]\n'
    )
    assert parse(tmp_path, pyproject) == [
        Dep("pypi", "a-b", "1.2.3", "pyproject.toml"),
        Dep("pypi", "c", "2.0", "pyproject.toml"),
        Dep("pypi", "g", "1.0rc1", "pyproject.toml", resolved=False),
    ]


def test_foundry_soldeer_and_git_ref_fallbacks(tmp_path: Path) -> None:
    foundry = tmp_path / "foundry.toml"
    foundry.write_text(
        "[dependencies]\n"
        'a = "1.0.0"\n'
        'b = { version = "2.0.0" }\n'
        'c = { git = "https://github.com/o/c", branch = "main" }\n'
        'd = { git = "https://github.com/o/d" }\n'
        'e = { version = "3.0.0", git = "https://github.com/o/e", rev = "abc", branch = "x" }\n'
    )
    assert parse(tmp_path, foundry) == [
        Dep("soldeer", "a", "1.0.0", "foundry.toml"),
        Dep("soldeer", "b", "2.0.0", "foundry.toml"),
        Dep("git", "https://github.com/o/c", "branch:main", "foundry.toml"),
        Dep("git", "https://github.com/o/d", "HEAD", "foundry.toml"),
        Dep("git", "https://github.com/o/e", "abc", "foundry.toml"),
    ]


def test_foundry_unrecognized_entry_raises(tmp_path: Path) -> None:
    foundry = tmp_path / "foundry.toml"
    foundry.write_text('[dependencies]\nodd = { path = "../odd" }\n')
    with pytest.raises(ConfigError, match=r"foundry\.toml.*odd"):
        parse(tmp_path, foundry)


def test_package_lock_local_folder_without_resolved_is_skipped(tmp_path: Path) -> None:
    deps = write_package_lock(
        tmp_path,
        {
            "../sibling/packages/config": {
                "name": "@x/config",
                "version": "2.0.11",
                "extraneous": True,
            }
        },
    )
    assert deps == []


def test_package_lock_scoped_pin_outside_node_modules(tmp_path: Path) -> None:
    deps = write_package_lock(
        tmp_path,
        {
            "vendor/@scope/left-pad": {
                "version": "1.3.0",
                "resolved": "https://registry.npmjs.org/@scope/left-pad/-/left-pad-1.3.0.tgz",
            },
        },
    )
    assert deps == [Dep("npm", "@scope/left-pad", "1.3.0", "package-lock.json")]


def test_package_lock_remote_pin_outside_node_modules(tmp_path: Path) -> None:
    deps = write_package_lock(
        tmp_path,
        {
            "vendor/left-pad": {
                "version": "1.3.0",
                "resolved": "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz",
            },
            "vendor/named": {
                "name": "real-name",
                "version": "1.0.0",
                "resolved": "https://example.com/named.tgz",
            },
        },
    )
    assert deps == [
        Dep("npm", "left-pad", "1.3.0", "package-lock.json"),
        Dep("url", "real-name", "https://example.com/named.tgz", "package-lock.json"),
    ]


def test_package_lock_workspace_member_behind_link_is_skipped(tmp_path: Path) -> None:
    assert (
        write_package_lock(
            tmp_path,
            {
                "node_modules/app": {"resolved": "packages/app", "link": True},
                "packages/app": {"name": "app", "version": "1.0.0"},
            },
        )
        == []
    )


def test_requirements_named_direct_addresses(tmp_path: Path) -> None:
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "a @ file:///opt/a\n"
        "b @ ./b\n"
        "c @ /opt/c\n"
        "d @ ../d\n"
        "https://example.com/pkgs/e-1.0.0.tar.gz\n"
        "http://example.com/f-2.0.0.zip#sha256=abc\n"
    )
    assert parse(tmp_path, requirements) == [
        Dep("url", "e-1.0.0.tar.gz", "https://example.com/pkgs/e-1.0.0.tar.gz", "requirements.txt"),
        Dep("url", "f-2.0.0.zip", "http://example.com/f-2.0.0.zip#sha256=abc", "requirements.txt"),
    ]


@pytest.mark.parametrize(
    "line",
    ["requests @ git://github.com/psf/requests.git@main", "x @ svn+https://example.com/x"],
)
def test_requirements_named_unknown_scheme_raises(tmp_path: Path, line: str) -> None:
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(line + "\n")
    with pytest.raises(ConfigError, match=r"requirements\.txt.*@"):
        parse(tmp_path, requirements)


def test_uv_lock_remote_source_wins_over_local_keys(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text(
        '[[package]]\nname = "hidden"\nversion = "1.0.0"\n'
        'source = { url = "https://example.com/hidden-1.0.0.whl", path = "x" }\n'
        '[[package]]\nname = "reg"\nversion = "1.0.0"\n'
        'source = { registry = "https://pypi.org/simple", editable = "." }\n'
        '[[package]]\nname = "odd"\nversion = "1.0.0"\nsource = { path = "x", mirror = "y" }\n'
    )
    with pytest.raises(ConfigError, match=r"uv\.lock.*odd"):
        parse(tmp_path, lock)
    lock.write_text(lock.read_text().split('[[package]]\nname = "odd"')[0])
    assert parse(tmp_path, lock) == [
        Dep("url", "hidden", "https://example.com/hidden-1.0.0.whl", "uv.lock"),
        Dep("pypi", "reg", "1.0.0", "uv.lock"),
    ]


@pytest.mark.parametrize("target", [".", ".."])
def test_go_mod_dot_replace_is_local(tmp_path: Path, target: str) -> None:
    assert (
        parse_go(tmp_path, f"require example.com/a v1.2.3\nreplace example.com/a => {target}\n")
        == []
    )


def test_foundry_branch_ref_is_marked(tmp_path: Path) -> None:
    foundry = tmp_path / "foundry.toml"
    foundry.write_text(
        '[dependencies]\nfoo = { git = "https://github.com/o/foo", branch = "v1.2.3" }\n'
    )
    assert parse(tmp_path, foundry) == [
        Dep("git", "https://github.com/o/foo", "branch:v1.2.3", "foundry.toml")
    ]
