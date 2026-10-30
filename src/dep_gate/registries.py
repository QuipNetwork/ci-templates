"""Publish times and source commits per registry, with a persistent cache."""

import io
import json
import os
import re
import tarfile
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from dep_gate.gitremote import GitRemote, parse_time
from dep_gate.http import USER_AGENT, Http, LookupFailed
from dep_gate.models import Dep
from dep_gate.versions import normalize_pypi

CRATES_API = "https://crates.io/api/v1"
CRATES_BATCH_SIZE = 100
CRATES_INTERVAL_SECONDS = 1.0
SOLDEER_PAGE_SIZE = 100
SOLDEER_MAX_PAGES = 1000
_COMMIT = re.compile(r"^[0-9a-f]{40}$")

_Key = tuple[str, str, str]
_LOOKUP_ERRORS = (LookupFailed, KeyError, IndexError, TypeError, ValueError, tarfile.TarError)


@dataclass(frozen=True)
class Release:
    """What a registry says about one release."""

    published: datetime | None
    source_commit: str | None


def _go_escape(text: str) -> str:
    return "".join(f"!{c.lower()}" if c.isupper() else c for c in text)


def _is_tag_dep(key: _Key) -> bool:
    """A git Dep pinned by tag. Tags can move, so these are never cached."""
    return key[0] == "git" and not _COMMIT.match(key[2])


def _cache_key(key: _Key) -> str:
    ecosystem, name, version = key
    return f"{ecosystem}:{name}@{version}"


