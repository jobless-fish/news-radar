import sqlite3

import pytest
from conftest import T0

from newsradar.db import SCHEMA, connect
from newsradar.report import stories_report, story_detail
from newsradar.retention import prune
from newsradar.config import Settings
from newsradar.stories import StoryParams, cluster_pending, rebuild

# IDF가 의미 있게 나오도록 서로 관련 없는 배경 기사를 깔아 둔다 (모두 지어낸 제목)
FILLER = [
    "동해안 해수욕장 개장 앞두고 안전요원 배치", "프로야구 개막전 매진 행렬 이어져",
    "겨울철 독감 환자 3주 연속 증가", "수도권 아파트 전세가 소폭 하락",
    "국립박물관 특별전 관람객 10만 명 돌파", "남부지방 내일 오후부터 비 소식",
    "청년 창업 지원금 신청 이달 말 마감", "고속도로 휴게소 전기차 충전기 확대",
    "초등학교 늘봄학교 참여율 상승", "농산물 가격 안정 대책 발표",
    "지하철 9호선 출근길 혼잡 완화 대책", "온라인 쇼핑 거래액 역대 최대",
    "제주 감귤 수확 체험 관광객 몰려", "소상공인 전기요금 지원 확대",
    "국가대표 축구팀 평가전 명단 발표", "미세먼지 저감 위해 노후 경유차 단속",
]
EVENT_A = [
    ("가나일보", "[속보] 가나시장 후보에 다라마 확정…경선 승리"),
    ("다라신문", "다라마, 가나시 시장 후보 공천 확정"),
    ("바사뉴스", "가나시 시장 후보 다라마 확정…\"시민 뜻 받들 것\""),
]
EVENT_B = [
    ("가나일보", "바사전자, 2조원 투자 반도체 신공장 착공"),
    ("바사뉴스", "바사전자 반도체 신공장 착공…2조 투자"),
]


def add(conn, outlet, title, at, seen=None):
    seen = at + 60 if seen is None else seen
    cur = conn.execute(
        """INSERT INTO articles (url_hash, url, outlet, first_feed_id, title, title_first, published_at,
               time_flag, first_seen_at, last_seen_at) VALUES (?, ?, ?, 'f', ?, ?, ?, 'ok', ?, ?)""",
        (f"h{title}{at}", f"https://x/{title}{at}", outlet, title, title, at, seen, seen),
    )
    return cur.lastrowid


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "s.db")
    with c:
        for i, t in enumerate(FILLER):
            add(c, "배경일보", t, T0 - 3600 - i * 60)
    yield c
    c.close()


def story_of(conn, title):
    return conn.execute("SELECT story_id FROM articles WHERE title = ?", (title,)).fetchone()[0]


def test_same_event_from_different_outlets_is_one_story(conn):
    with conn:
        for i, (outlet, title) in enumerate(EVENT_A + EVENT_B):
            add(conn, outlet, title, T0 + i * 120)
    result = cluster_pending(conn, T0 + 3600)
    a = {story_of(conn, t) for _, t in EVENT_A}
    b = {story_of(conn, t) for _, t in EVENT_B}
    assert len(a) == 1 and len(b) == 1 and a != b
    fillers = {story_of(conn, t) for t in FILLER}
    assert len(fillers) == len(FILLER)  # 관련 없는 기사끼리는 묶지 않는다
    assert result.assigned == len(FILLER) + 5 and result.joined == 3
    story = conn.execute("SELECT * FROM stories WHERE id = ?", (a.pop(),)).fetchone()
    assert (story["article_count"], story["outlet_count"]) == (3, 3)
    assert story["first_at"] == T0 and story["last_at"] == T0 + 240


def test_incremental_join_keeps_story_id(conn):
    with conn:
        add(conn, *EVENT_A[0], T0)
    cluster_pending(conn, T0 + 60)
    sid = story_of(conn, EVENT_A[0][1])
    with conn:
        add(conn, *EVENT_A[1], T0 + 600)
    result = cluster_pending(conn, T0 + 700)
    assert (result.assigned, result.joined, result.new_stories) == (1, 1, 0)
    assert story_of(conn, EVENT_A[1][1]) == sid
    assert cluster_pending(conn, T0 + 800).assigned == 0  # 이미 배정한 기사는 다시 보지 않는다


