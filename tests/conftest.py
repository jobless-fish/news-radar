from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx
import pytest

from newsradar.collector import Collector
from newsradar.config import Config, Feed, Settings
from newsradar.db import connect
from newsradar.fetcher import Fetcher

# 2026-12-15 10:00 KST
T0 = int(datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc).timestamp())


def rfc822(epoch: int, offset: str = "+0900") -> str:
    """epoch를 'Tue, 15 Dec 2026 10:00:00 +0900' 꼴로 만든다."""
    sign = 1 if offset[0] == "+" else -1
    shift = sign * (int(offset[1:3]) * 3600 + int(offset[-2:]) * 60)
    return datetime.fromtimestamp(epoch + shift, timezone.utc).strftime(f"%a, %d %b %Y %H:%M:%S {offset}")


def rss(items: list[tuple[str, str, str | None]], title: str = "테스트 피드") -> bytes:
    body = []
    for t, link, date in items:
        date_xml = f"<pubDate>{date}</pubDate>" if date else ""
        body.append(f"<item><title><![CDATA[{t}]]></title><link>{link}</link>{date_xml}"
                    f"<description><![CDATA[<p>본문은 저장하지 않는다</p>]]></description></item>")
    return (f'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>{title}</title>'
            f"<link>https://news.example.com</link>{''.join(body)}</channel></rss>").encode("utf-8")


def items(n: int, start: int, base: str = "https://news.example.com/article/", step_s: int = 60,
          offset: int = 0) -> list[tuple[str, str, str]]:
    """최신순 기사 n건. start가 가장 최근 기사 시각."""
    return [(f"기사 {offset + i}", f"{base}{offset + i}", rfc822(start - i * step_s)) for i in range(n)]


@dataclass
class Route:
    body: bytes = b""
    etag: str | None = None
    status: int = 200
    honor_conditional: bool = True
    headers: dict = field(default_factory=dict)


class FakeServer:
    def __init__(self):
        self.routes: dict[str, Route] = {}
        self.requests: list[httpx.Request] = []

    def set(self, url: str, body: bytes = b"", **kw) -> None:
        self.routes[url] = Route(body=body, **kw)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes[str(request.url)]
        if route.status >= 400:
            return httpx.Response(route.status, headers=route.headers)
        if route.etag and route.honor_conditional and request.headers.get("if-none-match") == route.etag:
            return httpx.Response(304, headers={"etag": route.etag})
        headers = {"etag": route.etag} if route.etag else {}
        return httpx.Response(200, content=route.body, headers=headers)


class Clock:
    def __init__(self, t: int):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: int) -> None:
        self.t += seconds


@dataclass
class Rig:
    collector: Collector
    server: FakeServer
    clock: Clock
    config: Config

    @property
    def conn(self):
        return self.collector.conn

    def rows(self, sql: str, *params):
        return self.conn.execute(sql, params).fetchall()


FEED_A = Feed(id="a", outlet="가나일보", url="https://feeds.example.com/a.xml")
FEED_B = Feed(id="b", outlet="가나일보", url="https://feeds.example.com/b.xml", category="정치")


@pytest.fixture
def make_rig(tmp_path):
    rigs = []

    def _make(feeds=(FEED_A,), **settings) -> Rig:
        base = dict(db_path=str(tmp_path / "news.db"), jitter_frac=0.0, workers=2)
        config = Config(settings=Settings(**{**base, **settings}), feeds=tuple(feeds))
        server = FakeServer()
        clock = Clock(T0)
        fetcher = Fetcher(config.settings, transport=httpx.MockTransport(server.handler))
        conn = connect(config.settings.db_path)
        collector = Collector(conn, config, fetcher, clock=clock, rng=random.Random(0))
        rig = Rig(collector, server, clock, config)
        rigs.append((fetcher, conn))
        return rig

    yield _make
    for fetcher, conn in rigs:
        fetcher.close()
        conn.close()
