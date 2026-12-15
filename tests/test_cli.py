from pathlib import Path

from newsradar import cli
from newsradar.cli import main
from newsradar.config import ConfigError, load_config, parse_config

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_bundled_feeds_toml_is_valid():
    config = load_config(ROOT / "feeds.toml")
    enabled = [f for f in config.feeds if f.enabled]
    assert len(enabled) == 13
    assert {f.id for f in config.feeds if not f.ai_allowed} == {"yna", "hani"}
    assert config.feed("nocut").tz_policy == "utc_label_is_kst"
    assert config.feed("chosun").exclude_paths == ("/jp/",)


@pytest.mark.parametrize("data, message", [
    ({"feeds": [{"id": "A", "outlet": "x", "url": "https://x"}]}, "영문 소문자"),
    ({"feeds": [{"id": "a", "outlet": "x", "url": "https://x"}] * 2}, "중복"),
    ({"feeds": [{"id": "a", "outlet": "x", "url": "https://x", "tz_policy": "kst"}]}, "tz_policy"),
    ({"feeds": [{"id": "a", "outlet": "x", "url": "https://x", "typo": 1}]}, "알 수 없는 항목"),
    ({"settings": {"min_interval_s": 900, "max_interval_s": 600}}, "min_interval_s"),
    ({"feeds": [{"id": "a", "outlet": "x", "url": "https://x", "exclude_paths": ["jp"]}]}, "exclude_paths"),
    ({"settings": {"story_threshold": 0}}, "story_threshold"),
    ({"settings": {"issue_share": 1.5}}, "issue_share"),
    ({"settings": {"issue_min_outlets": 1}}, "issue_min_outlets"),
])
def test_config_errors(data, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(data)


def test_status_and_prune_on_empty_db(tmp_path, capsys):
    db = str(tmp_path / "n.db")
    config = str(ROOT / "feeds.toml")
    assert main(["--config", config, "--db", db, "status"]) == 0
    assert main(["--config", config, "--db", db, "prune", "--dry-run"]) == 0
    assert main(["--config", config, "--db", db, "recent"]) == 0
    out = capsys.readouterr().out
    assert "수집 상태" in out and "지울 예정" in out


def test_missing_config(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "nope.toml"), "status"]) == 2


def test_cluster_and_story_commands(tmp_path, capsys):
    import time

    from newsradar.db import connect

    db = str(tmp_path / "n.db")
    args = ["--config", str(ROOT / "feeds.toml"), "--db", db]
    assert main(args + ["stories"]) == 0
    assert "묶음이 없습니다" in capsys.readouterr().out
    now = int(time.time())
    conn = connect(db)
    titles = [("가나일보", "가나시 시장 후보에 다라마 확정…경선 승리"),
              ("다라신문", "다라마, 가나시 시장 후보 공천 확정"),
              ("바사뉴스", "동해안 해수욕장 개장 앞두고 안전요원 배치")]
    with conn:
        for i, (outlet, title) in enumerate(titles):
            conn.execute(
                """INSERT INTO articles (url_hash, url, outlet, first_feed_id, title, title_first, published_at,
                       time_flag, first_seen_at, last_seen_at) VALUES (?, ?, ?, 'f', ?, ?, ?, 'ok', ?, ?)""",
                (f"h{i}", f"https://x/{i}", outlet, title, title, now - 600 + i, now - 300, now - 300),
            )
    conn.close()
    assert main(args + ["cluster"]) == 0
    assert "기사 3건 배정: 기존 묶음에 1건" in capsys.readouterr().out
    assert main(args + ["stories", "--min-outlets", "2"]) == 0
    out = capsys.readouterr().out
    assert "가나일보" in out and "다라신문" in out and "해수욕장" not in out
    story_id = connect(db).execute("SELECT story_id FROM articles WHERE outlet = '가나일보'").fetchone()[0]
    assert main(args + ["story", str(story_id)]) == 0
    assert "언론사 2곳" in capsys.readouterr().out
    assert main(args + ["trends"]) == 0
    out = capsys.readouterr().out
    assert "지금 뜨는 묶음" in out and "가나일보" in out
    assert main(args + ["trends", "--at", "2026-12-15 10:00"]) == 0
    assert "두 곳 이상이 다룬 묶음이 없습니다" in capsys.readouterr().out
    assert main(args + ["issues"]) == 0
    assert "기록된 이슈가 없습니다" in capsys.readouterr().out
    assert main(args + ["cluster", "--rebuild", "--threshold", "0.99"]) == 0
    assert "기존 묶음에 0건" in capsys.readouterr().out


def test_new_issue_log_line():
    from newsradar.trends import Trend

    t = Trend(story_id=7, title="공시가격 발표", heat=2.1, outlets=4, sources=2, simultaneous=3, photo_only=0,
              new_outlets=4, articles=5, first_at=0, last_at=0,
              outlet_names=("뉴시스", "연합뉴스", "이데일리", "조선일보"), is_issue=True)
    assert cli._describe_issue(t) == ("새 이슈: [7] 공시가격 발표 (언론사 4곳, 동시 공개를 하나로 세면 2곳: "
                                      "뉴시스, 연합뉴스, 이데일리, 조선일보)")
    plain = cli._describe_issue(Trend(**{**t.__dict__, "sources": 4}))
    assert "동시 공개" not in plain and "(언론사 4곳: 뉴시스" in plain