def test_window_closes_old_stories(conn):
    with conn:
        add(conn, *EVENT_A[0], T0)
        add(conn, *EVENT_A[1], T0 + 25 * 3600)  # 하루 넘게 지난 같은 주제 기사
    cluster_pending(conn, T0 + 26 * 3600, StoryParams(window_s=24 * 3600))
    assert story_of(conn, EVENT_A[0][1]) != story_of(conn, EVENT_A[1][1])


def test_short_titles_stay_alone(conn):
    with conn:
        add(conn, "가나일보", "[포토] 첫눈", T0)
        add(conn, "다라신문", "첫눈", T0 + 60)
    cluster_pending(conn, T0 + 120)
    assert story_of(conn, "[포토] 첫눈") != story_of(conn, "첫눈")


def test_rebuild_with_stricter_threshold(conn):
    with conn:
        for i, (outlet, title) in enumerate(EVENT_A):
            add(conn, outlet, title, T0 + i * 60)
    cluster_pending(conn, T0 + 600)
    assert len({story_of(conn, t) for _, t in EVENT_A}) == 1
    with conn:
        conn.execute(
            """INSERT INTO trend_snapshots VALUES (?, ?, 1, 3.0, 3, 3, 3, 3, 1, 3, 3)""",
            (T0 + 300, story_of(conn, EVENT_A[0][1])),
        )
    result = rebuild(conn, T0 + 600, StoryParams(threshold=0.99))
    assert result.joined == 0
    assert len({story_of(conn, t) for _, t in EVENT_A}) == 3
    assert conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0] == len(FILLER) + 3
    # 묶음 번호가 다시 매겨지므로 옛 번호로 남긴 판정 기록은 지운다
    assert conn.execute("SELECT COUNT(*) FROM trend_snapshots").fetchone()[0] == 0


def test_prune_removes_empty_stories_and_recounts(conn):
    day = 86400
    with conn:
        old = add(conn, *EVENT_A[0], T0, seen=T0)
        add(conn, *EVENT_A[1], T0 + 600, seen=T0 + 8 * day)  # 같은 묶음, 늦게 수집됨
    cluster_pending(conn, T0 + 8 * day)
    sid = story_of(conn, EVENT_A[0][1])
    assert story_of(conn, EVENT_A[1][1]) == sid
    prune(conn, Settings(retain_days=7), T0 + 9 * day)
    assert conn.execute("SELECT COUNT(*) FROM articles WHERE id = ?", (old,)).fetchone()[0] == 0
    story = conn.execute("SELECT * FROM stories WHERE id = ?", (sid,)).fetchone()
    assert (story["article_count"], story["outlet_count"], story["first_at"]) == (1, 1, T0 + 600)
    # 배경 기사(모두 오래됨)의 묶음은 기사와 함께 사라진다
    assert conn.execute("SELECT COUNT(*) FROM stories").fetchone()[0] == 1


def test_reports(conn):
    with conn:
        for i, (outlet, title) in enumerate(EVENT_A):
            add(conn, outlet, title, T0 + i * 60)
    cluster_pending(conn, T0 + 600)
    out = stories_report(conn, T0 + 600, hours=6)
    assert "가나" in out and "다라신문" in out and "배경일보" not in out
    sid = story_of(conn, EVENT_A[0][1])
    detail = story_detail(conn, sid)
    assert "언론사 3곳" in detail and "시작" in detail
    assert "없습니다" in story_detail(conn, 99999)


