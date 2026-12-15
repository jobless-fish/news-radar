import itertools
import json
import re
import threading
import urllib.error
import urllib.request

import pytest
from conftest import T0

from newsradar import dashboard
from newsradar.db import connect
from newsradar.trends import TrendParams
from newsradar.web import DashboardServer

OUTLETS = [f"언론{i:02d}" for i in range(10)]
NOW = T0 + 50 * 60  # 10:50 KST. 정각에서 비켜 둬 동시 공개로 잡히지 않게 한다
_ids = itertools.count(1)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "d.db")
    with c:
        for i, o in enumerate(OUTLETS):
            feed(c, f"f{i}", o)
        feed(c, "off", "꺼진일보", enabled=0, note="예비 피드")
    yield c
    c.close()


def feed(conn, fid, outlet, enabled=1, note=None):
    conn.execute(
        """INSERT INTO feeds (id, outlet, url, category, enabled, ai_allowed, tz_policy, note)
           VALUES (?, ?, ?, '전체', ?, 1, 'strict', ?)""",
        (fid, outlet, f"https://feeds.example.com/{fid}.xml", enabled, note),
    )


def story(conn, title):
    return conn.execute(
        """INSERT INTO stories (title, first_at, last_at, article_count, outlet_count, updated_at)
           VALUES (?, 0, 0, 0, 0, 0)""",
        (title,),
    ).lastrowid


def article(conn, story_id, outlet, at, seen=None, title="기사", url=None, backfill=0, flag="ok", section=None):
    n = next(_ids)
    seen = at + 120 if seen is None else seen
    feed_id = f"f{OUTLETS.index(outlet)}" if outlet in OUTLETS else "f0"
    conn.execute(
        """INSERT INTO articles (url_hash, url, outlet, first_feed_id, title, title_first, published_at, time_flag,
               backfill, first_seen_at, last_seen_at, story_id, section)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (f"h{n}", url or f"https://news.example.com/{n}", outlet, feed_id, title, title, at, flag, backfill,
         seen, seen, story_id, section),
    )


def fetch(conn, feed_id, at, outcome="new", status=200, interval=300, error=None):
    conn.execute(
        """INSERT INTO fetch_log (feed_id, fetched_at, http_status, outcome, interval_s, error)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (feed_id, at, status, outcome, interval, error),
    )


def snapshot(conn, at, story_id, is_issue, sources=4):
    conn.execute(
        """INSERT INTO trend_snapshots (at, story_id, rank, heat, outlets, sources, new_outlets, articles, is_issue,
               active_outlets, issue_min) VALUES (?, ?, 1, 1.0, ?, ?, 0, ?, ?, 10, 3)""",
        (at, story_id, sources, sources, sources, int(is_issue)),
    )


def busy_hour(conn):
    """언론사 10곳이 활동하고, 그중 4곳이 '이슈'를, 2곳이 '작은 묶음'을 다룬 10:50."""
    for o in OUTLETS:
        article(conn, story(conn, f"단신 {o}"), o, NOW - 2400)
    issue = story(conn, "이슈")
    for i, o in enumerate(OUTLETS[:4]):
        article(conn, issue, o, NOW - 1500 + i * 120, title=f"이슈 기사 {i}")
    small = story(conn, "작은 묶음")
    for o in OUTLETS[4:6]:
        article(conn, small, o, NOW - 1000)
    return issue, small


def test_overview_board_and_summary(conn):
    with conn:
        issue, small = busy_hour(conn)
        for i in range(10):
            fetch(conn, f"f{i}", NOW - 60)
    data = dashboard.overview(conn, NOW, TrendParams(), hours=3)
    json.dumps(data)  # 그대로 JSON으로 보낼 수 있어야 한다

    rows = data["board"]["rows"]
    assert [r["story_id"] for r in rows] == [issue, small]  # 한 곳만 다룬 단신은 순위표에 없다
    assert rows[0]["is_issue"] and not rows[1]["is_issue"]
    assert rows[0]["outlet_names"] == OUTLETS[:4]
    assert data["board"]["issue_min"] == 3
    m = data["summary"]
    assert (m["issues"], m["top_issue"], m["top_issue_id"], m["active_outlets"]) == (1, "이슈", issue, 10)
    assert m["new_articles_1h"] == 16
    assert m["lag_p50_s"] == 120
    assert (m["feeds_ok"], m["feeds_enabled"], m["collecting"]) == (10, 10, True)
    assert data["since"] == NOW - 3 * 3600


