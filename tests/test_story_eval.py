import csv
import sys
from pathlib import Path

from conftest import T0
from test_stories import EVENT_A, EVENT_B, FILLER, add

from newsradar.db import connect
from newsradar.stories import StoryParams, cluster_pending

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import story_eval  # noqa: E402


def make_db(path: Path) -> None:
    conn = connect(path)
    with conn:
        for feed_id, allowed in (("f", 1), ("y", 0)):
            conn.execute(
                """INSERT INTO feeds (id, outlet, url, category, enabled, ai_allowed, tz_policy)
                   VALUES (?, ?, 'https://x', '전체', 1, ?, 'trust')""",
                (feed_id, feed_id, allowed),
            )
        for i, t in enumerate(FILLER):
            add(conn, "배경일보", t, T0 - 3600 - i * 60)
        for i, (outlet, title) in enumerate(EVENT_A + EVENT_B):
            add(conn, outlet, title, T0 + i * 120)
        # AI 활용을 허락하지 않은 언론사의 기사
        conn.execute(
            """INSERT INTO articles (url_hash, url, outlet, first_feed_id, title, title_first, published_at,
                   time_flag, first_seen_at, last_seen_at) VALUES ('y1', 'https://y/1', '통신사', 'y', ?, ?, ?, 'ok', ?, ?)""",
            (EVENT_A[0][1] + " 종합", EVENT_A[0][1] + " 종합", T0 + 30, T0 + 90, T0 + 90),
        )
    cluster_pending(conn, T0 + 3600)
    conn.close()


def test_wilson_interval():
    assert story_eval.wilson(0, 0) == (0.0, 0.0)
    lo, hi = story_eval.wilson(5, 10)
    assert lo < 0.5 < hi
    assert story_eval.wilson(10, 10)[1] == 1.0


def test_export_score_replay(tmp_path):
    db, out = tmp_path / "e.db", tmp_path / "eval.csv"
    make_db(db)
    story_eval.export(db, out, n_joined=10, n_near=10, seed=1, exclude=None)
    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert rows and list(rows[0]) == story_eval.FIELDS
    assert {r["kind"] for r in rows} == {"joined"}  # 닮았지만 갈라진 쌍은 없다
    assert all("통신사" not in (r["outlet_a"], r["outlet_b"]) for r in rows)

    for r in rows:
        r["label"] = "2"
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=story_eval.FIELDS)
        w.writeheader()
        w.writerows(rows)
    assert "100%" in story_eval.score(out)

    strict = story_eval.replay(db, out, StoryParams(threshold=0.99))
    assert "같은 묶음에 든 라벨 쌍 0" in strict
    assert "재현율(같은 사건 쌍 중 같은 묶음) 0%" in strict

    # 이미 본 쌍은 다시 뽑지 않는다
    again = tmp_path / "again.csv"
    story_eval.export(db, again, n_joined=10, n_near=10, seed=1, exclude=out)
    assert list(csv.DictReader(again.open(encoding="utf-8"))) == []
