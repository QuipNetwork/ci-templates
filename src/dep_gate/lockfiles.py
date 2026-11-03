"""Discover tracked lockfiles and parse them into dependencies."""

import configparser
import json
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dep_gate.models import ConfigError, Dep
from dep_gate.versions import is_prerelease, normalize_git_url, normalize_pypi

UNSUPPORTED = ("yarn.lock", "pnpm-lock.yaml", "bun.lockb", "poetry.lock")

_SUPPORTED_NAMES = frozenset(
    {
        "package-lock.json",
        "bun.lock",
        "Cargo.lock",
        "uv.lock",
        "go.mod",
        "pyproject.toml",
        "soldeer.lock",
        "foundry.toml",
        ".gitmodules",
    }
)

_REQUIREMENT = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*==\s*([A-Za-z0-9][A-Za-z0-9.!+_-]*)(?:[\s;\\].*)?$"
)
_DIRECT_REQUIREMENT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*@\s*(\S+)")
_SPECIFIER = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(.*)$")
_CLAUSE = re.compile(r"^(===|==|~=|>=|>)\s*([A-Za-z0-9][A-Za-z0-9.!+_*-]*)$")
_UV_LOCAL_SOURCES = frozenset({"path", "directory", "editable", "virtual"})
_GITLINK = re.compile(r"^160000 commit ([0-9a-f]{40})\t")


def discover(repo: Path) -> list[Path]:
    """Return the tracked lockfiles and manifests of a repository, sorted."""
    listing = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "-z"], check=True, capture_output=True, text=True
    ).stdout
    found: list[Path] = []
    for rel in listing.split("\0"):
        if not rel:
            continue
        parts = rel.split("/")
        if "node_modules" in parts[:-1]:
            continue
        if _is_known_file(parts[-1]):
            found.append(repo / rel)
    return sorted(found)


def _is_known_file(name: str) -> bool:
    if name in _SUPPORTED_NAMES or name in UNSUPPORTED:
        return True
    return name.startswith("requirements") and name.endswith(".txt")


def parse(repo: Path, path: Path) -> list[Dep]:
    """Parse one discovered file into dependencies, dropping exact duplicates."""
    manifest = path.relative_to(repo).as_posix()
    if path.name in UNSUPPORTED:
        raise ConfigError(f"unsupported lockfile: {manifest}")
    try:
        deps = _dispatch(repo, path, path.read_text(), manifest)
    except ValueError as error:
        raise ConfigError(f"cannot parse {manifest}: {error}") from error
    return list(dict.fromkeys(deps))


def _dispatch(repo: Path, path: Path, text: str, manifest: str) -> list[Dep]:
    name = path.name
    if name.startswith("requirements"):
        return _parse_requirements(text, manifest)
    match name:
        case "package-lock.json":
            return _parse_package_lock(text, manifest)
        case "bun.lock":
            return _parse_bun_lock(text, manifest)
        case "Cargo.lock":
            return _parse_cargo_lock(text, manifest)
        case "uv.lock":
            return _parse_uv_lock(text, manifest)
        case "go.mod":
            return _parse_go_mod(text, manifest)
        case "soldeer.lock":
            return _parse_soldeer_lock(text, manifest)
        case "pyproject.toml":
            return _parse_pyproject(path, text, manifest)
        case "foundry.toml":
            return _parse_foundry(path, text, manifest)
        case ".gitmodules":
            return _parse_gitmodules(repo, text, manifest)
    raise ConfigError(f"not a recognized lockfile: {manifest}")


_NPM_GIT_PREFIXES = ("git+", "git:", "git@", "github:")
_NODE_MODULES = "/node_modules/"


def _npm_git_dep(spec: str, manifest: str, entry: str) -> Dep:
    """Build a git Dep from an npm git spec of the form <repo>#<commit>."""
    repo, marker, ref = spec.partition("#")
    if not marker or not ref:
        raise ConfigError(f"{manifest}: git source without commit: {entry}")
    if repo.startswith("github:"):
        repo = f"https://github.com/{repo[len('github:') :]}"
    return Dep("git", normalize_git_url(repo), ref, manifest)