def test_categories_board_and_history(conn):
    with conn:
        issue, small = busy_hour(conn)
        # 이슈 묶음: 사회 2곳, 경제 1곳, 분류 없음 1곳 → 묶음은 사회. 경제 기사는 기사 자기 분류로 센다
        for i, sec in enumerate(["사회 일반", "national", "economy", None]):
            conn.execute("UPDATE articles SET section = ? WHERE title = ?", (sec, f"이슈 기사 {i}"))
        conn.execute("UPDATE articles SET section = 'SPORTS' WHERE story_id = (SELECT id FROM stories WHERE title = ?)",
                     (f"단신 {OUTLETS[9]}",))
        article(conn, story(conn, "사진"), OUTLETS[6], NOW - 900, title="[포토] 사진", section="스포츠")  # 세지 않는다
        for t in (NOW - 1500, NOW - 600, NOW - 300):  # 6시간 범위는 10분 칸: 뒤의 둘은 한 칸
            snapshot(conn, t, issue, True)
    d = dashboard.overview(conn, NOW, TrendParams(), hours=6)
    rows = {r["story_id"]: r for r in d["board"]["rows"]}
    assert rows[issue]["category"] == "사회" and rows[small]["category"] is None
    assert [h[0] for h in rows[issue]["history"]] == [NOW - 1500, NOW - 300] and rows[small]["history"] == []
    cats = {r["category"]: r for r in d["categories"]["rows"]}
    assert list(cats)[-1] == "분류 없음" and next(iter(cats)) == "사회"  # 화제도 순, 분류 없음은 끝
    assert (cats["사회"]["stories"], cats["사회"]["issues"], cats["사회"]["articles_1h"]) == (1, 1, 3)
    assert cats["사회"]["heat_share"] > 0.5 and cats["사회"]["top"][0]["story_id"] == issue
    assert cats["경제"]["articles_1h"] == 1 and cats["경제"]["stories"] == 0
    assert cats["스포츠"]["articles_1h"] == 1
    assert cats["분류 없음"]["stories"] == 1 and cats["분류 없음"]["top"][0]["story_id"] == small
    assert d["categories"]["articles_1h"] == 16
    assert d["categories"]["classified_share_1h"] == pytest.approx(5 / 16)
    assert d["categories"]["own_section_share_1h"] == pytest.approx(4 / 16)  # 언론사가 직접 붙인 분류만
    assert sum(cats["사회"]["series"]) == cats["사회"]["articles"] == 3
    assert len(d["categories"]["buckets"]) == len(cats["사회"]["series"])
    flow = dashboard.story_flow(conn, issue, NOW)
    assert flow["category"] == "사회"
    assert {a["section"] for a in flow["articles"]} == {"사회 일반", "national", "economy", None}
    tl = {st["story_id"]: st for st in d["timeline"]["stories"]}
    assert tl[issue]["category"] == "사회"


def test_replay_uses_only_what_was_known(conn):
    with conn:
        issue, _ = busy_hour(conn)
        late = story(conn, "나중 묶음")
        for o in OUTLETS[:3]:
            article(conn, late, o, NOW + 600)
    earlier = dashboard.overview(conn, NOW, TrendParams())
    assert late not in [r["story_id"] for r in earlier["board"]["rows"]]
    assert dashboard.story_flow(conn, late, NOW) is None
    flow = dashboard.story_flow(conn, issue, NOW - 1300)  # 그때는 첫 기사만 알았다
    assert [a["outlet"] for a in flow["articles"]] == OUTLETS[:1]


def test_photo_title_is_replaced_for_display(conn):
    with conn:
        busy_hour(conn)
        s = story(conn, "[포토] 제작보고회 현장")
        article(conn, s, OUTLETS[0], NOW - 900, title="[포토] 제작보고회 현장")
        article(conn, s, OUTLETS[1], NOW - 800, title="새 드라마 제작보고회 열려")
        article(conn, s, OUTLETS[2], NOW - 700, title="제작보고회에서 밝힌 소감")
    board = dashboard.overview(conn, NOW, TrendParams())["board"]
    row = next(r for r in board["rows"] if r["story_id"] == s)
    assert row["title"] == "새 드라마 제작보고회 열려"
    assert dashboard.story_flow(conn, s, NOW)["title"] == "새 드라마 제작보고회 열려"
    # 일반 기사를 보기 전이면 원래 제목을 쓴다
    assert dashboard.display_titles(conn, [s], NOW - 850) == {s: "[포토] 제작보고회 현장"}


