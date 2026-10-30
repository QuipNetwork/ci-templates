"""Live smoke test against the real registries. Run with: uv run pytest -m live."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dep_gate.gitremote import GitRemote
from dep_gate.http import UrllibHttp
from dep_gate.models import Dep
from dep_gate.registries import Registry

CASES = [
    (Dep("cargo", "serde", "1.0.200", "Cargo.lock"), "2024-05-01T16:00:47Z"),
    (
        Dep("npm", "@quip.network/ethereum-sdk", "0.1.7", "package-lock.json"),
        "2025-06-03T14:52:42Z",
    ),
    (Dep("pypi", "xqsa", "0.4.4", "uv.lock"), "2026-10-15T07:04:41Z"),
    (Dep("go", "golang.org/x/text", "v0.20.0", "go.sum"), "2024-11-07T21:27:58Z"),
    (Dep("soldeer", "solady", "0.1.26", "soldeer.lock"), "2025-08-25T15:30:07Z"),
]


@pytest.mark.live
def test_live_publish_times(tmp_path: Path) -> None:
    http = UrllibHttp()
    # A long min_age forces the exact per-version crates.io call, not the updated_at bound.
    registry = Registry(http, GitRemote(http), tmp_path, datetime.now(UTC), timedelta(days=36500))
    result = registry.published([dep for dep, _ in CASES])
    for dep, expected in CASES:
        found = result[dep]
        assert found is not None, dep
        want = datetime.fromisoformat(expected)
        assert found.replace(microsecond=0) == want, dep