def _has_shrinkwrap_ancestor(key: str, packages: dict[str, Any]) -> bool:
    """True when a package that ships its own npm-shrinkwrap.json contains this entry."""
    for match in re.finditer(_NODE_MODULES, key):
        if packages.get(key[: match.start()], {}).get("hasShrinkwrap"):
            return True
    return False


def _package_lock_name(key: str) -> str:
    """The package name in a package-lock key, keeping an ``@scope/`` prefix."""
    if "node_modules/" in key:
        return key.rpartition("node_modules/")[2]
    parts = key.split("/")
    if len(parts) >= 2 and parts[-2].startswith("@"):
        return "/".join(parts[-2:])
    return parts[-1]


def _parse_package_lock(text: str, manifest: str) -> list[Dep]:
    packages = json.loads(text).get("packages")
    if packages is None:
        raise ConfigError(
            f"unsupported package-lock.json lockfileVersion 1: {manifest}; "
            "regenerate it with npm 7 or newer"
        )
    # A workspace member is the target of a link entry and has no resolved of its own.
    link_targets = {e["resolved"] for e in packages.values() if e.get("link") and "resolved" in e}
    deps: list[Dep] = []
    for key, entry in packages.items():
        if key == "" or entry.get("link") or key in link_targets:
            continue
        resolved = entry.get("resolved")
        name = _package_lock_name(key)
        if resolved is None:
            # A key outside node_modules with no resolved is a local folder.
            if "node_modules/" not in key:
                continue
            if entry.get("inBundle") or _has_shrinkwrap_ancestor(key, packages):
                continue
            raise ConfigError(f"{manifest}: entry without resolved: {key}")
        if resolved.startswith("file:"):
            continue
        if resolved.startswith("http"):
            if "/-/" in resolved:
                # An aliased install has a path name that differs from the real package name.
                deps.append(Dep("npm", entry.get("name", name), entry["version"], manifest))
            else:
                deps.append(Dep("url", entry.get("name", name), resolved, manifest))
        elif resolved.startswith(_NPM_GIT_PREFIXES):
            deps.append(_npm_git_dep(resolved, manifest, key))
        else:
            raise ConfigError(f"{manifest}: unrecognized resolved {resolved!r}: {key}")
    return deps


def _strip_trailing_commas(text: str) -> str:
    """Drop commas that precede a closing brace or bracket, outside of strings."""
    out: list[str] = []
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char == ",":
            following = text[index + 1 :].lstrip()
            if following[:1] in ("}", "]"):
                continue
        out.append(char)
    return "".join(out)


def _parse_bun_lock(text: str, manifest: str) -> list[Dep]:
    deps: list[Dep] = []
    for key, entry in json.loads(_strip_trailing_commas(text)).get("packages", {}).items():
        # A git spec contains an "@" too, so split at the first "@" after the name.
        separator = entry[0].find("@", 1)
        if separator < 0:
            raise ConfigError(f"{manifest}: unrecognized entry: {key}")
        name, spec = entry[0][:separator], entry[0][separator + 1 :]
        if spec.startswith(("workspace:", "file:", "link:")):
            continue
        if len(entry) > 1 and entry[1] == "":
            deps.append(Dep("npm", name, spec, manifest))
        elif spec.startswith(("github:", "git+", "git:")):
            deps.append(_npm_git_dep(spec, manifest, key))
        elif spec.startswith(("http://", "https://")):
            deps.append(Dep("url", name, spec, manifest))
        else:
            raise ConfigError(f"{manifest}: unrecognized source {spec!r}: {key}")
    return deps


def _git_source(url: str, manifest: str) -> Dep:
    """Build a git Dep from a lockfile URL of the form <repo>?rev=...#<sha>."""
    repo, _, sha = url.partition("#")
    return Dep("git", normalize_git_url(repo.split("?", 1)[0]), sha, manifest)


