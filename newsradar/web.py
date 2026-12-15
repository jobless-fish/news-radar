"""대시보드 웹 서버 (4단계).

표준 라이브러리 http.server로 화면(static/)과 읽기 전용 JSON API를 내보낸다.
요청마다 DB를 읽기 전용으로 새로 열어서, 같은 DB에 쓰는 `run`과 함께 돌려도 된다(WAL).

    GET /api/overview?at=<epoch>&hours=6   화면 한 장에 필요한 데이터 (at을 빼면 지금)
    GET /api/story/<id>?at=<epoch>          묶음 하나가 언론사들 사이에 퍼진 과정
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from .dashboard import overview, story_flow
from .trends import TrendParams

log = logging.getLogger("newsradar.web")

HOURS_CHOICES = (3, 6, 12, 24)
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    # 앤디(3D 앵커 봇): 개요의 브리핑 무대가 보일 때 따로 받는다
    "/andi/andi.js": ("andi/andi.js", "text/javascript; charset=utf-8"),
    "/andi/andi.glb": ("andi/andi.glb", "model/gltf-binary"),
    "/andi/andi-light.webp": ("andi/andi-light.webp", "image/webp"),
    "/andi/andi-dark.webp": ("andi/andi-dark.webp", "image/webp"),
    "/andi/CREDITS.txt": ("andi/CREDITS.txt", "text/plain; charset=utf-8"),
    # Pretendard 글꼴(SIL OFL 1.1): CSS 하나와 한글 조각 woff2들. 브라우저는 화면에 나온 글자의 조각만 받는다
    "/fonts/pretendard/pretendard.css": ("fonts/pretendard/pretendard.css", "text/css; charset=utf-8"),
    "/fonts/pretendard/LICENSE.txt": ("fonts/pretendard/LICENSE.txt", "text/plain; charset=utf-8"),
}
_FONT_PARTS = "fonts/pretendard/woff2-dynamic-subset"
_font_dir = resources.files("newsradar").joinpath("static", *_FONT_PARTS.split("/"))
if _font_dir.is_dir():
    for _f in _font_dir.iterdir():
        if _f.name.endswith(".woff2"):
            STATIC_FILES[f"/{_FONT_PARTS}/{_f.name}"] = (f"{_FONT_PARTS}/{_f.name}", "font/woff2")
SECURITY_HEADERS = {
    # 기사 제목은 피드에서 온 남의 글이다. 화면은 textContent로만 넣고, 스크립트는 우리 파일만 허용한다
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src 'self' data:; font-src 'self'; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
_STORY_PATH = re.compile(r"^/api/story/([0-9]{1,18})$")


class BadRequest(ValueError):
    pass


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], db_path: str | Path, params: TrendParams = TrendParams(),
                 clock=time.time):
        self.db_path = Path(db_path)
        self.params = params
        self.clock = clock
        super().__init__(address, DashboardHandler)

    def read_only(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{quote(str(self.db_path.resolve()))}?mode=ro", uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn


class DashboardHandler(BaseHTTPRequestHandler):
    server: DashboardServer
    server_version = "news-radar"
    sys_version = ""

    def do_GET(self) -> None:  # noqa: N802 (http.server 규약)
        url = urlparse(self.path)
        try:
            if url.path in STATIC_FILES:
                name, ctype = STATIC_FILES[url.path]
                body = resources.files("newsradar").joinpath("static", *name.split("/")).read_bytes()
                self._send(HTTPStatus.OK, body, ctype, cache="no-cache")
            elif url.path == "/api/overview":
                query = parse_qs(url.query)
                at, hours = self._at(query), self._hours(query)
                self._json(self._with_db(lambda c: overview(c, at, self.server.params, hours)))
            elif m := _STORY_PATH.match(url.path):
                at = self._at(parse_qs(url.query))
                data = self._with_db(lambda c: story_flow(c, int(m.group(1)), at))
                if data is None:
                    self._json({"error": "그 시각까지 기사가 없는 묶음입니다"}, HTTPStatus.NOT_FOUND)
                else:
                    self._json(data)
            else:
                self._json({"error": "없는 주소입니다"}, HTTPStatus.NOT_FOUND)
        except BadRequest as e:
            self._json({"error": str(e)}, HTTPStatus.BAD_REQUEST)
        except Exception:
            log.exception("요청 처리 실패: %s", self.path)
            self._json({"error": "서버 오류"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _with_db(self, fn):
        conn = self.server.read_only()
        try:
            return fn(conn)
        finally:
            conn.close()

    def _at(self, query: dict[str, list[str]]) -> int:
        now = int(self.server.clock())
        raw = query.get("at", [""])[0]
        if not raw:
            return now
        if not (raw.isascii() and raw.isdigit()) or len(raw) > 12:
            raise BadRequest("at은 epoch 초입니다")
        return min(int(raw), now)  # 앞으로의 시각은 지금으로 본다

    def _hours(self, query: dict[str, list[str]]) -> int:
        raw = query.get("hours", ["6"])[0]
        if raw not in {str(h) for h in HOURS_CHOICES}:
            raise BadRequest(f"hours는 {', '.join(map(str, HOURS_CHOICES))} 가운데 하나입니다")
        return int(raw)

    def _json(self, data: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        self._send(status, body, "application/json; charset=utf-8", cache="no-store")

    def _send(self, status: HTTPStatus, body: bytes, ctype: str, cache: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 (http.server 규약)
        log.debug("%s %s", self.address_string(), format % args)


def serve(db_path: str | Path, host: str = "127.0.0.1", port: int = 8080,
          params: TrendParams = TrendParams()) -> None:
    server = DashboardServer((host, port), db_path, params)
    log.info("대시보드: http://%s:%d (DB %s, 읽기 전용)", host, server.server_address[1], db_path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
