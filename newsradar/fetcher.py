"""피드 HTTP 요청. 조건부 GET(ETag, Last-Modified)을 쓰고, 오류는 예외 대신 결과로 돌려준다."""

from __future__ import annotations

import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

import httpx

from .config import Settings

ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.5"


@dataclass(frozen=True)
class FetchResult:
    status: int | None
    body: bytes | None = None
    etag: str | None = None
    last_modified: str | None = None
    duration_ms: int = 0
    error: str | None = None
    retry_after_s: int | None = None


def _retry_after(value: str | None, now: float) -> int | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        return max(0, int(parsedate_to_datetime(value).timestamp() - now))
    except (TypeError, ValueError):
        return None


class Fetcher:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.max_bytes = settings.max_bytes
        self.client = httpx.Client(
            timeout=settings.timeout_s,
            follow_redirects=True,
            headers={"User-Agent": settings.user_agent, "Accept": ACCEPT},
            transport=transport,
        )

    def close(self) -> None:
        self.client.close()

    def fetch(self, url: str, *, etag: str | None = None, last_modified: str | None = None) -> FetchResult:
        headers = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        started = time.monotonic()

        def elapsed() -> int:
            return int((time.monotonic() - started) * 1000)

        try:
            with self.client.stream("GET", url, headers=headers) as resp:
                if resp.status_code == 304:
                    return FetchResult(
                        304,
                        etag=resp.headers.get("etag") or etag,
                        last_modified=resp.headers.get("last-modified") or last_modified,
                        duration_ms=elapsed(),
                    )
                if resp.status_code >= 400:
                    return FetchResult(
                        resp.status_code,
                        duration_ms=elapsed(),
                        error=f"HTTP {resp.status_code}",
                        retry_after_s=_retry_after(resp.headers.get("retry-after"), time.time()),
                    )
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    buf += chunk
                    if len(buf) > self.max_bytes:
                        return FetchResult(resp.status_code, duration_ms=elapsed(),
                                           error=f"응답이 {self.max_bytes} 바이트를 넘음")
                return FetchResult(
                    resp.status_code,
                    body=bytes(buf),
                    etag=resp.headers.get("etag"),
                    last_modified=resp.headers.get("last-modified"),
                    duration_ms=elapsed(),
                )
        except httpx.HTTPError as e:
            message = str(e) or type(e).__name__
            return FetchResult(None, duration_ms=elapsed(), error=f"{type(e).__name__}: {message}"[:300])
