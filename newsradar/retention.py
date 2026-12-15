"""보존 정책: 지난 날짜를 일별 집계로 남긴 뒤 오래된 원본 행을 지운다.

- 집계는 '끝난 날'(KST 오늘 이전)만, 날짜당 한 번만 한다. 지우는 도중에 다시
  계산해서 숫자가 줄어드는 일을 막기 위해서다.
- 삭제 기준선은 KST 자정에 맞춘다. 그래서 하루가 반쯤 지워진 채 남지 않고,
  지워지는 날짜는 항상 이미 집계된 날짜다.
"""

from __future__ import annotations

import sqlite3
import statistics
from dataclasses import dataclass

from .config import Settings
from .stories import refresh_after_prune
from .timeparse import TRUSTED_TIME_FLAGS, kst_day_index, kst_day_label, kst_day_start

_TRUSTED_SQL = ",".join(f"'{f}'" for f in TRUSTED_TIME_FLAGS)


@dataclass(frozen=True)
class PruneResult:
    rolled_days: list[str]
    articles_deleted: int
    logs_deleted: int
    article_cutoff: int
    dry_run: bool


def _pending_days(conn: sqlite3.Connection, today: int) -> list[int]:
    today_start = kst_day_start(today)
    rows = conn.execute(
        """SELECT DISTINCT (first_seen_at + 32400) / 86400 AS d FROM articles WHERE first_seen_at < ?
           UNION
           SELECT DISTINCT (fetched_at + 32400) / 86400 FROM fetch_log WHERE fetched_at < ?""",
        (today_start, today_start),
    ).fetchall()
    done = {r["day"] for r in conn.execute("SELECT day FROM rollup_days")}
    return sorted(r["d"] for r in rows if kst_day_label(r["d"]) not in done)


def _rollup_day(conn: sqlite3.Connection, day: int, now: int) -> None:
    start, end = kst_day_start(day), kst_day_start(day + 1)
    label = kst_day_label(day)
    stats: dict[str, dict] = {}

    def row_for(feed_id: str) -> dict:
        return stats.setdefault(feed_id, {"articles": 0, "time_missing": 0, "time_fixed": 0, "time_future": 0,
                                          "retitled": 0, "fetches": 0, "errors": 0, "gaps": 0, "lags": []})

    for r in conn.execute(
        """SELECT first_feed_id AS feed_id, COUNT(*) AS n,
                  SUM(time_flag IN ('missing', 'unparsed')) AS missing,
                  SUM(time_flag = 'tz_fixed') AS fixed,
                  SUM(time_flag = 'future') AS future,
                  SUM(title_changes > 0) AS retitled
           FROM articles WHERE first_seen_at >= ? AND first_seen_at < ? GROUP BY first_feed_id""",
        (start, end),
    ):
        row = row_for(r["feed_id"])
        row.update(articles=r["n"], time_missing=r["missing"], time_fixed=r["fixed"],
                   time_future=r["future"], retitled=r["retitled"])
    for r in conn.execute(
        f"""SELECT first_feed_id AS feed_id, first_seen_at - published_at AS lag FROM articles
            WHERE first_seen_at >= ? AND first_seen_at < ? AND backfill = 0
              AND time_flag IN ({_TRUSTED_SQL})""",
        (start, end),
    ):
        row_for(r["feed_id"])["lags"].append(max(0, r["lag"]))
    for r in conn.execute(
        """SELECT feed_id, COUNT(*) AS n, SUM(outcome = 'error') AS errors, SUM(gap_suspected) AS gaps
           FROM fetch_log WHERE fetched_at >= ? AND fetched_at < ? GROUP BY feed_id""",
        (start, end),
    ):
        row_for(r["feed_id"]).update(fetches=r["n"], errors=r["errors"], gaps=r["gaps"])

    outlets = {r["id"]: r["outlet"] for r in conn.execute("SELECT id, outlet FROM feeds")}
    for feed_id, row in stats.items():
        lags = row.pop("lags")
        conn.execute(
            """INSERT OR REPLACE INTO daily_feed_stats (day, feed_id, outlet, articles, time_missing, time_fixed,
                   time_future, retitled, fetches, errors, gaps, lag_p50_s)
               VALUES (:day, :feed_id, :outlet, :articles, :time_missing, :time_fixed, :time_future,
                   :retitled, :fetches, :errors, :gaps, :lag)""",
            {"day": label, "feed_id": feed_id, "outlet": outlets.get(feed_id, feed_id),
             "lag": int(statistics.median(lags)) if lags else None, **row},
        )
    conn.execute("INSERT INTO rollup_days (day, rolled_at) VALUES (?, ?)", (label, now))


def rollup_closed_days(conn: sqlite3.Connection, now: int) -> list[str]:
    """끝난 날 중 아직 집계하지 않은 날을 집계한다. 호출하는 쪽이 트랜잭션을 연다."""
    days = _pending_days(conn, kst_day_index(now))
    for day in days:
        _rollup_day(conn, day, now)
    return [kst_day_label(d) for d in days]


def prune(conn: sqlite3.Connection, settings: Settings, now: int, *, dry_run: bool = False) -> PruneResult:
    today_start = kst_day_start(kst_day_index(now))
    article_cutoff = today_start - settings.retain_days * 86400
    log_cutoff = today_start - settings.log_retain_days * 86400
    if dry_run:
        days = [kst_day_label(d) for d in _pending_days(conn, kst_day_index(now))]
        n_articles = conn.execute("SELECT COUNT(*) FROM articles WHERE first_seen_at < ?", (article_cutoff,)).fetchone()[0]
        n_logs = conn.execute("SELECT COUNT(*) FROM fetch_log WHERE fetched_at < ?", (log_cutoff,)).fetchone()[0]
        return PruneResult(days, n_articles, n_logs, article_cutoff, dry_run=True)
    with conn:
        days = rollup_closed_days(conn, now)
        n_articles = conn.execute("DELETE FROM articles WHERE first_seen_at < ?", (article_cutoff,)).rowcount
        n_logs = conn.execute("DELETE FROM fetch_log WHERE fetched_at < ?", (log_cutoff,)).rowcount
        conn.execute("DELETE FROM trend_snapshots WHERE at < ?", (article_cutoff,))
        conn.execute("DELETE FROM story_labels WHERE created_at < ?", (article_cutoff,))
        conn.execute("DELETE FROM briefings WHERE created_at < ?", (article_cutoff,))
        if n_articles:
            refresh_after_prune(conn)
    return PruneResult(days, n_articles, n_logs, article_cutoff, dry_run=False)
