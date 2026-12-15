"""정적 사이트: run --once 한 바퀴, 공개용 제목 가리기, 정적 사이트 내보내기, 상시 서버용 바꿔 끼우기."""

import json

from conftest import T0, rss
from test_summaries import FakeClient, labeler

from newsradar import dashboard
from newsradar.cli import run_once
from newsradar.config import Feed
from newsradar.dashboard import HIDDEN_TITLE
from newsradar.site import export_site, publish_site

FEEDS = (
    Feed(id="a", outlet="가나일보", url="https://feeds.example.com/a.xml"),
    Feed(id="b", outlet="다라신문", url="https://feeds.example.com/b.xml"),
    Feed(id="c", outlet="마바경제", url="https://feeds.example.com/c.xml"),
    Feed(id="y", outlet="막힌통신", url="https://feeds.example.com/y.xml", ai_allowed=False),
)
EVENT = "한강 다리 밤샘 통제 출근길 우회 안내"
FILLER = {"a": "지역 축제 개막 앞두고 준비 한창", "b": "프로야구 겨울 이적 시장 막바지",
          "c": "반도체 수출 석 달째 늘어", "y": "남부 지방 내일 비 소식"}


def serve(rig, at, extra=()):
    """피드마다 단신 하나와, 같은 사건 기사 하나씩(extra가 있으면)."""
    for f in FEEDS:
        entries = [(f"{FILLER[f.id]} {at - T0}", f"https://{f.id}.example.com/n{at}", None)]
        if f.id in extra:
            entries.insert(0, (f"{EVENT} {f.outlet}" if f.id != "y" else EVENT, f"https://{f.id}.example.com/e", None))
        rig.server.set(f.url, rss([(t, u, _pub(at - 300)) for t, u, _ in entries]))


def _pub(t):
    from conftest import rfc822

    return rfc822(t)


def test_run_once_then_export(make_rig, tmp_path):
    rig = make_rig(feeds=FEEDS)
    serve(rig, T0)
    assert run_once(rig.conn, rig.config, rig.collector, None, clock=rig.clock) == 0
    rig.clock.advance(900)
    serve(rig, T0 + 900, extra=("a", "b", "c", "y"))
    client = FakeClient()
    assert run_once(rig.conn, rig.config, rig.collector, labeler(client), clock=rig.clock) == 0
    now = rig.clock.t
    issue = rig.rows("SELECT story_id FROM trend_snapshots WHERE at = ? AND is_issue = 1", now)
    assert len(issue) == 1
    sid = issue[0]["story_id"]
    assert rig.rows("SELECT status FROM story_labels WHERE story_id = ?", sid)[0]["status"] == "ok"
    # 막힌 언론사의 제목은 AI에도 가지 않는다
    assert not any("막힌통신" in r["messages"][0]["content"] for r in client.requests)

    out = tmp_path / "site"
    info = export_site(rig.conn, out, now, cadence_s=900)
    assert info["hidden_title_outlets"] == ["막힌통신"]
    html = (out / "index.html").read_text(encoding="utf-8")
    assert '<meta name="newsradar-static" content="900">' in html
    assert "Content-Security-Policy" in html and 'src="app.js"' in html
    assert (out / "app.js").exists() and (out / "style.css").exists()
    for name in ("andi.js", "andi.glb", "andi-light.webp", "andi-dark.webp", "CREDITS.txt"):
        assert (out / "andi" / name).stat().st_size > 0
    fonts = out / "fonts" / "pretendard"  # Pretendard 글꼴도 함께 싣고, 페이지의 CSP가 허용한다
    assert (fonts / "pretendard.css").exists() and (fonts / "LICENSE.txt").exists()
    assert len(list((fonts / "woff2-dynamic-subset").glob("*.woff2"))) > 50
    assert "font-src 'self'" in html
    ov = json.loads((out / "data" / "overview-6.json").read_text(encoding="utf-8"))
    assert ov["ai"]["labels"][str(sid)]["name"]
    story = json.loads((out / "data" / "story" / f"{sid}.json").read_text(encoding="utf-8"))
    blocked = next(a for a in story["articles"] if a["outlet"] == "막힌통신")
    assert blocked["title"] == HIDDEN_TITLE and blocked["url"] == "https://y.example.com/e"
    # 막힌 언론사만 쓴 제목은 어느 파일에도 없다
    for path in out.rglob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert f'"{EVENT}"' not in text and FILLER["y"] not in text
    # 다시 만들면 지난 파일은 남지 않는다
    (out / "stale.txt").write_text("x")
    export_site(rig.conn, out, now, cadence_s=900)
    assert not (out / "stale.txt").exists()


