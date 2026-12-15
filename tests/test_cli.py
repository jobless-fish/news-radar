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
    ({"settings": {"ai_effort": "none"}}, "ai_effort"),
    ({"settings": {"ai_daily_limit": -1}}, "ai_daily_limit"),
    ({"settings": {"ai_interval_s": -60}}, "ai_interval_s"),
])
def test_config_errors(data, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(data)


def test_ai_every_overrides_config_interval():
    config = parse_config({"settings": {"ai_interval_s": 3600}, "feeds": []})
    assert cli._ai_params(config).interval_s == 3600
    assert cli._ai_params(config, every_min=15).interval_s == 900
    assert cli._ai_params(config, every_min=0).interval_s == 0
    args = cli.build_parser().parse_args(["run", "--once", "--ai", "--ai-every", "15"])
    assert args.ai_every == 15
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["run", "--ai-every", "-5"])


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


def test_summarize_replays_a_period(tmp_path, capsys, monkeypatch):
    """지난 구간을 따라가며 그 시각에 알던 제목으로 요약하고, 그 시각에 저장한 것으로 남긴다."""
    from test_summaries import BLOCKED, OUTLETS, FakeClient, article, feed, issue_story, labeler

    from newsradar.db import connect

    db = tmp_path / "s.db"
    conn = connect(db)
    with conn:
        for i, o in enumerate(OUTLETS):
            feed(conn, f"f{i}", o)
        feed(conn, "blocked", BLOCKED, ai_allowed=0)
        s = issue_story(conn)  # 10:25부터 기사
        article(conn, s, OUTLETS[4], conn.execute("SELECT MAX(first_seen_at) FROM articles").fetchone()[0] + 600,
                "늦게 본 제목")
    conn.close()
    client = FakeClient()
    monkeypatch.setattr(cli, "_make_labeler", lambda config, inline=False, every_min=None: labeler(client, regrow=1))
    config = tmp_path / "empty.toml"
    config.write_text("")
    args = ["--config", str(config), "--db", str(db), "summarize", "--from", "2026-12-15 10:30",
            "--to", "2026-12-15 10:50", "--step", "10"]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "10:30 AI 요약" in out and "10:30 AI 브리핑" in out
    conn = connect(db)
    rows = conn.execute("SELECT created_at, basis_at, titles_n FROM story_labels ORDER BY id").fetchall()
    conn.close()
    # 10:30에는 네 곳, 10:50에는 10:42에 처음 본 제목까지 (10:40에는 아직 몰랐다)
    assert [r["titles_n"] for r in rows] == [4, 5]
    assert all(r["created_at"] == r["basis_at"] for r in rows)
    assert main(args[:-2] + ["--step", "0"]) == 2
