"""Git remote queries: tags through git ls-remote, commit dates through host APIs."""

import os
import re
import subprocess
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

from dep_gate.http import Http, LookupFailed
from dep_gate.versions import is_stable_tag

LS_REMOTE_TIMEOUT_SECONDS = 30
_PEELED = "^{}"
_SHA = re.compile(r"^[0-9a-f]{40}$")


def parse_time(value: str) -> datetime:
    """Parse an ISO 8601 time into an aware UTC datetime. Naive input counts as UTC."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _run_ls_remote(url: str) -> str | None:
    """Run git ls-remote --tags. Returns stdout, or None on any failure."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--tags", "--", url],
            capture_output=True,
            text=True,
            timeout=LS_REMOTE_TIMEOUT_SECONDS,
            env=env,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


class GitRemote:
    """Queries about a remote git repository. Every failure gives None."""

    def __init__(
        self,
        http: Http,
        env: Mapping[str, str] | None = None,
        ls_remote: Callable[[str], str | None] = _run_ls_remote,
    ) -> None:
        self._http = http
        self._env = os.environ if env is None else env
        self._ls_remote = ls_remote
        self._tags: dict[str, dict[str, str] | None] = {}

    def reachable(self, url: str) -> bool:
        """Return True when the tags of url can be listed. This may run ls-remote."""
        return self._tag_map(url) is not None

    def stable_tag_for(self, url: str, commit: str) -> str | None:
        """Return a stable X.Y.Z tag that points at commit, or None."""
        tags = self._tag_map(url)
        if tags is None:
            return None
        matches = sorted(t for t, sha in tags.items() if sha == commit and is_stable_tag(t))
        return matches[0] if matches else None

    def commit_for_tag(self, url: str, tag: str) -> str | None:
        """Return the commit a tag points at (peeled for annotated tags), or None."""
        tags = self._tag_map(url)
        return None if tags is None else tags.get(tag)

    def commit_date(self, url: str, commit: str) -> datetime | None:
        """Return the committer date of a commit on GitHub or GitLab, or None."""
        parts = urlsplit(url)
        path = parts.path.strip("/")
        try:
            if parts.hostname == "github.com":
                headers = {"Accept": "application/vnd.github+json"}
                if token := self._env.get("GITHUB_TOKEN"):
                    headers["Authorization"] = f"Bearer {token}"
                api = f"https://api.github.com/repos/{path}/commits/{commit}"
                data = self._http.get_json(api, headers)
                return parse_time(str(data["commit"]["committer"]["date"]))
            if parts.hostname == "gitlab.com":
                headers = {}
                if token := self._env.get("GITLAB_TOKEN"):
                    headers["PRIVATE-TOKEN"] = token
                elif job_token := self._env.get("CI_JOB_TOKEN"):
                    headers["JOB-TOKEN"] = job_token
                api = (
                    f"https://gitlab.com/api/v4/projects/{quote(path, safe='')}"
                    f"/repository/commits/{commit}"
                )
                data = self._http.get_json(api, headers)
                return parse_time(str(data["committed_date"]))
        except (LookupFailed, KeyError, TypeError, ValueError):
            return None
        return None

    def _remote_url(self, url: str) -> str:
        parts = urlsplit(url)
        token = self._env.get("CI_JOB_TOKEN")
        if parts.hostname == "gitlab.com" and token:
            return f"https://gitlab-ci-token:{token}@gitlab.com{parts.path}"
        return url

    def _tag_map(self, url: str) -> dict[str, str] | None:
        if url not in self._tags:
            output = self._ls_remote(self._remote_url(url))
            self._tags[url] = None if output is None else _parse_ls_remote(output)
        return self._tags[url]


def _parse_ls_remote(output: str) -> dict[str, str]:
    """Map tag name to commit. A peeled entry wins over the tag object entry."""
    direct: dict[str, str] = {}
    peeled: dict[str, str] = {}
    for line in output.splitlines():
        sha, _, ref = line.partition("\t")
        if not ref.startswith("refs/tags/") or not _SHA.match(sha):
            continue
        name = ref.removeprefix("refs/tags/")
        if name.endswith(_PEELED):
            peeled[name.removesuffix(_PEELED)] = sha
        else:
            direct[name] = sha
    return {**direct, **peeled}