def test_run_once_reports_total_failure(make_rig):
    rig = make_rig(feeds=FEEDS)
    for f in FEEDS:
        rig.server.set(f.url, status=503)
    assert run_once(rig.conn, rig.config, rig.collector, None, clock=rig.clock) == 1


def test_display_titles_hide(make_rig):
    rig = make_rig(feeds=FEEDS)
    conn = rig.conn
    with conn:
        s = conn.execute("""INSERT INTO stories (title, first_at, last_at, article_count, outlet_count, updated_at)
                            VALUES ('막힌 제목', 0, 0, 0, 0, 0)""").lastrowid
        for i, (outlet, title) in enumerate((("막힌통신", "막힌 제목"), ("가나일보", "[포토] 현장"),
                                             ("다라신문", "공개 제목"))):
            conn.execute(
                """INSERT INTO articles (url_hash, url, outlet, first_feed_id, title, title_first, published_at,
                       time_flag, backfill, first_seen_at, last_seen_at, story_id)
                   VALUES (?, ?, ?, 'a', ?, ?, ?, 'ok', 0, ?, ?, ?)""",
                (f"h{i}", f"https://x/{i}", outlet, title, title, T0 + i * 60, T0 + i * 60, T0 + i * 60, s),
            )
    hide = frozenset({"막힌통신"})
    assert dashboard.display_titles(conn, [s], T0 + 600) == {s: "막힌 제목"}  # 가리지 않으면 그대로
    assert dashboard.display_titles(conn, [s], T0 + 600, hide) == {s: "공개 제목"}  # 사진 제목은 건너뛴다
    assert dashboard.display_titles(conn, [s], T0 + 60, hide) == {s: "[포토] 현장"}  # 일반 제목을 보기 전
    assert dashboard.display_titles(conn, [s], T0, hide) == {s: HIDDEN_TITLE}  # 막힌 기사만 봤을 때


def test_publish_site_swaps_link(make_rig, tmp_path):
    rig = make_rig(feeds=FEEDS)
    serve(rig, T0)
    run_once(rig.conn, rig.config, rig.collector, None, clock=rig.clock)
    out = tmp_path / "www" / "site"
    out.mkdir(parents=True)
    (out / "old.txt").write_text("예전 방식으로 만든 진짜 폴더")
    info = publish_site(rig.conn, out, rig.clock.t, cadence_s=60, live=True)
    assert out.is_symlink() and not (out / "old.txt").exists()
    first = out.resolve()
    html = (out / "index.html").read_text(encoding="utf-8")
    assert '<meta name="newsradar-live" content="1">' in html and '<meta name="newsradar-static" content="60">' in html
    assert info["live"] is True and json.loads((out / "data" / "site.json").read_text(encoding="utf-8"))["live"]
    publish_site(rig.conn, out, rig.clock.t + 60, cadence_s=60, live=True)
    assert out.resolve() != first and not first.exists()  # 지난 폴더는 지운다
    assert sorted(p.name for p in out.parent.iterdir() if not p.name.startswith(".site-")) == ["site"]
    assert len([p for p in out.parent.iterdir() if p.name.startswith(".site-")]) == 1  # 지금 폴더 하나만
    assert (out / "data" / "overview-6.json").exists()
    # 데모용(live가 아님)에는 서버 안내를 달지 않는다
    export_site(rig.conn, tmp_path / "demo", rig.clock.t, cadence_s=300)
    assert "newsradar-live" not in (tmp_path / "demo" / "index.html").read_text(encoding="utf-8")
