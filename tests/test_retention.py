from conftest import FEED_A, T0, items, rss

from newsradar.retention import prune

DAY = 86400


def fill_days(rig, days: int, per_day: int = 5):
    """T0(12-15 10:00 KST)부터 하루에 한 번씩 수집해 매일 새 기사 per_day건을 쌓는다."""
    for d in range(days):
        now = T0 + d * DAY
        rig.clock.t = now
        rig.server.set(FEED_A.url, rss(items(per_day, now - 60, offset=d * 100)))
        rig.collector.collect(force=True)


def test_rollup_then_prune(make_rig):
    rig = make_rig(retain_days=7, log_retain_days=30)
    fill_days(rig, 10)  # 12-15 ~ 12-24
    rig.clock.t = T0 + 10 * DAY  # 12-25 10:00 KST
    result = prune(rig.conn, rig.config.settings, rig.clock.t)

    assert result.rolled_days == [f"2026-12-{d}" for d in range(15, 25)]
    # 기준선: 12-25 00:00 KST에서 7일 전 = 12-18 00:00 KST. 12-15·16·17 수집분이 지워진다
    assert result.articles_deleted == 15 and result.logs_deleted == 0
    remaining = rig.rows("SELECT MIN(first_seen_at) AS t FROM articles")[0]["t"]
    assert remaining == T0 + 3 * DAY
    orphans = rig.rows("SELECT COUNT(*) FROM article_feeds WHERE article_id NOT IN (SELECT id FROM articles)")
    assert orphans[0][0] == 0

    stats = {r["day"]: r for r in rig.rows("SELECT * FROM daily_feed_stats")}
    assert stats["2026-12-15"]["articles"] == 5 and stats["2026-12-15"]["fetches"] == 1
    assert stats["2026-12-16"]["lag_p50_s"] == 180  # 기사 시각이 수집 1~5분 전 → 중앙값 3분
    assert stats["2026-12-15"]["lag_p50_s"] is None  # 첫날은 backfill이라 지연을 재지 않는다


def test_prune_is_idempotent_and_skips_today(make_rig):
    rig = make_rig(retain_days=7)
    fill_days(rig, 2)
    rig.clock.t = T0 + DAY + 3600  # 이튿날 같은 날 안
    first = prune(rig.conn, rig.config.settings, rig.clock.t)
    assert first.rolled_days == ["2026-12-15"]  # 오늘(12-16)은 아직 집계하지 않는다
    again = prune(rig.conn, rig.config.settings, rig.clock.t)
    assert again.rolled_days == [] and again.articles_deleted == 0
    assert rig.rows("SELECT COUNT(*) FROM daily_feed_stats")[0][0] == 1


def test_dry_run_changes_nothing(make_rig):
    rig = make_rig(retain_days=1)
    fill_days(rig, 4)
    before = rig.rows("SELECT COUNT(*) FROM articles")[0][0]
    result = prune(rig.conn, rig.config.settings, T0 + 4 * DAY, dry_run=True)
    assert result.dry_run and result.articles_deleted > 0 and result.rolled_days
    assert rig.rows("SELECT COUNT(*) FROM articles")[0][0] == before
    assert rig.rows("SELECT COUNT(*) FROM rollup_days")[0][0] == 0
