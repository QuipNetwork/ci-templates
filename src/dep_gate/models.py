"""Data model shared by the dependency gate modules."""

from dataclasses import dataclass
from typing import Literal

Ecosystem = Literal["npm", "cargo", "pypi", "go", "git", "soldeer", "url"]
ProblemKind = Literal["prerelease", "too-new", "unverifiable", "allowlist-mismatch"]


@dataclass(frozen=True)
class Dep:
    """One dependency read from a manifest or lockfile.

    For the git ecosystem, name is the normalized https URL and version is the
    40-hex commit. resolved is False for a declared specifier with no lockfile.
    """

    ecosystem: Ecosystem
    name: str
    version: str
    manifest: str
    resolved: bool = True


@dataclass(frozen=True)
class Problem:
    """A policy finding for one dependency."""

    dep: Dep
    kind: ProblemKind
    detail: str
    manifests: tuple[str, ...]


class ConfigError(Exception):
    """Raised when the gate configuration or allowlist is invalid."""
