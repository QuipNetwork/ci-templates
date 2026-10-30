"""Tests for UrllibHttp and Registry."""

import io
import json
import os
import tarfile
import threading
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from dep_gate.gitremote import GitRemote
from dep_gate.http import LookupFailed, UrllibHttp
from dep_gate.models import Dep
from dep_gate.registries import Registry

NOW = datetime(2026, 10, 30, tzinfo=UTC)
MIN_AGE = timedelta(days=7)
SHA = "d" * 40


class FakeHttp:
    def __init__(
        self, responses: dict[str, Any] | None = None, blobs: dict[str, bytes] | None = None
    ) -> None:
        self.responses = responses or {}
        self.blobs = blobs or {}
        self.calls: list[str] = []
        self.headers: list[Mapping[str, str] | None] = []
        self.times: list[float] = []
        self.clock: Clock | None = None

    def get_json(self, url: str, headers: Mapping[str, str] | None = None) -> Any:
        self.calls.append(url)
        self.headers.append(headers)
        if self.clock is not None:
            self.times.append(self.clock.now)
        value = self.responses.get(url)
        if value is None:
            raise LookupFailed(url, "404")
        if isinstance(value, Exception):
            raise value
        return value

    def get_bytes(self, url: str) -> bytes:
        self.calls.append(url)
        if url not in self.blobs:
            raise LookupFailed(url, "404")
        return self.blobs[url]


class FakeGit(GitRemote):
    def __init__(
        self, tags: dict[str, str] | None = None, dates: dict[str, datetime] | None = None
    ):
        self.tags = tags or {}
        self.dates = dates or {}

    def stable_tag_for(self, url: str, commit: str) -> str | None:
        return None

    def commit_for_tag(self, url: str, tag: str) -> str | None:
        return self.tags.get(tag)

    def commit_date(self, url: str, commit: str) -> datetime | None:
        return self.dates.get(commit)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make(
    tmp_path: Path, http: FakeHttp, git: GitRemote | None = None, clock: Clock | None = None
) -> Registry:
    clock = clock or Clock()
    http.clock = clock
    return Registry(
        http,
        git or FakeGit(),
        tmp_path / "cache",
        NOW,
        MIN_AGE,
        clock=clock,
        sleep=clock.sleep,
    )


def dep(eco: Any, name: str, version: str, manifest: str = "m", resolved: bool = True) -> Dep:
    return Dep(eco, name, version, manifest, resolved)


def utc(
    year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0, micro: int = 0
) -> datetime:
    return datetime(year, month, day, hour, minute, second, micro, tzinfo=UTC)


def crates_batch(*crates: tuple[str, str]) -> dict[str, Any]:
    return {"crates": [{"id": n, "updated_at": u} for n, u in crates]}


def batch_url(*names: str) -> str:
    ids = "&".join(f"ids%5B%5D={n}" for n in names)
    return f"https://crates.io/api/v1/crates?{ids}&per_page=100"


def test_npm_scoped_url_encoding(tmp_path: Path) -> None:
    url = "https://registry.npmjs.org/@quip.network%2fethereum-sdk"
    http = FakeHttp({url: {"time": {"0.1.7": "2025-06-03T14:52:42.123Z"}, "versions": {}}})
    d = dep("npm", "@quip.network/ethereum-sdk", "0.1.7")
    result = make(tmp_path, http).published([d])
    assert http.calls == [url]
    assert result == {d: utc(2025, 6, 3, 14, 52, 42, 123000)}


