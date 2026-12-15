import sqlite3
import sys
from pathlib import Path

from conftest import T0
from test_stories import EVENT_A, FILLER, add

from newsradar.db import connect
from newsradar.stories import StoryParams
from newsradar.trends import TrendParams

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import trend_backtest  # noqa: E402

FIRST_FETCH = T0 + 60
# 정각(10:00)에서 비켜 두어 동시 공개로 잡히지 않게 한다
EVENT_AT = [T0 + 600, T0 + 1020, T0 + 1440]


def make_db(path: Path) -> None:
    conn = connect(path)
    with conn:
        conn.execute(
            """INSERT INTO feeds (id, outlet, url, category, enabled, ai_allowed, tz_policy)
               VALUES ('f', 'f', 'https://x', '전체', 1, 1, 'trust')"""
        )
        for i, t in enumerate(FILLER):
            add(conn, "배경일보", t, T0 - 7200 - i * 60, seen=FIRST_FETCH)
        for (outlet, title), at in zip(EVENT_A, EVENT_AT):
            add(conn, outlet, title, at)
    conn.close()


def test_replay_flags_issue_only_once_enough_outlets_were_seen(tmp_path):
    src = tmp_path / "src.db"
    make_db(src)
    before = src.read_bytes()

    detected, conn, first_fetch, _ = trend_backtest.replay(src, 60, StoryParams(), TrendParams())

    assert first_fetch == FIRST_FETCH
    assert len(detected) == 1
    d = next(iter(detected.values()))
    # 세 번째 언론사 기사를 처음 본 시각(기사 시각 + 1분)에 판정한다. 그 전에는 결과를 미리 알 수 없다
    assert d.flagged_at == EVENT_AT[2] + 60
    assert d.crossed_at == EVENT_AT[2]  # 기사 시각으로는 세 번째 언론사가 기사를 낸 때 기준을 넘었다
    assert d.sources_at_flag == 3
    assert d.outlets_at_flag == tuple(o for o, _ in EVENT_A)
    assert src.read_bytes() == before  # 원본 DB는 읽기만 한다

    text = trend_backtest.summarize(detected, conn, first_fetch, 60)
    assert "이슈 1개 (수집 전 시작 0개)" in text
    assert "첫 기사→판정 중앙값 15분" in text
    assert "첫 기사를 처음 본 뒤→판정 중앙값 14분" in text
    assert "15분 = 14+1" in text
    assert "퍼뜨리는 시간) 중앙값 14분" in text and "수집 주기) 중앙값 1분" in text


def test_issue_that_started_before_collection_is_counted_apart(tmp_path):
    src = tmp_path / "src.db"
    make_db(src)
    with sqlite3.connect(src) as c:
        # 첫 기사가 첫 수집보다 앞선다
        c.execute("UPDATE articles SET published_at = ? WHERE published_at = ?", (T0 - 300, EVENT_AT[0]))

    detected, conn, first_fetch, _ = trend_backtest.replay(src, 60, StoryParams(), TrendParams())

    text = trend_backtest.summarize(detected, conn, first_fetch, 60)
    assert "수집 전 시작" in text
    assert "이슈 1개 (수집 전 시작 1개)" in text
    assert "중앙값" not in text


def test_main_prints_parameters(tmp_path, capsys):
    src = tmp_path / "src.db"
    make_db(src)
    trend_backtest.main([str(src), "--share", "0.4", "--no-collapse", "--count-photos"])
    out = capsys.readouterr().out
    assert "share=0.4" in out and "collapse_simultaneous=False" in out and "count_photos=True" in out
    assert "이슈 1개" in out
