import itertools

import pytest
from conftest import T0

from newsradar.db import connect
from newsradar.report import issues_report, trends_report
from newsradar.trends import IssueWatcher, TrendParams, compute_trends, issue_threshold, save_snapshot

OUTLETS = [f"언론{i:02d}" for i in range(13)]
_ids = itertools.count(1)

# T0(10:00 KST)는 정각이다. 동시 공개로 잘못 잡히지 않게 기본 시각을 정각에서 비켜 둔다
NOW = T0 + 50 * 60


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "t.db")
    yield c
    c.close()


def story(conn, title="묶음"):
    return conn.execute(
        """INSERT INTO stories (title, first_at, last_at, article_count, outlet_count, updated_at)
           VALUES (?, 0, 0, 0, 0, 0)""",
        (title,),
    ).lastrowid


def article(conn, story_id, outlet, at, seen=None, backfill=0, flag="ok", title="t"):
    n = next(_ids)
    seen = at + 120 if seen is None else seen
    conn.execute(
        """INSERT INTO articles (url_hash, url, outlet, first_feed_id, title, title_first, published_at, time_flag,
               backfill, first_seen_at, last_seen_at, story_id) VALUES (?, ?, ?, 'f', ?, ?, ?, ?, ?, ?, ?, ?)""",
        (f"h{n}", f"https://x/{n}", outlet, title, title, at, flag, backfill, seen, seen, story_id),
    )


def background(conn, outlets, at):
    """언론사마다 관련 없는 기사 하나씩: 최근 1시간에 활동한 언론사 수를 맞춘다."""
    for o in outlets:
        article(conn, story(conn, f"단신 {o}"), o, at)


def by_title(board, title):
    return next(t for t in board.trends if t.title == title)


def test_threshold_follows_active_outlets():
    p = TrendParams()
    assert issue_threshold(13, p) == 4
    assert issue_threshold(10, p) == 3
    assert issue_threshold(4, p) == 3  # 밤에도 최소 3곳


@pytest.mark.parametrize("active, expected", [(10, True), (13, False)])
def test_issue_needs_share_of_active_outlets(conn, active, expected):
    with conn:
        background(conn, OUTLETS[:active], NOW - 1800)
        s = story(conn, "이슈")
        for i, o in enumerate(OUTLETS[:3]):
            article(conn, s, o, NOW - 900 + i * 60)
    board = compute_trends(conn, NOW)
    assert board.active_outlets == active
    assert by_title(board, "이슈").is_issue is expected


def test_counts_outlets_not_articles(conn):
    with conn:
        background(conn, OUTLETS[:4], NOW - 1800)
        s = story(conn, "사진 연재")
        for i in range(6):
            article(conn, s, OUTLETS[0], NOW - 1500 + i * 60)
    t = by_title(compute_trends(conn, NOW), "사진 연재")
    assert (t.outlets, t.articles, t.is_issue) == (1, 6, False)
    assert t.heat <= 1


def test_recent_spread_ranks_above_fading(conn):
    with conn:
        background(conn, OUTLETS, NOW - 1800)
        fresh, fading = story(conn, "방금"), story(conn, "한참 전")
        for i, o in enumerate(OUTLETS[:4]):
            article(conn, fresh, o, NOW - 600 + i * 30)
            article(conn, fading, o, NOW - 3300 + i * 30)
    board = compute_trends(conn, NOW)
    titles = [t.title for t in board.trends]
    assert titles.index("방금") < titles.index("한참 전")
    assert by_title(board, "방금").heat > 2 * by_title(board, "한참 전").heat
    assert by_title(board, "한참 전").is_issue  # 1시간 창 안에는 아직 있다


def test_uses_only_known_and_datable_articles(conn):
    with conn:
        background(conn, OUTLETS[:4], NOW - 1800)
        s = story(conn, "이슈")
        article(conn, s, OUTLETS[0], NOW - 900)
        article(conn, s, OUTLETS[1], NOW - 800)
        article(conn, s, OUTLETS[2], NOW - 700, seen=NOW + 60)  # 아직 보지 못한 기사
        article(conn, s, OUTLETS[3], NOW - 600, seen=NOW - 600, backfill=1, flag="missing")  # 언제 기사인지 모름
        article(conn, s, OUTLETS[4], NOW - 10 * 3600, seen=NOW - 300)  # 밤에 쓴 기사가 늦게 나타남
    t = by_title(compute_trends(conn, NOW), "이슈")
    assert t.outlets == 2 and not t.is_issue


def test_new_outlets_are_first_time_in_story(conn):
    with conn:
        background(conn, OUTLETS[:4], NOW - 1800)
        s = story(conn, "이어지는 이슈")
        article(conn, s, OUTLETS[0], NOW - 3 * 3600)
        article(conn, s, OUTLETS[0], NOW - 600)  # 후속 기사
        article(conn, s, OUTLETS[1], NOW - 500)
    t = by_title(compute_trends(conn, NOW), "이어지는 이슈")
    assert (t.outlets, t.new_outlets) == (2, 1)