def test_story_flow_marks_uncounted_and_drops_unsafe_links(conn):
    with conn:
        s = story(conn, "묶음")
        article(conn, s, OUTLETS[0], NOW - 900, url="javascript:alert(1)")
        article(conn, s, OUTLETS[1], NOW - 800, title="[사진] 현장")
        article(conn, s, OUTLETS[2], NOW - 3000, seen=NOW - 700, backfill=1, flag="missing")
    flow = dashboard.story_flow(conn, s, NOW)
    by_outlet = {a["outlet"]: a for a in flow["articles"]}
    assert by_outlet[OUTLETS[0]]["url"] is None
    assert by_outlet[OUTLETS[1]]["photo"] and by_outlet[OUTLETS[1]]["url"].startswith("https://")
    assert not by_outlet[OUTLETS[2]]["datable"]
    assert flow["outlets"][0] == OUTLETS[0]  # 센 기사를 낸 언론사가 먼저


def label(conn, story_id, at, name, status="ok", model="claude-haiku-5-5"):
    conn.execute(
        """INSERT INTO story_labels (story_id, created_at, basis_at, model, status, input_hash, article_ids,
               titles_n, outlets_n, name, summary, angle, mixed)
           VALUES (?, ?, ?, ?, ?, 'h', '[]', 4, 4, ?, ?, '', 0)""",
        (story_id, at, at, model, status, *((name, f"{name} 요약.") if status == "ok" else (None, None))),
    )


def briefing(conn, at, story_ids, lines):
    conn.execute(
        """INSERT INTO briefings (created_at, basis_at, model, status, input_hash, story_ids, lines)
           VALUES (?, ?, 'claude-haiku-5-5', 'ok', 'h', ?, ?)""",
        (at, at, json.dumps(story_ids), json.dumps(lines, ensure_ascii=False)),
    )


def test_ai_fields_follow_the_clock(conn):
    with conn:
        issue, small = busy_hour(conn)
        assert dashboard.overview(conn, NOW, TrendParams())["ai"]["seen"] is False
        conn.execute("UPDATE feeds SET ai_allowed = 0 WHERE id = 'f9'")
        label(conn, issue, NOW - 900, "첫 이름")
        label(conn, issue, NOW - 300, "고친 이름")
        label(conn, issue, NOW - 200, "", status="error")  # 실패한 줄은 보이지 않는다
        briefing(conn, NOW - 600, [issue], ["첫 브리핑"])
    ai = json.loads(json.dumps(dashboard.overview(conn, NOW, TrendParams())["ai"]))
    assert ai["seen"] is True and ai["excluded_outlets"] == [OUTLETS[9]]
    assert list(ai["labels"]) == [str(issue)]
    assert ai["labels"][str(issue)]["name"] == "고친 이름"
    assert ai["labels"][str(issue)]["model_name"] == "Claude Haiku 5.5"
    assert ai["briefing"]["lines"] == ["첫 브리핑"] and ai["briefing"]["story_ids"] == [issue]
    # 지난 시각에는 그때 저장돼 있던 것만
    then = dashboard.overview(conn, NOW - 600, TrendParams())["ai"]
    assert then["labels"][issue]["name"] == "첫 이름"
    assert dashboard.overview(conn, NOW - 1000, TrendParams())["ai"]["seen"] is False
    assert dashboard.story_flow(conn, issue, NOW)["label"]["name"] == "고친 이름"
    assert dashboard.story_flow(conn, small, NOW)["label"] is None
    # 브리핑은 한 시간이 지나면 내린다
    assert dashboard.overview(conn, NOW - 600 + 3600, TrendParams())["ai"]["briefing"] is None