class Registry:
    """Look up publish times and source commits. Failures give None, never raise."""

    def __init__(
        self,
        http: Http,
        git: GitRemote,
        cache_dir: Path,
        now: datetime,
        min_age: timedelta,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = http
        self._git = git
        self._cache_path = cache_dir / "published.json"
        self._now = now
        self._min_age = min_age
        self._clock = clock
        self._sleep = sleep
        self._last_crates_call: float | None = None
        self._documents: dict[str, Any] = {}
        self._cache: dict[str, str] | None = None

    def published(self, deps: Sequence[Dep]) -> dict[Dep, datetime | None]:
        """Return the latest possible publish time per dependency, None when unknown."""
        keys: dict[_Key, None] = {}
        for dep in deps:
            if dep.resolved:
                keys[(dep.ecosystem, dep.name, dep.version)] = None
        found: dict[_Key, datetime | None] = {}
        cache = self._load_cache()
        pending: list[_Key] = []
        for key in keys:
            cached = cache.get(_cache_key(key))
            try:
                if cached is None:
                    raise ValueError("no cache entry")
                found[key] = parse_time(cached)
            except ValueError:
                pending.append(key)

        bounds = self._crate_bounds([k for k in pending if k[0] == "cargo"])
        fresh: dict[str, str] = {}
        for key in pending:
            time_, exact = self._published_one(key, bounds)
            found[key] = time_
            if time_ is not None and exact and not _is_tag_dep(key):
                fresh[_cache_key(key)] = time_.isoformat()
        if fresh:
            cache.update(fresh)
            self._save_cache(cache)
        return {
            dep: found.get((dep.ecosystem, dep.name, dep.version)) if dep.resolved else None
            for dep in deps
        }

    def source_commit(self, dep: Dep) -> str | None:
        """Return the commit a release was built from, or None."""
        if not dep.resolved:
            return None
        try:
            return self._source_commit(dep)
        except _LOOKUP_ERRORS:
            return None

    def _published_one(
        self, key: _Key, bounds: dict[str, datetime]
    ) -> tuple[datetime | None, bool]:
        """Return (time, exact). exact is False for a crates.io upper bound."""
        ecosystem, name, version = key
        try:
            if ecosystem == "cargo" and name in bounds:
                return bounds[name], False
            return self._lookup_time(key), True
        except _LOOKUP_ERRORS:
            return None, True

    def _lookup_time(self, key: _Key) -> datetime | None:
        ecosystem, name, version = key
        if ecosystem == "npm":
            return parse_time(self._npm(name)["time"][version])
        if ecosystem == "cargo":
            data = self._crates_get(f"{CRATES_API}/crates/{quote(name)}/{quote(version)}")
            return parse_time(data["version"]["created_at"])
        if ecosystem == "pypi":
            url = f"https://pypi.org/pypi/{quote(normalize_pypi(name))}/{quote(version)}/json"
            uploads = [
                parse_time(u["upload_time_iso_8601"]) for u in self._http.get_json(url)["urls"]
            ]
            return min(uploads) if uploads else None
        if ecosystem == "go":
            return parse_time(self._go(name, version)["Time"])
        if ecosystem == "soldeer":
            return self._soldeer_time(name, version)
        if ecosystem == "git":
            commit = version if _COMMIT.match(version) else self._git.commit_for_tag(name, version)
            return None if commit is None else self._git.commit_date(name, commit)
        return None

    def _source_commit(self, dep: Dep) -> str | None:
        name, version = dep.name, dep.version
        if dep.ecosystem == "npm":
            head = self._npm(name)["versions"][version].get("gitHead")
            return str(head) if head else None
        if dep.ecosystem == "cargo":
            return self._cargo_commit(name, version)
        if dep.ecosystem == "go":
            origin = self._go(name, version).get("Origin") or {}
            return str(origin["Hash"]) if origin.get("Hash") else None
        if dep.ecosystem == "git":
            return version if _COMMIT.match(version) else self._git.commit_for_tag(name, version)
        return None

    # npm and go documents are shared by the publish time and source commit lookups.

    def _npm(self, name: str) -> Any:
        url = f"https://registry.npmjs.org/{name.replace('/', '%2f')}"
        if url not in self._documents:
            self._documents[url] = self._http.get_json(url)
        return self._documents[url]

    def _go(self, module: str, version: str) -> Any:
        url = f"https://proxy.golang.org/{_go_escape(module)}/@v/{_go_escape(version)}.info"
        if url not in self._documents:
            self._documents[url] = self._http.get_json(url)
        return self._documents[url]

    def _soldeer_time(self, name: str, version: str) -> datetime | None:
        matches: list[datetime] = []
        for page in range(SOLDEER_MAX_PAGES):
            offset = page * SOLDEER_PAGE_SIZE
            url = (
                "https://api.soldeer.xyz/api/v1/revision"
                f"?project_name={quote(name)}&limit={SOLDEER_PAGE_SIZE}&offset={offset}"
            )
            entries = self._http.get_json(url)["data"]
            if not entries:
                break
            matches.extend(parse_time(e["created_at"]) for e in entries if e["version"] == version)
        return max(matches) if matches else None

    def _cargo_commit(self, name: str, version: str) -> str | None:
        url = f"https://static.crates.io/crates/{quote(name)}/{quote(name)}-{quote(version)}.crate"
        blob = self._http.get_bytes(url)
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for member in tar:
                if member.isfile() and member.name.endswith("/.cargo_vcs_info.json"):
                    handle = tar.extractfile(member)
                    if handle is None:
                        return None
                    sha = json.load(handle)["git"]["sha1"]
                    return str(sha) if _COMMIT.match(str(sha)) else None
        return None

    def _crate_bounds(self, keys: list[_Key]) -> dict[str, datetime]:
        """Batch crates.io lookups. Return updated_at for crates older than min_age."""
        names = sorted({name for _, name, _ in keys})
        cutoff = self._now - self._min_age
        bounds: dict[str, datetime] = {}
        for start in range(0, len(names), CRATES_BATCH_SIZE):
            chunk = names[start : start + CRATES_BATCH_SIZE]
            ids = "&".join(f"ids%5B%5D={quote(n)}" for n in chunk)
            url = f"{CRATES_API}/crates?{ids}&per_page={CRATES_BATCH_SIZE}"
            try:
                data = self._crates_get(url)
                for crate in data["crates"]:
                    updated = parse_time(crate["updated_at"])
                    if updated < cutoff:
                        bounds[crate["id"]] = updated
            except _LOOKUP_ERRORS:
                continue
        return bounds

    def _crates_get(self, url: str) -> Any:
        """GET a crates.io API URL, at most one request per second."""
        if self._last_crates_call is not None:
            wait = CRATES_INTERVAL_SECONDS - (self._clock() - self._last_crates_call)
            if wait > 0:
                self._sleep(wait)
        self._last_crates_call = self._clock()
        return self._http.get_json(url, {"User-Agent": USER_AGENT})

    def _load_cache(self) -> dict[str, str]:
        if self._cache is None:
            try:
                loaded = json.loads(self._cache_path.read_text())
            except (OSError, ValueError):
                loaded = {}
            self._cache = (
                {k: v for k, v in loaded.items() if isinstance(v, str)}
                if isinstance(loaded, dict)
                else {}
            )
        return self._cache

    def _save_cache(self, cache: dict[str, str]) -> None:
        directory = self._cache_path.parent
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w", dir=directory, prefix="published.", suffix=".tmp", delete=False
            ) as handle:
                json.dump(cache, handle, indent=2, sort_keys=True)
                tmp_name = handle.name
            os.replace(tmp_name, self._cache_path)
        except OSError:
            return