def test_simultaneous_release_counts_as_one_source(conn):
    release = T0 + 3600  # 11:00 KST
    with conn:
        background(conn, OUTLETS[:10], release - 600)
        s = story(conn, "보도자료")
        for i, o in enumerate(OUTLETS[:4]):
            article(conn, s, o, release + i * 40)  # 11:00:00 ~ 11:02:00
    t = by_title(compute_trends(conn, release + 600), "보도자료")
    assert (t.outlets, t.sources, t.simultaneous, t.is_issue) == (4, 1, 4, False)
    assert compute_trends(conn, release + 600, TrendParams(collapse_simultaneous=False)).trends[0].is_issue
    # 나중에 따로 받아 쓴 언론사는 그대로 센다
    with conn:
        for i, o in enumerate(OUTLETS[4:6]):
            article(conn, s, o, release + 1200 + i * 300)
    t = by_title(compute_trends(conn, release + 2400), "보도자료")
    assert (t.sources, t.is_issue) == (3, True)


def test_late_outlets_after_round_time_are_not_simultaneous(conn):
    """이미 퍼지던 이슈를 뒤늦게 다룬 언론사 둘이 정각 직후에 기사를 낸 경우."""
    with conn:
        background(conn, OUTLETS[:10], T0 - 600)
        s = story(conn, "퍼지는 이슈")
        article(conn, s, OUTLETS[0], T0 - 1774)  # 09:30:26
        article(conn, s, OUTLETS[1], T0 + 28)    # 10:00:28
        article(conn, s, OUTLETS[2], T0 + 100)
    t = by_title(compute_trends(conn, T0 + 600), "퍼지는 이슈")
    assert (t.simultaneous, t.sources, t.is_issue) == (0, 3, True)


def test_photo_only_outlets_do_not_count(conn):
    with conn:
        background(conn, OUTLETS[:10], NOW - 1800)
        s = story(conn, "제작보고회")
        article(conn, s, OUTLETS[0], NOW - 900, title="'고딩형사' 윤경호 \"고등학생 연기 당혹\"")
        article(conn, s, OUTLETS[1], NOW - 840, title="[인터뷰] 김혜윤 \"호흡 신나\"")
        for i in range(5):  # 사진 기자 두 곳이 사진만 여러 장
            article(conn, s, OUTLETS[2], NOW - 800 + i * 30, title=f"[포토] 김혜윤 '고딩형사' {i}")
            article(conn, s, OUTLETS[3], NOW - 790 + i * 30, title=f"[사진]윤경호 '노안 고딩' {i}")
        only = story(conn, "포토콜")
        for o in OUTLETS[4:8]:
            article(conn, only, o, NOW - 600, title="[포토] 레드카펫")
    board = compute_trends(conn, NOW)
    t = by_title(board, "제작보고회")
    assert (t.outlets, t.sources, t.photo_only, t.articles, t.is_issue) == (2, 2, 2, 2, False)
    assert "포토콜" not in [x.title for x in board.trends]  # 사진만 있는 묶음은 후보가 아니다
    assert "사진만 2곳" in trends_report(board)
    t = by_title(compute_trends(conn, NOW, TrendParams(count_photos=True)), "제작보고회")
    assert (t.outlets, t.photo_only, t.is_issue) == (4, 0, True)


def test_snapshot_reports_and_merge_remap(conn):
    with conn:
        background(conn, OUTLETS[:10], NOW - 1800)
        s = story(conn, "이슈")
        for i, o in enumerate(OUTLETS[:3]):
            article(conn, s, o, NOW - 900 + i * 60)
    board = compute_trends(conn, NOW)
    assert save_snapshot(conn, board, top=1) == 1
    rows = conn.execute("SELECT story_id, is_issue, sources, issue_min FROM trend_snapshots").fetchall()
    assert [tuple(r) for r in rows] == [(s, 1, 3, 3)]
    out = trends_report(board)
    assert "★" in out and "이슈 기준 3곳" in out
    assert "이슈" in issues_report(conn, NOW + 60)
    assert "기록된 이슈가 없습니다" in issues_report(conn, NOW + 30 * 3600, hours=1)


def test_watcher_reports_each_issue_once(conn):
    with conn:
        background(conn, OUTLETS[:10], NOW - 1800)
        old = story(conn, "이미 이슈")
        for i, o in enumerate(OUTLETS[:3]):
            article(conn, old, o, NOW - 900 + i * 60)
    watcher = IssueWatcher()
    board, new = watcher.check(conn, NOW, save=True)
    assert [t.title for t in board.issues] == ["이미 이슈"] and new == []  # 재시작 직후에는 알리지 않는다
    with conn:
        fresh = story(conn, "새 이슈")
        for i, o in enumerate(OUTLETS[3:6]):
            article(conn, fresh, o, NOW + i * 60)
        conn.execute("UPDATE stories SET first_at = ? WHERE id = ?", (NOW, fresh))
    _, new = watcher.check(conn, NOW + 300)
    assert [t.title for t in new] == ["새 이슈"]
    assert watcher.check(conn, NOW + 360)[1] == []
    # 새 이슈가 생긴 판정은 save가 아니어도 남는다
    assert [r[0] for r in conn.execute("SELECT DISTINCT at FROM trend_snapshots ORDER BY at")] == [NOW, NOW + 300]
    lines = issues_report(conn, NOW + 400).splitlines()
    assert "기록 전" in next(x for x in lines if "이미 이슈" in x)  # 기록을 시작할 때 이미 이슈였다
    assert "5분" in next(x for x in lines if "새 이슈" in x)