def test_feed_states(conn):
    with conn:
        fetch(conn, "f0", NOW - 60)                                   # 정상
        fetch(conn, "f1", NOW - 3000)
        for k in range(3):
            fetch(conn, "f1", NOW - 900 + k * 300, outcome="error", status=503, error="HTTP 503")
        fetch(conn, "f2", NOW - 600)
        fetch(conn, "f2", NOW - 120, outcome="error", status=None, error="timeout")
        fetch(conn, "f3", NOW - 1800)                                 # 30분째 소식 없음
        fetch(conn, "f4", NOW - 120, outcome="not_modified", status=304)
        fetch(conn, "f4", NOW - 60, outcome="unchanged")
    states = {f["id"]: f for f in dashboard.feed_status(conn, NOW)}
    assert states["f0"]["state"] == "ok"
    assert (states["f1"]["state"], states["f1"]["consecutive_failures"]) == ("critical", 3)
    assert states["f1"]["last_error"] == "HTTP 503"
    assert (states["f2"]["state"], states["f2"]["last_error"]) == ("warning", "timeout")
    assert states["f3"]["state"] == "stale"
    assert states["f4"]["state"] == "ok" and states["f4"]["quiet_share"] == 1.0
    assert states["f5"]["state"] == "none"
    assert states["off"]["state"] == "off"
    assert (states["off"]["note"], states["f0"]["note"]) == ("예비 피드", None)
    # 지난 시각으로 보면 그때까지의 기록만 본다: f1은 첫 실패 직후라 재시도 중이었다
    past = {f["id"]: f for f in dashboard.feed_status(conn, NOW - 850)}
    assert (past["f1"]["state"], past["f1"]["consecutive_failures"]) == ("warning", 1)


def test_issue_timeline_segments(conn):
    with conn:
        early = story(conn, "기록 전부터 이슈")
        mid = story(conn, "중간에 뜬 이슈")
        live = story(conn, "지금 이슈")
        article(conn, early, OUTLETS[0], T0 - 7200)
        article(conn, mid, OUTLETS[1], T0 + 100)
        article(conn, mid, OUTLETS[2], T0 + 400, title="[포토] 먼저 나온 사진")  # 첫 기사 시각에서 뺀다
        article(conn, live, OUTLETS[3], T0 + 1000)
        times = [T0 + k * 300 for k in range(9)]  # 10:00 ~ 10:40, 5분마다
        times += [T0 + 3600, T0 + 3900]           # 20분 끊겼다가 11:00, 11:05
        for t in times:
            snapshot(conn, t, early, is_issue=t <= T0 + 300)
            snapshot(conn, t, mid, is_issue=T0 + 600 <= t <= T0 + 1200, sources=5)
            snapshot(conn, t, live, is_issue=t >= T0 + 3600)
    tl = dashboard.issue_timeline(conn, T0 - 600, T0 + 4000)
    assert tl["recorded"] == [[T0, T0 + 2400], [T0 + 3600, T0 + 3900]]
    by_id = {s["story_id"]: s for s in tl["stories"]}
    assert by_id[early]["before_record"] and by_id[early]["lag_s"] is None
    assert by_id[early]["segments"] == [{"start": T0, "end": T0 + 600, "ongoing": False}]
    assert by_id[mid]["first_at"] == T0 + 100
    assert by_id[mid]["lag_s"] == 500
    assert by_id[mid]["segments"] == [{"start": T0 + 600, "end": T0 + 1500, "ongoing": False}]
    assert by_id[mid]["issue_s"] == 900 and by_id[mid]["peak_sources"] == 5
    assert by_id[live]["segments"] == [{"start": T0 + 3600, "end": T0 + 3900, "ongoing": True}]
    assert [s["story_id"] for s in tl["stories"]] == [early, mid, live]


def test_outlet_activity_counts_by_hour(conn):
    with conn:
        s = story(conn, "묶음")
        article(conn, s, OUTLETS[0], T0 - 1800)         # 09:30
        article(conn, s, OUTLETS[0], T0 + 60)           # 10:01
        article(conn, s, OUTLETS[0], T0 + 120, seen=T0 + 720)
        article(conn, s, "새언론", T0 + 300)             # 피드 목록에 없는 언론사도 뒤에 붙는다
    act = dashboard.outlet_activity(conn, T0 - 3600, T0 + 1800)
    assert act["buckets"] == [T0 - 3600, T0]
    row = act["rows"][0]
    assert (row["outlet"], row["counts"], row["total"]) == (OUTLETS[0], [1, 2], 3)
    assert (row["lag_p50_s"], row["lag_p90_s"]) == (120, 504)  # 120, 120, 600 사이 선형 보간
    assert act["rows"][-1]["outlet"] == "새언론"
    assert "꺼진일보" not in [r["outlet"] for r in act["rows"]]


