import pytest

from dep_gate.models import Ecosystem
from dep_gate.versions import is_prerelease, is_stable_tag, normalize_git_url, normalize_pypi


@pytest.mark.parametrize("tag", ["v0.3.0", "0.1.0", "quip-id-v0.2.0", "sdk-v0.2.0", "v1.1.0"])
def test_stable_tags(tag: str) -> None:
    assert is_stable_tag(tag)


@pytest.mark.parametrize(
    "tag",
    [
        "v0.2.1-rc9",
        "sdk-v0.3.0-beta.8",
        "mainnet-beta",
        "faucet-119-rc1",
        "orbit-2026-07-27",
        "v1.0.0-rc.1.2.3",
        "test2",
        "polkadot-stable2603",
    ],
)
def test_non_stable_tags(tag: str) -> None:
    assert not is_stable_tag(tag)


@pytest.mark.parametrize(
    ("eco", "ver", "pre"),
    [
        ("npm", "0.3.0-beta.8", True),
        ("npm", "1.2.3", False),
        ("npm", "1.2.3+build.1", False),
        ("npm", "^1.2.3-rc.1", True),
        ("cargo", "=0.0.0-rc9", True),
        ("cargo", "0.2.1-rc6", True),
        ("cargo", "1.0.229", False),
        ("pypi", "0.0.1rc2", True),
        ("pypi", "1.0b1", True),
        ("pypi", "2.0.dev3", True),
        ("pypi", "1.0.post1", False),
        ("pypi", "0.4.4", False),
        ("go", "v0.0.0-20240101120000-abcdef123456", True),
        ("go", "v1.2.3", False),
        ("go", "v2.0.0+incompatible", False),
        ("soldeer", "5.6.0-rc.1", True),
        ("soldeer", "0.1.26", False),
    ],
)
def test_is_prerelease(eco: Ecosystem, ver: str, pre: bool) -> None:
    assert is_prerelease(eco, ver) is pre


def test_normalize_pypi() -> None:
    assert normalize_pypi("Quip_Solver.Core") == "quip-solver-core"


@pytest.mark.parametrize(
    "url",
    [
        "git@gitlab.com:quip.network/quip-validator.git",
        "ssh://git@gitlab.com/quip.network/quip-validator.git",
        "git+https://gitlab.com/quip.network/quip-validator.git"
        "?rev=7754efa#7754efa2bbc42cfcf60bb21af8d22b29bd30b67c",
        "https://gitlab.com/quip.network/quip-validator",
    ],
)
def test_normalize_git_url(url: str) -> None:
    assert normalize_git_url(url) == "https://gitlab.com/quip.network/quip-validator"