def test_migrates_v1_database(tmp_path):
    path = tmp_path / "v1.db"
    raw = sqlite3.connect(path)
    raw.executescript(SCHEMA.replace("    excluded      INTEGER,\n", ""))  # 0.1.0 초기 스키마
    raw.execute("PRAGMA user_version = 1")
    raw.execute(
        """INSERT INTO articles (url_hash, url, outlet, first_feed_id, title, title_first, published_at,
               time_flag, first_seen_at, last_seen_at) VALUES ('h', 'https://x/1', 'o', 'f', '제목', '제목', 1, 'ok', 1, 1)"""
    )
    raw.commit()
    raw.close()
    conn = connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
    assert conn.execute("SELECT COUNT(*) FROM trend_snapshots").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM story_labels").fetchone()[0] == 0
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(articles)")}
    assert {"story_id", "story_sim", "section"} <= cols
    assert "excluded" in {r["name"] for r in conn.execute("PRAGMA table_info(fetch_log)")}
    assert "note" in {r["name"] for r in conn.execute("PRAGMA table_info(feeds)")}
    assert conn.execute("SELECT title FROM articles").fetchone()[0] == "제목"
    conn.close()
    connect(path).close()  # 두 번 열어도 문제없다


BRIDGE = [
    ("가나일보", "가나시 시장 후보에 다라마 확정"),
    ("다라신문", "다라마 후보 경선 승리 소감…시민 뜻 받들 것"),
    ("바사뉴스", "가나시 시장 후보 다라마 경선 승리 소감 밝혀"),  # 앞의 두 기사를 이어 주는 기사
]


@pytest.mark.parametrize("merge", [False, True])
def test_bridge_article_merges_fragments(conn, merge):
    params = StoryParams(merge=merge)
    with conn:
        add(conn, *BRIDGE[0], T0)
        add(conn, *BRIDGE[1], T0 + 60)
    cluster_pending(conn, T0 + 120, params)
    first, second = story_of(conn, BRIDGE[0][1]), story_of(conn, BRIDGE[1][1])
    assert first != second  # 처음 두 기사만으로는 기준값에 못 미친다
    snap = """INSERT INTO trend_snapshots (at, story_id, rank, heat, outlets, sources, new_outlets, articles,
                  is_issue, active_outlets, issue_min) VALUES (?, ?, ?, 1, 1, 1, 1, 1, 0, 13, 4)"""
    with conn:
        add(conn, *BRIDGE[2], T0 + 300)
        conn.execute(snap, (T0 + 150, first, 1))
        conn.execute(snap, (T0 + 150, second, 2))  # 같은 시각에 둘 다 기록이 있으면 남는 묶음 것을 둔다
        conn.execute(snap, (T0 + 200, second, 1))
    result = cluster_pending(conn, T0 + 400, params)
    ids = {story_of(conn, t) for _, t in BRIDGE}
    if not merge:
        assert result.merged == 0 and ids == {first, second}
        return
    assert result.merged == 1 and ids == {first}  # 먼저 생긴 묶음 번호가 남는다
    assert conn.execute("SELECT COUNT(*) FROM stories WHERE id = ?", (second,)).fetchone()[0] == 0
    story = conn.execute("SELECT * FROM stories WHERE id = ?", (first,)).fetchone()
    assert (story["article_count"], story["outlet_count"]) == (3, 3)
    # '시작' 기사는 하나만 남고, 합쳐진 쪽을 연 기사에는 합칠 때의 유사도가 적힌다
    sims = dict(conn.execute("SELECT title, story_sim FROM articles WHERE story_id = ?", (first,)).fetchall())
    assert sims[BRIDGE[0][1]] is None
    assert 0.35 <= sims[BRIDGE[1][1]] < 1
    assert story_detail(conn, first).count("시작") == 1
    snaps = conn.execute("SELECT at, story_id, rank FROM trend_snapshots ORDER BY at").fetchall()
    assert [tuple(r) for r in snaps] == [(T0 + 150, first, 1), (T0 + 200, first, 1)]


def test_merge_within_one_batch(conn):
    with conn:
        for i, (outlet, title) in enumerate(BRIDGE[:2] + BRIDGE[2:]):
            add(conn, outlet, title, T0 + i * 60)
    result = cluster_pending(conn, T0 + 600)
    assert len({story_of(conn, t) for _, t in BRIDGE}) == 1
    assert result.merged == 1
    assert result.new_stories == len(FILLER) + 1  # 합쳐져 사라진 새 묶음은 저장하지 않는다
