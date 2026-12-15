"""공개용 정적 사이트 만들기 (상시 서버에서 웹 서버가 내려 줄 파일).

공개 화면에는 API 서버(web.py)를 열지 않는다. 대신 그 시각의 화면 데이터를 JSON 파일로 굳혀 내보낸다.
수집은 상시 서버의 run이 계속 하거나, 정해진 간격으로 run --once를 부른 뒤 내보낸다.
화면(app.js)은 이 파일이 있으면 정적 모드로 동작한다.

- AI 키는 페이지에 들어가지 않는다. 요약은 내보내기 전에 DB에 저장된 것만 싣는다.
- 재배포 금지 고지가 있는 언론사(ai_allowed = false)의 기사 제목은 싣지 않고 원문 링크만 남긴다.
- 지난 시각 보기는 지원하지 않는다(시각마다 파일을 만들어야 해서). news-radar serve에서 쓴다.
- 상시 서버(deploy/server-setup.sh)에서는 run이 계속 수집하고, 1분마다 이 파일들을 다시 만들어
  링크만 바꿔 끼운다(publish_site). 웹 서버는 반쯤 만든 폴더를 내보내지 않는다.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from .dashboard import overview, story_flow
from .summaries import blocked_outlets
from .trends import TrendParams

STATIC_DIR = Path(__file__).parent / "static"
HOURS = (3, 6, 12, 24)
# web.py가 헤더로 보내는 것과 같은 정책. frame-ancestors는 meta로 줄 수 없어 뺀다
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
       "font-src 'self'; base-uri 'none'; form-action 'none'")


def _write(path: Path, data: Any) -> int:
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    path.write_text(body, encoding="utf-8")
    return len(body.encode())


def page_html(cadence_s: int, ai_interval_s: int = 0, live: bool = False) -> str:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    marker = '<meta charset="utf-8">'
    if marker not in html:
        raise RuntimeError("index.html에 charset meta가 없습니다")
    extra = (f'\n<meta http-equiv="Content-Security-Policy" content="{CSP}">'
             '\n<meta name="referrer" content="no-referrer">'
             f'\n<meta name="newsradar-static" content="{int(cadence_s)}">'
             f'\n<meta name="newsradar-ai-every" content="{int(ai_interval_s)}">'
             + ('\n<meta name="newsradar-live" content="1">' if live else ""))
    return html.replace(marker, marker + extra, 1)


def export_site(conn: sqlite3.Connection, out: Path, at: int, params: TrendParams = TrendParams(),
                cadence_s: int = 900, ai_interval_s: int = 0, live: bool = False) -> dict[str, Any]:
    """out 폴더에 정적 사이트를 만든다. 이미 있으면 지우고 새로 만든다.

    live: 상시 서버용. 수집은 run이 계속 하고 이 파일은 cadence_s마다 다시 만든다는 안내를 단다."""
    if out.exists():
        shutil.rmtree(out)
    (out / "data" / "story").mkdir(parents=True)
    hide = frozenset(blocked_outlets(conn))
    ids: set[int] = set()
    size = 0
    for hours in HOURS:
        data = overview(conn, at, params, hours=hours, hide=hide, cadence_s=cadence_s)
        ids.update(r["story_id"] for r in data["board"]["rows"])
        ids.update(s["story_id"] for s in data["timeline"]["stories"])
        ids.update(t["story_id"] for r in data["categories"]["rows"] for t in r["top"])
        size += _write(out / "data" / f"overview-{hours}.json", data)
    for sid in sorted(ids):
        flow = story_flow(conn, sid, at, hide)
        if flow is not None:
            size += _write(out / "data" / "story" / f"{sid}.json", flow)
    meta = {"generated_at": at, "cadence_s": cadence_s, "ai_interval_s": ai_interval_s, "live": live,
            "hours": list(HOURS),
            "stories": len(ids),
            "hidden_title_outlets": sorted(hide)}
    _write(out / "data" / "site.json", meta)
    (out / "index.html").write_text(page_html(cadence_s, ai_interval_s, live), encoding="utf-8")
    for name in ("app.js", "style.css"):
        shutil.copyfile(STATIC_DIR / name, out / name)
    shutil.copytree(STATIC_DIR / "andi", out / "andi")  # 앤디 3D(three.js 묶음, 모델, 대체 그림, 저작자 표시)
    shutil.copytree(STATIC_DIR / "fonts", out / "fonts")  # Pretendard 글꼴(조각 woff2, CSS, OFL 라이선스)
    return {**meta, "bytes": size}


def publish_site(conn: sqlite3.Connection, out: Path, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """export_site를 옆 폴더에 만든 뒤 out(심볼릭 링크)만 바꿔 끼운다.

    링크 바꾸기(rename)는 한 번에 일어나서, 웹 서버는 언제나 다 만든 폴더 하나를 본다.
    처음에 out이 진짜 폴더면 지우고 링크로 바꾼다. 지난 폴더는 바꾼 뒤 지운다."""
    out = Path(out)
    parent = out.parent
    parent.mkdir(parents=True, exist_ok=True)
    name = f".{out.name}-{time.time_ns()}"
    info = export_site(conn, parent / name, *args, **kwargs)
    link = parent / f"{name}.link"
    link.symlink_to(name)  # 같은 폴더 안의 상대 경로라 폴더째 옮겨도 된다
    if out.is_dir() and not out.is_symlink():
        shutil.rmtree(out)
    os.replace(link, out)
    for old in parent.glob(f".{out.name}-*"):
        if old.name == name:
            continue
        if old.is_symlink() or old.is_file():
            old.unlink(missing_ok=True)
        else:
            shutil.rmtree(old, ignore_errors=True)
    return info
