"""공개용 정적 사이트 만들기 (GitHub Pages 데모).

GitHub Pages는 파일만 내려 주므로 API 서버(web.py)를 둘 수 없다. 대신 정해진 간격으로
수집·판정·AI 요약을 한 번 돌린 뒤(run --once), 그 시각의 화면 데이터를 JSON 파일로 굳혀 내보낸다.
화면(app.js)은 이 파일이 있으면 정적 모드로 동작한다.

- AI 키는 페이지에 들어가지 않는다. 요약은 내보내기 전에 DB에 저장된 것만 싣는다.
- 재배포 금지 고지가 있는 언론사(ai_allowed = false)의 기사 제목은 싣지 않고 원문 링크만 남긴다.
- 지난 시각 보기는 지원하지 않는다(시각마다 파일을 만들어야 해서). news-radar serve에서 쓴다.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from .dashboard import overview, story_flow
from .summaries import blocked_outlets
from .trends import TrendParams

STATIC_DIR = Path(__file__).parent / "static"
HOURS = (3, 6, 12, 24)
# web.py가 헤더로 보내는 것과 같은 정책. frame-ancestors는 meta로 줄 수 없어 뺀다
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
       "base-uri 'none'; form-action 'none'")


def _write(path: Path, data: Any) -> int:
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    path.write_text(body, encoding="utf-8")
    return len(body.encode())


def page_html(cadence_s: int, ai_interval_s: int = 0) -> str:
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    marker = '<meta charset="utf-8">'
    if marker not in html:
        raise RuntimeError("index.html에 charset meta가 없습니다")
    extra = (f'\n<meta http-equiv="Content-Security-Policy" content="{CSP}">'
             '\n<meta name="referrer" content="no-referrer">'
             f'\n<meta name="newsradar-static" content="{int(cadence_s)}">'
             f'\n<meta name="newsradar-ai-every" content="{int(ai_interval_s)}">')
    return html.replace(marker, marker + extra, 1)


def export_site(conn: sqlite3.Connection, out: Path, at: int, params: TrendParams = TrendParams(),
                cadence_s: int = 900, ai_interval_s: int = 0) -> dict[str, Any]:
    """out 폴더에 정적 사이트를 만든다. 이미 있으면 지우고 새로 만든다."""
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
    meta = {"generated_at": at, "cadence_s": cadence_s, "ai_interval_s": ai_interval_s, "hours": list(HOURS),
            "stories": len(ids),
            "hidden_title_outlets": sorted(hide)}
    _write(out / "data" / "site.json", meta)
    (out / "index.html").write_text(page_html(cadence_s, ai_interval_s), encoding="utf-8")
    for name in ("app.js", "style.css"):
        shutil.copyfile(STATIC_DIR / name, out / name)
    (out / ".nojekyll").write_text("")  # 밑줄로 시작하는 파일도 그대로 내보내게
    return {**meta, "bytes": size}
