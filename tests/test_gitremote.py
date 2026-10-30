"""Tests for GitRemote."""

import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from conftest import run_git
from dep_gate.gitremote import GitRemote
from dep_gate.http import LookupFailed

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_RC = "c" * 40

LS_REMOTE = (
    f"{SHA_B}\trefs/tags/v0.5.0\n"
    f"{SHA_A}\trefs/tags/v0.5.0^{{}}\n"
    f"{SHA_RC}\trefs/tags/v0.6.0-rc1\n"
    f"{SHA_B}\trefs/tags/light-1.0.0\n"
)


class FakeHttp:
    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple[str, Mapping[str, str] | None]] = []

    def get_json(self, url: str, headers: Mapping[str, str] | None = None) -> Any:
        self.calls.append((url, headers))
        if url not in self.responses:
            raise LookupFailed(url, "404")
        return self.responses[url]

    def get_bytes(self, url: str) -> bytes:
        raise AssertionError("unused")


class Runner:
    def __init__(self, output: str | None = LS_REMOTE) -> None:
        self.output = output
        self.urls: list[str] = []

    def __call__(self, url: str) -> str | None:
        self.urls.append(url)
        return self.output


def make(
    runner: Runner | None = None,
    http: FakeHttp | None = None,
    env: Mapping[str, str] | None = None,
) -> GitRemote:
    return GitRemote(http or FakeHttp(), env=env or {}, ls_remote=runner or Runner())


def test_git_stable_tag_for_peeled_commit() -> None:
    git = make()
    assert git.stable_tag_for("https://github.com/o/r", SHA_A) == "v0.5.0"
    assert git.stable_tag_for("https://github.com/o/r", SHA_RC) is None


def test_git_stable_tag_for_lightweight_tag() -> None:
    assert make().stable_tag_for("https://github.com/o/r", SHA_B) == "light-1.0.0"


def test_git_commit_for_tag_prefers_peeled() -> None:
    git = make()
    assert git.commit_for_tag("https://github.com/o/r", "v0.5.0") == SHA_A
    assert git.commit_for_tag("https://github.com/o/r", "v0.6.0-rc1") == SHA_RC
    assert git.commit_for_tag("https://github.com/o/r", "nope") is None


def test_git_ls_remote_failure_gives_none() -> None:
    git = make(Runner(None))
    assert git.commit_for_tag("https://github.com/o/r", "v1.0.0") is None
    assert git.stable_tag_for("https://github.com/o/r", SHA_A) is None


def test_git_ls_remote_cached_per_url() -> None:
    runner = Runner()
    git = make(runner)
    git.commit_for_tag("https://github.com/o/r", "v0.5.0")
    git.stable_tag_for("https://github.com/o/r", SHA_A)
    assert runner.urls == ["https://github.com/o/r"]


def test_git_gitlab_url_uses_job_token() -> None:
    runner = Runner()
    git = make(runner, env={"CI_JOB_TOKEN": "tok"})
    git.commit_for_tag("https://gitlab.com/g/p", "v0.5.0")
    git.commit_for_tag("https://github.com/o/r", "v0.5.0")
    assert runner.urls == ["https://gitlab-ci-token:tok@gitlab.com/g/p", "https://github.com/o/r"]


def test_git_commit_date_github_and_gitlab() -> None:
    gh = f"https://api.github.com/repos/o/r/commits/{SHA_A}"
    gl = f"https://gitlab.com/api/v4/projects/grp%2Fsub%2Fproj/repository/commits/{SHA_A}"
    http = FakeHttp(
        {
            gh: {"commit": {"committer": {"date": "2024-05-01T16:00:47Z"}}},
            gl: {"committed_date": "2024-05-01T18:00:47.000+02:00"},
        }
    )
    git = make(http=http, env={"GITHUB_TOKEN": "ghtok"})
    expected = datetime(2024, 5, 1, 16, 0, 47, tzinfo=UTC)
    assert git.commit_date("https://github.com/o/r", SHA_A) == expected
    assert git.commit_date("https://gitlab.com/grp/sub/proj", SHA_A) == expected
    gh_headers = http.calls[0][1] or {}
    assert gh_headers["Authorization"] == "Bearer ghtok"
    assert "PRIVATE-TOKEN" not in (http.calls[1][1] or {})


@pytest.mark.parametrize(
    ("env", "header", "value"),
    [
        ({"GITLAB_TOKEN": "p", "CI_JOB_TOKEN": "j"}, "PRIVATE-TOKEN", "p"),
        ({"CI_JOB_TOKEN": "j"}, "JOB-TOKEN", "j"),
    ],
)
def test_git_gitlab_token_headers(env: dict[str, str], header: str, value: str) -> None:
    gl = f"https://gitlab.com/api/v4/projects/g%2Fp/repository/commits/{SHA_A}"
    http = FakeHttp({gl: {"committed_date": "2024-05-01T16:00:47Z"}})
    make(http=http, env=env).commit_date("https://gitlab.com/g/p", SHA_A)
    assert (http.calls[0][1] or {}).get(header) == value


def test_git_commit_date_failure_is_none() -> None:
    assert make().commit_date("https://github.com/o/r", SHA_A) is None


def test_git_unknown_host_none() -> None:
    http = FakeHttp()
    assert make(http=http).commit_date("https://example.com/o/r", SHA_A) is None
    assert http.calls == []


def test_git_real_ls_remote(git_repo: Path) -> None:
    run_git(git_repo, "tag", "-a", "v1.2.3", "-m", "release")
    rev = subprocess.run(
        ["git", "-C", str(git_repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    head = rev.stdout.strip()
    git = GitRemote(FakeHttp())
    assert git.commit_for_tag(str(git_repo), "v1.2.3") == head
    assert git.stable_tag_for(str(git_repo), head) == "v1.2.3"
    assert GitRemote(FakeHttp()).commit_for_tag(str(git_repo / "missing"), "v1.2.3") is None


def test_git_reachable_reflects_ls_remote() -> None:
    assert make().reachable("https://github.com/o/r") is True
    assert make(Runner(None)).reachable("https://github.com/o/r") is False


def test_git_reachable_uses_cached_tag_map() -> None:
    runner = Runner()
    git = make(runner)
    git.reachable("https://github.com/o/r")
    git.stable_tag_for("https://github.com/o/r", SHA_A)
    assert runner.urls == ["https://github.com/o/r"]