def _parse_cargo_lock(text: str, manifest: str) -> list[Dep]:
    deps: list[Dep] = []
    for package in tomllib.loads(text).get("package", []):
        source = package.get("source")
        if source is None:
            continue
        if source.startswith("git+"):
            if "#" not in source:
                raise ConfigError(f"git source without commit: {package['name']}")
            deps.append(_git_source(source, manifest))
        else:
            deps.append(Dep("cargo", package["name"], package["version"], manifest))
    return deps


def _parse_uv_lock(text: str, manifest: str) -> list[Dep]:
    deps: list[Dep] = []
    for package in tomllib.loads(text).get("package", []):
        source = package.get("source")
        if source is None:
            continue
        name = normalize_pypi(package["name"])
        if "registry" in source:
            deps.append(Dep("pypi", name, package["version"], manifest))
        elif "git" in source:
            deps.append(_git_source(source["git"], manifest))
        elif "url" in source:
            deps.append(Dep("url", name, source["url"], manifest))
        elif not source or not source.keys() <= _UV_LOCAL_SOURCES:
            raise ConfigError(f"{manifest}: unrecognized source for {package['name']}")
    return deps


def _go_directives(text: str) -> list[tuple[str, list[str]]]:
    """Flatten go.mod into (directive, words) pairs, expanding parenthesized blocks."""
    directives: list[tuple[str, list[str]]] = []
    block = ""
    for raw in text.splitlines():
        words = raw.split("//", 1)[0].split()
        if not words:
            continue
        if block:
            if words == [")"]:
                block = ""
            else:
                directives.append((block, words))
        elif len(words) == 2 and words[1] == "(":
            block = words[0]
        else:
            directives.append((words[0], words[1:]))
    return directives


def _go_replacements(
    directives: list[tuple[str, list[str]]], manifest: str
) -> dict[tuple[str, str | None], list[str]]:
    """Map (module, version or None) of each replace directive to its target words."""
    replacements: dict[tuple[str, str | None], list[str]] = {}
    for directive, words in directives:
        if directive != "replace":
            continue
        if "=>" not in words or words.index("=>") not in (1, 2) or len(words) < 3:
            raise ConfigError(f"{manifest}: cannot read replace directive: {' '.join(words)}")
        arrow = words.index("=>")
        version = words[1] if arrow == 2 else None
        replacements[(words[0], version)] = words[arrow + 1 :]
    return replacements


def _parse_go_mod(text: str, manifest: str) -> list[Dep]:
    directives = _go_directives(text)
    replacements = _go_replacements(directives, manifest)
    deps: list[Dep] = []
    for directive, words in directives:
        if directive != "require" or len(words) < 2:
            continue
        module, version = words[0], words[1]
        target = replacements.get((module, version)) or replacements.get((module, None))
        if target is None:
            deps.append(Dep("go", module, version, manifest))
        elif target[0] not in (".", "..") and not target[0].startswith(("./", "../", "/")):
            if len(target) < 2:
                raise ConfigError(f"{manifest}: replace without a target version: {module}")
            deps.append(Dep("go", target[0], target[1], manifest))
    return deps


def _requirement_git_dep(address: str, manifest: str) -> Dep:
    """Build a git Dep from git+<scheme>://<host>/<path>[@<ref>][#fragment]."""
    scheme, _, rest = address.removeprefix("git+").partition("://")
    host, _, path = rest.split("#", 1)[0].partition("/")
    path, marker, ref = path.rpartition("@") if "@" in path else (path, "", "")
    return Dep(
        "git", normalize_git_url(f"{scheme}://{host}/{path}"), ref if marker else "HEAD", manifest
    )


