"""Version classification and name normalization."""

import re
from urllib.parse import urlsplit

from dep_gate.models import Ecosystem

STABLE_TAG_PATTERN = r"^([A-Za-z][A-Za-z0-9_]*-)*v?[0-9]+\.[0-9]+\.[0-9]+$"

_STABLE_TAG = re.compile(STABLE_TAG_PATTERN)
_SEMVER_PRERELEASE = re.compile(r"^v?[0-9]+(\.[0-9]+)*-")
_PYPI_PRERELEASE = re.compile(r"(a|b|c|rc|alpha|beta|pre|preview|dev)[0-9]*", re.IGNORECASE)
_PYPI_RELEASE = re.compile(r"^(v|[0-9]+!)?[0-9]+(\.[0-9]+)*")
_SCP_URL = re.compile(r"^(?:[^@/]+@)?([^:/]+):(?!//)(.+)$")


def is_stable_tag(tag: str) -> bool:
    """Return True when a git tag names a stable X.Y.Z release."""
    return _STABLE_TAG.match(tag) is not None


def is_prerelease(ecosystem: Ecosystem, version: str) -> bool:
    """Return True when version is a prerelease. Not defined for the git ecosystem."""
    if ecosystem == "git":
        raise ValueError("is_prerelease does not apply to the git ecosystem")
    if ecosystem == "pypi":
        return _is_pypi_prerelease(version)
    if ecosystem in ("npm", "cargo") and version[:1] in "=^~":
        version = version[1:]
    core = version.split("+", 1)[0]
    return _SEMVER_PRERELEASE.match(core) is not None


def _is_pypi_prerelease(version: str) -> bool:
    release = _PYPI_RELEASE.match(version.strip())
    if release is None:
        return False
    rest = version.strip()[release.end() :].lstrip(".-_")
    return _PYPI_PRERELEASE.match(rest) is not None or (
        # A dev release can follow a post release, such as 1.0.post1.dev2.
        ".dev" in rest.lower()
    )


def normalize_pypi(name: str) -> str:
    """Normalize a PyPI project name following PEP 503."""
    return re.sub(r"[-_.]+", "-", name).lower()


def normalize_git_url(url: str) -> str:
    """Turn a git remote in any common form into a plain https URL without .git."""
    url = url.strip()
    if url.startswith("git+"):
        url = url[len("git+") :]
    if "://" not in url:
        scp = _SCP_URL.match(url)
        if scp is None:
            raise ValueError(f"unrecognized git URL: {url}")
        host, path = scp.groups()
    else:
        parts = urlsplit(url)
        host = parts.hostname or ""
        path = parts.path
    path = path.strip("/").removesuffix(".git")
    return f"https://{host}/{path}"