# ---------- 웹 서버 ----------

@pytest.fixture
def server(conn, tmp_path):
    with conn:
        busy_hour(conn)
    srv = DashboardServer(("127.0.0.1", 0), tmp_path / "d.db", clock=lambda: NOW)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as res:
            return res.status, res.headers, res.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def test_server_serves_page_with_strict_headers(server):
    status, headers, body = get(server + "/")
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    assert "script-src 'self'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert b'src="app.js"' in body  # 상대 경로: 하위 경로에서도 열린다
    for path, ctype in (("/app.js", "text/javascript"), ("/style.css", "text/css")):
        status, headers, _ = get(server + path)
        assert status == 200 and headers["Content-Type"].startswith(ctype)


def test_server_serves_andi_files(server):
    # 앤디(3D 앵커 봇): three.js 묶음, 모델, 테마별 대체 그림, 저작자 표시
    for path, ctype in (("/andi/andi.js", "text/javascript"), ("/andi/andi.glb", "model/gltf-binary"),
                        ("/andi/andi-light.webp", "image/webp"), ("/andi/andi-dark.webp", "image/webp")):
        status, headers, body = get(server + path)
        assert status == 200 and headers["Content-Type"].startswith(ctype) and body
    status, _, body = get(server + "/andi/andi.glb")
    assert body[:4] == b"glTF"
    status, _, body = get(server + "/andi/CREDITS.txt")
    assert status == 200 and b"victory_mirosya" in body and b"CC-BY-4.0" in body
    assert get(server + "/andi/../web.py")[0] == 404  # 목록에 없는 파일은 내주지 않는다


def test_server_serves_pretendard(server):
    # 글꼴은 Pretendard(SIL OFL 1.1): CSS가 가리키는 조각 woff2를 모두 내주고, CSP가 우리 글꼴을 허용한다
    status, headers, body = get(server + "/fonts/pretendard/pretendard.css")
    assert status == 200 and headers["Content-Type"].startswith("text/css")
    parts = re.findall(r"url\(\./(woff2-dynamic-subset/[^)]+\.woff2)\)", body.decode())
    assert len(parts) > 50 and "font-family: 'Pretendard Variable'" in body.decode()
    for part in parts[:3] + parts[-3:]:
        status, headers, font = get(server + "/fonts/pretendard/" + part)
        assert status == 200 and headers["Content-Type"] == "font/woff2" and font[:4] == b"wOF2"
    status, _, body = get(server + "/fonts/pretendard/LICENSE.txt")
    assert status == 200 and b"SIL Open Font License" in body
    status, headers, page = get(server + "/")
    assert "font-src 'self'" in headers["Content-Security-Policy"] and b"fonts/pretendard/pretendard.css" in page


def test_server_api(server):
    status, headers, body = get(server + "/api/overview?hours=3")
    assert status == 200 and headers["Cache-Control"] == "no-store"
    data = json.loads(body)
    assert data["at"] == NOW and data["hours"] == 3
    assert data["summary"]["issues"] == 1

    # 앞으로의 시각은 지금으로 본다
    assert json.loads(get(server + f"/api/overview?at={NOW + 9999}")[2])["at"] == NOW
    sid = data["board"]["rows"][0]["story_id"]
    status, _, body = get(server + f"/api/story/{sid}?at={NOW}")
    assert status == 200 and json.loads(body)["story_id"] == sid


@pytest.mark.parametrize("path, code", [
    ("/api/overview?hours=5", 400),
    ("/api/overview?at=abc", 400),
    ("/api/overview?at=%C2%B2", 400),  # 유니코드 숫자
    ("/api/story/999999", 404),
    ("/api/story/abc", 404),
    ("/etc/passwd", 404),
    ("/static/../web.py", 404),
])
def test_server_rejects_bad_requests(server, path, code):
    status, headers, body = get(server + path)
    assert status == code
    assert headers["Content-Type"].startswith("application/json")
    assert "error" in json.loads(body)


def test_server_is_read_only(server, tmp_path):
    get(server + "/api/overview")
    c = connect(tmp_path / "d.db")
    try:
        assert c.execute("SELECT COUNT(*) FROM trend_snapshots").fetchone()[0] == 0  # 판정을 저장하지 않는다
    finally:
        c.close()
