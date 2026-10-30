"""HTTP access with retries, behind a small protocol so tests can fake it."""

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any, Protocol

USER_AGENT = "dep-gate/0.1 (+https://gitlab.com/quip.network)"
TIMEOUT_SECONDS = 20
MAX_RETRIES = 3
BACKOFF_START_SECONDS = 1.0
BACKOFF_CAP_SECONDS = 30.0
RETRY_AFTER_CAP_SECONDS = 60.0


class LookupFailed(Exception):
    """A registry or remote lookup failed."""

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"{url}: {reason}")
        self.url = url
        self.reason = reason


class Http(Protocol):
    """The two requests the registry layer needs."""

    def get_json(self, url: str, headers: Mapping[str, str] | None = None) -> Any: ...

    def get_bytes(self, url: str) -> bytes: ...


def _retry_after(value: str | None) -> float | None:
    if value is None or not value.strip().isdigit():
        return None
    return min(float(value.strip()), RETRY_AFTER_CAP_SECONDS)


class UrllibHttp:
    """Http implementation on urllib. Retries 429 and 5xx with exponential backoff."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def get_json(self, url: str, headers: Mapping[str, str] | None = None) -> Any:
        body = self._fetch(url, headers)
        try:
            return json.loads(body)
        except ValueError as exc:
            raise LookupFailed(url, f"invalid JSON: {exc}") from exc

    def get_bytes(self, url: str) -> bytes:
        return self._fetch(url, None)

    def _fetch(self, url: str, headers: Mapping[str, str] | None) -> bytes:
        merged = {"User-Agent": USER_AGENT, **(headers or {})}
        delay = BACKOFF_START_SECONDS
        for attempt in range(MAX_RETRIES + 1):
            retry_after: float | None = None
            try:
                request = urllib.request.Request(url, headers=merged)
                with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                    data: bytes = response.read()
                    return data
            except urllib.error.HTTPError as exc:
                retry_after = _retry_after(exc.headers.get("Retry-After"))
                status = exc.code
                exc.close()
                if status != 429 and status < 500:
                    raise LookupFailed(url, f"HTTP {status}") from exc
                if attempt == MAX_RETRIES:
                    raise LookupFailed(url, f"HTTP {status} after {MAX_RETRIES} retries") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise LookupFailed(url, str(exc)) from exc
            self._sleep(retry_after if retry_after is not None else delay)
            delay = min(delay * 2, BACKOFF_CAP_SECONDS)
        raise LookupFailed(url, "retries exhausted")  # pragma: no cover