def test_crates_batch_skips_per_version_for_old_crates(tmp_path: Path) -> None:
    old = (NOW - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    http = FakeHttp({batch_url("serde"): crates_batch(("serde", old))})
    d = dep("cargo", "serde", "1.0.200")
    result = make(tmp_path, http).published([d])
    assert not any("/crates/serde/" in c for c in http.calls)
    assert result[d] == NOW - timedelta(days=30)


def test_crates_per_version_for_recent_crates(tmp_path: Path) -> None:
    recent = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    http = FakeHttp(
        {
            batch_url("serde"): crates_batch(("serde", recent)),
            "https://crates.io/api/v1/crates/serde/1.0.200": {
                "version": {"created_at": "2024-05-01T16:00:47.5+00:00"}
            },
        }
    )
    d = dep("cargo", "serde", "1.0.200")
    result = make(tmp_path, http).published([d])
    assert result[d] == utc(2024, 5, 1, 16, 0, 47, 500000)


def test_crates_throttle_one_per_second(tmp_path: Path) -> None:
    recent = (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    http = FakeHttp(
        {
            batch_url("a", "b"): crates_batch(("a", recent), ("b", recent)),
            "https://crates.io/api/v1/crates/a/1.0.0": {"version": {"created_at": recent}},
            "https://crates.io/api/v1/crates/b/1.0.0": {"version": {"created_at": recent}},
        }
    )
    clock = Clock()
    reg = make(tmp_path, http, clock=clock)
    reg.published([dep("cargo", "a", "1.0.0"), dep("cargo", "b", "1.0.0")])
    assert len(http.times) == 3
    assert all(b - a >= 1.0 for a, b in zip(http.times, http.times[1:], strict=False))


def test_crates_user_agent_header(tmp_path: Path) -> None:
    old = (NOW - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    http = FakeHttp({batch_url("serde"): crates_batch(("serde", old))})
    make(tmp_path, http).published([dep("cargo", "serde", "1.0.200")])
    headers = http.headers[0] or {}
    assert headers["User-Agent"] == "quip-dep-gate (ops@quip.network)"


def test_pypi_earliest_upload(tmp_path: Path) -> None:
    url = "https://pypi.org/pypi/my-pkg/1.0/json"
    http = FakeHttp(
        {
            url: {
                "urls": [
                    {"upload_time_iso_8601": "2026-10-15T07:04:41.500000Z"},
                    {"upload_time_iso_8601": "2026-10-15T07:04:41.000000Z"},
                ]
            }
        }
    )
    d = dep("pypi", "My_Pkg", "1.0")
    assert make(tmp_path, http).published([d])[d] == utc(2026, 10, 15, 7, 4, 41)
    assert http.calls == [url]


def test_go_module_case_escaping(tmp_path: Path) -> None:
    url = "https://proxy.golang.org/github.com/!burnt!sushi/toml/@v/v1.0.0.info"
    http = FakeHttp({url: {"Time": "2024-11-07T21:27:58Z"}})
    d = dep("go", "github.com/BurntSushi/toml", "v1.0.0")
    assert make(tmp_path, http).published([d])[d] == utc(2024, 11, 7, 21, 27, 58)


def test_soldeer_paging_matches_version(tmp_path: Path) -> None:
    base = "https://api.soldeer.xyz/api/v1/revision?project_name=solady&limit=100&offset="
    page0 = [{"version": f"0.0.{i}", "created_at": "2020-01-01T00:00:00Z"} for i in range(100)]
    page1 = [
        {"version": "0.1.26", "created_at": "2025-08-25T15:30:04.7Z"},
        {"version": "0.1.26", "created_at": "2025-08-25T15:30:07.3Z"},
    ]
    http = FakeHttp(
        {base + "0": {"data": page0}, base + "100": {"data": page1}, base + "200": {"data": []}}
    )
    d = dep("soldeer", "solady", "0.1.26")
    assert make(tmp_path, http).published([d])[d] == utc(2025, 8, 25, 15, 30, 7, 300000)
    assert len(http.calls) == 3


def test_lookup_failure_returns_none_not_raise(tmp_path: Path) -> None:
    ok = "https://pypi.org/pypi/good/1.0/json"
    http = FakeHttp(
        {
            ok: {"urls": [{"upload_time_iso_8601": "2026-10-15T07:04:41Z"}]},
            "https://pypi.org/pypi/bad/1.0/json": LookupFailed("u", "boom"),
        }
    )
    good, bad = dep("pypi", "good", "1.0"), dep("pypi", "bad", "1.0")
    result = make(tmp_path, http).published([good, bad])
    assert result[good] == utc(2026, 10, 15, 7, 4, 41)
    assert result[bad] is None


def test_published_dedups_same_package_across_manifests(tmp_path: Path) -> None:
    url = "https://pypi.org/pypi/pkg/1.0/json"
    http = FakeHttp({url: {"urls": [{"upload_time_iso_8601": "2026-10-15T07:04:41Z"}]}})
    a, b = dep("pypi", "pkg", "1.0", "a.txt"), dep("pypi", "pkg", "1.0", "b.txt")
    result = make(tmp_path, http).published([a, b])
    assert http.calls == [url]
    assert result[a] == result[b] is not None


def test_published_skips_unresolved(tmp_path: Path) -> None:
    http = FakeHttp()
    d = dep("pypi", "pkg", ">=1", resolved=False)
    assert make(tmp_path, http).published([d]) == {d: None}
    assert http.calls == []


def test_cache_hit_skips_http(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "published.json").write_text(json.dumps({"pypi:pkg@1.0": "2026-10-15T07:04:41+00:00"}))
    http = FakeHttp()
    d = dep("pypi", "pkg", "1.0")
    assert make(tmp_path, http).published([d])[d] == utc(2026, 10, 15, 7, 4, 41)
    assert http.calls == []


def test_cache_written_atomically_and_excludes_upper_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replaced: list[tuple[str, str]] = []
    real_replace = os.replace

    def spy(src: Any, dst: Any) -> None:
        replaced.append((str(src), str(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    old = (NOW - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    http = FakeHttp(
        {
            batch_url("serde"): crates_batch(("serde", old)),
            "https://pypi.org/pypi/pkg/1.0/json": {
                "urls": [{"upload_time_iso_8601": "2026-10-15T07:04:41Z"}]
            },
        }
    )
    deps = [dep("cargo", "serde", "1.0.200"), dep("pypi", "pkg", "1.0"), dep("pypi", "no", "1")]
    make(tmp_path, http).published(deps)
    cache = tmp_path / "cache"
    assert [dst for _, dst in replaced] == [str(cache / "published.json")]
    assert replaced[0][0] != replaced[0][1]
    assert [p.name for p in cache.iterdir()] == ["published.json"]
    stored = json.loads((cache / "published.json").read_text())
    assert list(stored) == ["pypi:pkg@1.0"]


def test_npm_source_commit_git_head(tmp_path: Path) -> None:
    url = "https://registry.npmjs.org/pkg"
    http = FakeHttp({url: {"time": {}, "versions": {"1.0.0": {"gitHead": SHA}, "2.0.0": {}}}})
    reg = make(tmp_path, http)
    assert reg.source_commit(dep("npm", "pkg", "1.0.0")) == SHA
    assert reg.source_commit(dep("npm", "pkg", "2.0.0")) is None
    assert reg.source_commit(dep("npm", "missing", "1.0.0")) is None


def vcs_crate(sha: str) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        body = json.dumps({"git": {"sha1": sha}, "path_in_vcs": ""}).encode()
        info = tarfile.TarInfo("foo-1.0.0/.cargo_vcs_info.json")
        info.size = len(body)
        tar.addfile(info, io.BytesIO(body))
    return raw.getvalue()


def test_cargo_source_commit_from_vcs_info(tmp_path: Path) -> None:
    crate_url = "https://static.crates.io/crates/foo/foo-1.0.0.crate"
    http = FakeHttp(blobs={crate_url: vcs_crate(SHA)})
    reg = make(tmp_path, http)
    assert reg.source_commit(dep("cargo", "foo", "1.0.0")) == SHA
    assert http.times == []  # static download is not a throttled API call
    assert reg.source_commit(dep("cargo", "bar", "1.0.0")) is None


def test_cargo_source_commit_without_vcs_info(tmp_path: Path) -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        info = tarfile.TarInfo("foo-1.0.0/Cargo.toml")
        tar.addfile(info, io.BytesIO(b""))
    http = FakeHttp(blobs={"https://static.crates.io/crates/foo/foo-1.0.0.crate": raw.getvalue()})
    assert make(tmp_path, http).source_commit(dep("cargo", "foo", "1.0.0")) is None


def test_go_source_commit(tmp_path: Path) -> None:
    url = "https://proxy.golang.org/golang.org/x/text/@v/v0.20.0.info"
    http = FakeHttp({url: {"Time": "2024-11-07T21:27:58Z", "Origin": {"Hash": SHA}}})
    assert make(tmp_path, http).source_commit(dep("go", "golang.org/x/text", "v0.20.0")) == SHA


def test_pypi_and_soldeer_have_no_source_commit(tmp_path: Path) -> None:
    reg = make(tmp_path, FakeHttp())
    assert reg.source_commit(dep("pypi", "pkg", "1.0")) is None
    assert reg.source_commit(dep("soldeer", "solady", "0.1.26")) is None


def test_git_commit_dep(tmp_path: Path) -> None:
    when = utc(2024, 1, 2, 3, 4, 5)
    git = FakeGit(dates={SHA: when})
    reg = make(tmp_path, FakeHttp(), git)
    d = dep("git", "https://github.com/o/r", SHA)
    assert reg.source_commit(d) == SHA
    assert reg.published([d])[d] == when


def test_git_tag_dep_resolves_through_tag(tmp_path: Path) -> None:
    when = utc(2024, 1, 2, 3, 4, 5)
    git = FakeGit(tags={"v1.0.0": SHA}, dates={SHA: when})
    reg = make(tmp_path, FakeHttp(), git)
    tagged = dep("git", "https://github.com/o/r", "v1.0.0")
    unknown = dep("git", "https://github.com/o/r", "v9.9.9")
    assert reg.source_commit(tagged) == SHA
    assert reg.published([tagged, unknown]) == {tagged: when, unknown: None}
    assert reg.source_commit(unknown) is None


# UrllibHttp against a local server


class _State:
    status = 429
    headers_out: dict[str, str] = {}
    body = b"{}"
    declared_length: int | None = None
    hits = 0


class _Handler(BaseHTTPRequestHandler):
    state: _State = _State()

    def do_GET(self) -> None:
        self.state.hits += 1
        self.send_response(self.state.status)
        for k, v in self.state.headers_out.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(self.state.declared_length or len(self.state.body)))
        self.end_headers()
        self.wfile.write(self.state.body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


class _Server:
    def __init__(self, httpd: ThreadingHTTPServer) -> None:
        self._httpd = httpd
        self.state = _State()
        _Handler.state = self.state

    def __call__(
        self, status: int, headers: dict[str, str] | None = None, body: bytes = b"{}"
    ) -> str:
        self.state.status = status
        self.state.headers_out = headers or {}
        self.state.body = body
        return f"http://127.0.0.1:{self.port}/x"

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])


@pytest.fixture
def server() -> Iterator[_Server]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield _Server(httpd)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def test_http_retries_429_then_raises(server: _Server) -> None:
    url = server(429)
    sleeps: list[float] = []
    with pytest.raises(LookupFailed) as exc:
        UrllibHttp(sleep=sleeps.append).get_json(url)
    assert exc.value.url == url
    assert server.state.hits == 4
    assert sleeps == [1, 2, 4]


def test_http_honors_retry_after(server: _Server) -> None:
    url = server(503, {"Retry-After": "7"})
    sleeps: list[float] = []
    with pytest.raises(LookupFailed):
        UrllibHttp(sleep=sleeps.append).get_json(url)
    assert sleeps == [7, 7, 7]


def test_http_no_retry_on_404(server: _Server) -> None:
    url = server(404)
    sleeps: list[float] = []
    with pytest.raises(LookupFailed):
        UrllibHttp(sleep=sleeps.append).get_json(url)
    assert server.state.hits == 1
    assert sleeps == []


def test_http_success_json_and_bytes(server: _Server) -> None:
    url = server(200, body=b'{"a": 1}')
    http = UrllibHttp(sleep=lambda _s: None)
    assert http.get_json(url) == {"a": 1}
    assert http.get_bytes(url) == b'{"a": 1}'


def test_http_bad_json_raises_lookup_failed(server: _Server) -> None:
    url = server(200, body=b"not json")
    with pytest.raises(LookupFailed):
        UrllibHttp(sleep=lambda _s: None).get_json(url)


def test_http_incomplete_read_raises_lookup_failed(server: _Server) -> None:
    url = server(200, body=b"{}")
    server.state.declared_length = 100
    with pytest.raises(LookupFailed):
        UrllibHttp(sleep=lambda _s: None).get_json(url)


def test_http_auth_header_not_sent_across_hosts(server: _Server) -> None:
    url = server(302, {"Location": f"http://localhost:{server.port}/y"})
    with pytest.raises(LookupFailed, match="redirect"):
        UrllibHttp(sleep=lambda _s: None).get_json(url, {"PRIVATE-TOKEN": "secret"})
    assert server.state.hits == 1


class _NoCallHttp:
    def get_json(self, url: str, headers: Mapping[str, str] | None = None) -> Any:
        raise AssertionError(f"unexpected call {url}")

    def get_bytes(self, url: str) -> bytes:
        raise AssertionError(f"unexpected call {url}")


def test_source_commit_unresolved_makes_no_call(tmp_path: Path) -> None:
    reg = Registry(_NoCallHttp(), FakeGit(), tmp_path, NOW, MIN_AGE)
    assert reg.source_commit(dep("npm", "pkg", "^1", resolved=False)) is None


def test_corrupt_cached_time_is_a_miss(tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "published.json").write_text(json.dumps({"pypi:pkg@1.0": "not a time"}))
    url = "https://pypi.org/pypi/pkg/1.0/json"
    http = FakeHttp({url: {"urls": [{"upload_time_iso_8601": "2026-10-15T07:04:41Z"}]}})
    d = dep("pypi", "pkg", "1.0")
    assert make(tmp_path, http).published([d])[d] == utc(2026, 10, 15, 7, 4, 41)
    assert http.calls == [url]


def test_tag_git_dep_not_cached_under_tag(tmp_path: Path) -> None:
    when = utc(2024, 1, 2, 3, 4, 5)
    git = FakeGit(tags={"v1.0.0": SHA}, dates={SHA: when})
    d = dep("git", "https://github.com/o/r", "v1.0.0")
    assert make(tmp_path, FakeHttp(), git).published([d])[d] == when
    cache = tmp_path / "cache" / "published.json"
    assert not cache.exists() or "git:https://github.com/o/r@v1.0.0" not in cache.read_text()