def _parse_requirements(text: str, manifest: str) -> list[Dep]:
    deps: list[Dep] = []
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].strip().removeprefix("-e ").strip()
        direct = _DIRECT_REQUIREMENT.match(line)
        if direct:
            name, address = normalize_pypi(direct.group(1)), direct.group(2)
            if address.startswith("git+"):
                deps.append(_requirement_git_dep(address, manifest))
            elif address.startswith(("http://", "https://")):
                deps.append(Dep("url", name, address, manifest))
            elif not address.startswith(("file:", ".", "/")):
                raise ConfigError(f"{manifest}: unrecognized direct address: {line}")
            continue
        if line.startswith(("http://", "https://")):
            address = line.split()[0]
            deps.append(Dep("url", urlsplit(address).path.rsplit("/", 1)[-1], address, manifest))
            continue
        if line.startswith("git+"):
            deps.append(_requirement_git_dep(line.split()[0], manifest))
            continue
        match = _REQUIREMENT.match(line)
        if match:
            deps.append(Dep("pypi", normalize_pypi(match.group(1)), match.group(2), manifest))
    return deps


def _pyproject_requirements(project: dict[str, Any]) -> list[str]:
    requirements: list[str] = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        requirements.extend(extra)
    return requirements


def _parse_pyproject(path: Path, text: str, manifest: str) -> list[Dep]:
    if (path.parent / "uv.lock").exists():
        return []
    deps: list[Dep] = []
    for requirement in _pyproject_requirements(tomllib.loads(text).get("project", {})):
        match = _SPECIFIER.match(requirement.split(";", 1)[0].strip())
        if match is None:
            continue
        name = normalize_pypi(match.group(1))
        clauses = [_CLAUSE.match(clause.strip()) for clause in match.group(2).split(",")]
        for parsed in clauses:
            if parsed and is_prerelease("pypi", parsed.group(2)):
                deps.append(Dep("pypi", name, parsed.group(2), manifest, resolved=False))
                break
        else:
            only = clauses[0] if len(clauses) == 1 else None
            if only and only.group(1) in ("==", "===") and "*" not in only.group(2):
                deps.append(Dep("pypi", name, only.group(2), manifest))
    return deps


def _parse_soldeer_lock(text: str, manifest: str) -> list[Dep]:
    deps: list[Dep] = []
    for entry in tomllib.loads(text).get("dependencies", []):
        if "git" in entry:
            deps.append(Dep("git", normalize_git_url(entry["git"]), entry["rev"], manifest))
        else:
            deps.append(Dep("soldeer", entry["name"], entry["version"], manifest))
    return deps


def _parse_foundry(path: Path, text: str, manifest: str) -> list[Dep]:
    locked: set[str] = set()
    soldeer = path.parent / "soldeer.lock"
    if soldeer.exists():
        locked = {
            entry["name"] for entry in tomllib.loads(soldeer.read_text()).get("dependencies", [])
        }
    deps: list[Dep] = []
    for name, spec in tomllib.loads(text).get("dependencies", {}).items():
        if name in locked:
            continue
        if isinstance(spec, str):
            deps.append(Dep("soldeer", name, spec, manifest))
        elif isinstance(spec, dict) and "git" in spec:
            ref = spec.get("rev") or spec.get("tag")
            if ref is None:
                ref = f"branch:{spec['branch']}" if "branch" in spec else "HEAD"
            deps.append(Dep("git", normalize_git_url(spec["git"]), ref, manifest))
        elif isinstance(spec, dict) and "version" in spec:
            deps.append(Dep("soldeer", name, spec["version"], manifest))
        else:
            raise ConfigError(f"{manifest}: unrecognized dependency: {name}")
    return deps


def _parse_gitmodules(repo: Path, text: str, manifest: str) -> list[Dep]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read_string(text)
    deps: list[Dep] = []
    for section in parser.sections():
        submodule_path = parser.get(section, "path")
        tree = subprocess.run(
            ["git", "-C", str(repo), "ls-tree", "HEAD", "--", submodule_path],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        gitlink = _GITLINK.match(tree)
        if gitlink:
            url = normalize_git_url(parser.get(section, "url"))
            deps.append(Dep("git", url, gitlink.group(1), manifest))
    return deps
