"""수집 한 바퀴: 할 차례인 피드를 받아 오고, 새 기사를 저장하고, 다음 주기를 정한다.

네트워크 요청만 스레드로 동시에 보내고, DB 쓰기는 메인 스레드 하나에서 한다.

변경 확인은 세 단계로 한다. 언론사마다 캐시 동작이 달라서다.
  1. 304 Not Modified          조건부 GET을 지키는 피드
  2. 본문 해시가 지난번과 같음   ETag가 같아도 200을 주는 피드
  3. 기사 URL 단위 중복 제거     매 요청 본문이 바뀌는 피드 (최종 방어선)
"""

from __future__ import annotations

import hashlib
import logging
import random
import sqlite3
import statistics
import time
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable

from . import schedule
from .config import Config, Feed
from .db import sync_feeds
from .fetcher import Fetcher, FetchResult
from .parser import FeedParseError, RawItem, parse_feed
from .sections import pick_section
from .timeparse import TRUSTED_TIME_FLAGS, resolve_published
from .urlnorm import clean_url, url_hash

log = logging.getLogger(__name__)

# 이 개수 이상인 피드에서 받은 기사가 전부 새것이면, 지난 수집과 이번 사이에 놓친 기사가 있을 수 있다
GAP_MIN_ITEMS = 10


@dataclass(frozen=True)
class FeedState:
    etag: str | None
    last_modified: str | None
    body_hash: str | None
    last_success_at: int | None
    rate_per_h: float | None
    last_item_count: int | None
    consecutive_failures: int


@dataclass(frozen=True)
class CollectResult:
    feed_id: str
    outcome: str  # new | no_new | not_modified | unchanged | error
    http_status: int | None
    next_due_at: int
    interval_s: int | None = None
    item_count: int = 0
    new_in_feed: int = 0
    new_articles: int = 0
    skipped_old: int = 0
    excluded: int = 0
    gap_suspected: bool = False
    lag_p50_s: int | None = None
    duration_ms: int = 0
    error: str | None = None


class Collector:
    def __init__(
        self,
        conn: sqlite3.Connection,
        config: Config,
        fetcher: Fetcher,
        *,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
    ):
        self.conn = conn
        self.settings = config.settings
        self.feeds: dict[str, Feed] = {f.id: f for f in config.feeds}
        self.fetcher = fetcher
        self.clock = clock
        self.rng = rng or random.Random()
        sync_feeds(conn, config.feeds)

    def _now(self) -> int:
        return int(self.clock())

    # ---- 일정 -------------------------------------------------------------

    def enabled_ids(self) -> list[str]:
        return [f.id for f in self.feeds.values() if f.enabled]

    def due_ids(self, now: int | None = None) -> list[str]:
        now = self._now() if now is None else now
        rows = self.conn.execute(
            "SELECT id FROM feeds WHERE enabled = 1 AND next_due_at <= ? ORDER BY next_due_at", (now,)
        ).fetchall()
        return [r["id"] for r in rows if r["id"] in self.feeds]

    def next_wakeup(self) -> int | None:
        row = self.conn.execute("SELECT MIN(next_due_at) AS t FROM feeds WHERE enabled = 1").fetchone()
        return row["t"]

    def _state(self, feed_id: str) -> FeedState:
        r = self.conn.execute("SELECT * FROM feeds WHERE id = ?", (feed_id,)).fetchone()
        return FeedState(
            etag=r["etag"],
            last_modified=r["last_modified"],
            body_hash=r["body_hash"],
            last_success_at=r["last_success_at"],
            rate_per_h=r["rate_per_h"],
            last_item_count=r["last_item_count"],
            consecutive_failures=r["consecutive_failures"],
        )

    # ---- 수집 -------------------------------------------------------------

    def collect(self, feed_ids: list[str] | None = None, *, force: bool = False) -> list[CollectResult]:
        """feed_ids가 없으면 차례가 된 피드만, force면 켜진 피드 전부를 받는다."""
        if feed_ids is None:
            feed_ids = self.enabled_ids() if force else self.due_ids()
        unknown = [fid for fid in feed_ids if fid not in self.feeds]
        if unknown:
            raise KeyError(f"설정에 없는 피드: {unknown}")
        if not feed_ids:
            return []
        states = {fid: self._state(fid) for fid in feed_ids}
        results: list[CollectResult] = []
        workers = max(1, min(self.settings.workers, len(feed_ids)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fetch") as pool:
            futures = {
                pool.submit(
                    self.fetcher.fetch,
                    self.feeds[fid].url,
                    etag=states[fid].etag,
                    last_modified=states[fid].last_modified,
                ): fid
                for fid in feed_ids
            }
            for fut in as_completed(futures):
                fid = futures[fut]
                try:
                    res = fut.result()
                except Exception as e:  # 예상 못 한 오류도 이 피드 하나의 실패로 기록한다
                    res = FetchResult(None, error=f"{type(e).__name__}: {e}"[:300])
                results.append(self._process(self.feeds[fid], states[fid], res, self._now()))
        return results

    def _process(self, feed: Feed, state: FeedState, res: FetchResult, now: int) -> CollectResult:
        if res.error is not None:
            return self._record_failure(feed, state, res, now, res.error)
        if res.status == 304:
            return self._record_quiet(feed, state, res, now, "not_modified", state.body_hash)
        body = res.body or b""
        body_hash = hashlib.sha256(body).hexdigest()
        if body_hash == state.body_hash:
            return self._record_quiet(feed, state, res, now, "unchanged", body_hash)
        try:
            items = parse_feed(body)
        except FeedParseError as e:
            return self._record_failure(feed, state, res, now, f"파싱 실패: {e}"[:300])
        return self._record_items(feed, state, res, now, items, body_hash)

    def _record_failure(self, feed: Feed, state: FeedState, res: FetchResult, now: int, error: str) -> CollectResult:
        s = self.settings
        failures = state.consecutive_failures + 1
        delay = res.retry_after_s or schedule.backoff(failures, s.max_interval_s, s.max_backoff_s)
        next_due = now + schedule.jitter(delay, s.jitter_frac, self.rng)
        with self.conn:
            self.conn.execute(
                """UPDATE feeds SET last_attempt_at = ?, consecutive_failures = ?, last_error = ?,
                   next_due_at = ? WHERE id = ?""",
                (now, failures, error, next_due, feed.id),
            )
            self._log(feed.id, now, res, "error", error=error, interval_s=delay)
        log.warning("%s 실패 %d회째: %s (다음 %ds 뒤)", feed.id, failures, error, delay)
        return CollectResult(feed.id, "error", res.status, next_due, interval_s=delay,
                             duration_ms=res.duration_ms, error=error)

    def _record_quiet(self, feed: Feed, state: FeedState, res: FetchResult, now: int,
                      outcome: str, body_hash: str | None) -> CollectResult:
        s = self.settings
        elapsed = now - state.last_success_at if state.last_success_at else 0
        rate = schedule.update_rate(state.rate_per_h, 0, elapsed)
        interval = schedule.next_interval(state.last_item_count, rate, s.min_interval_s, s.max_interval_s)
        next_due = now + schedule.jitter(interval, s.jitter_frac, self.rng)
        with self.conn:
            self._save_success(feed.id, now, res, body_hash, rate, state.last_item_count, interval, next_due)
            self._log(feed.id, now, res, outcome, item_count=state.last_item_count, interval_s=interval)
        return CollectResult(feed.id, outcome, res.status, next_due, interval_s=interval,
                             item_count=state.last_item_count or 0, duration_ms=res.duration_ms)

    def _record_items(self, feed: Feed, state: FeedState, res: FetchResult, now: int,
                      items: list[RawItem], body_hash: str) -> CollectResult:
        s = self.settings
        backfill = state.last_success_at is None
        oldest_kept = now - s.retain_days * 86400

        # 피드 안 중복을 먼저 걸러 낸다 (같은 기사가 두 번 실린 피드가 있다)
        unique: dict[str, tuple[str, str, int, str, str | None, str | None]] = {}
        all_keys: set[str] = set()
        skipped_old = 0
        excluded = 0
        trusted_times: list[int] = []
        for item in items:
            try:
                key = url_hash(item.link)
                url = clean_url(item.link)
            except ValueError:
                continue
            if key in all_keys:
                continue
            all_keys.add(key)
            if feed.exclude_paths and urlsplit(url).path.startswith(feed.exclude_paths):
                excluded += 1
                continue
            published, flag = resolve_published(
                item.published_raw, tz_policy=feed.tz_policy, fetched_at=now,
                future_tolerance_s=s.future_tolerance_s,
            )
            if flag in TRUSTED_TIME_FLAGS:
                trusted_times.append(published)
                if published < oldest_kept:
                    # 보존 기간보다 오래된 기사는 들이지 않는다 (지운 기사가 되살아나는 것을 막음)
                    skipped_old += 1
                    continue
            unique[key] = (url, item.title, published, flag, item.published_raw, pick_section(item.tags, url))

        new_in_feed = 0
        new_articles = 0
        lags: list[int] = []
        with self.conn:
            for key, (url, title, published, flag, raw, section) in unique.items():
                row = self.conn.execute(
                    """INSERT INTO articles (url_hash, url, outlet, first_feed_id, title, title_first,
                           published_at, published_raw, time_flag, backfill, first_seen_at, last_seen_at, section)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(url_hash) DO NOTHING
                       RETURNING id""",
                    (key, url, feed.outlet, feed.id, title, title, published, raw, flag,
                     int(backfill), now, now, section),
                ).fetchone()
                if row is not None:
                    article_id = row["id"]
                    new_articles += 1
                    if not backfill and flag in TRUSTED_TIME_FLAGS:
                        lags.append(max(0, now - published))
                else:
                    existing = self.conn.execute(
                        "SELECT id, title, section FROM articles WHERE url_hash = ?", (key,)
                    ).fetchone()
                    article_id = existing["id"]
                    if section and not existing["section"]:
                        # 분류 열이 생기기 전에 모은 기사, 또는 분류를 주는 다른 피드에서 다시 본 기사
                        self.conn.execute("UPDATE articles SET section = ? WHERE id = ?", (section, article_id))
                    if existing["title"] != title:
                        # [속보] 제목이 본 제목으로 바뀌는 경우 등
                        self.conn.execute(
                            """UPDATE articles SET title = ?, title_changes = title_changes + 1,
                                   last_seen_at = ? WHERE id = ?""",
                            (title, now, article_id),
                        )
                    else:
                        self.conn.execute("UPDATE articles SET last_seen_at = ? WHERE id = ?", (now, article_id))
                cur = self.conn.execute(
                    """INSERT INTO article_feeds (article_id, feed_id, first_seen_at) VALUES (?, ?, ?)
                       ON CONFLICT DO NOTHING""",
                    (article_id, feed.id, now),
                )
                new_in_feed += cur.rowcount

            item_count = len(all_keys)
            gap = (not backfill) and len(unique) >= GAP_MIN_ITEMS and new_in_feed == len(unique)
            if backfill:
                rate = schedule.bootstrap_rate(trusted_times, now)
            else:
                rate = schedule.update_rate(state.rate_per_h, new_in_feed, now - state.last_success_at)
            interval = schedule.next_interval(item_count, rate, s.min_interval_s, s.max_interval_s)
            if gap:
                interval = s.min_interval_s
            next_due = now + schedule.jitter(interval, s.jitter_frac, self.rng)
            lag_p50 = int(statistics.median(lags)) if lags else None
            outcome = "new" if new_in_feed else "no_new"
            self._save_success(feed.id, now, res, body_hash, rate, item_count, interval, next_due)
            self._log(feed.id, now, res, outcome, item_count=item_count, new_in_feed=new_in_feed,
                      new_articles=new_articles, skipped_old=skipped_old, excluded=excluded, gap=gap,
                      lag_p50_s=lag_p50, interval_s=interval)
        if gap:
            log.warning("%s: 받은 기사 %d건이 모두 새 기사라 누락이 의심됩니다. 주기를 %ds로 줄입니다",
                        feed.id, len(unique), interval)
        return CollectResult(
            feed.id, outcome, res.status, next_due, interval_s=interval, item_count=item_count,
            new_in_feed=new_in_feed, new_articles=new_articles, skipped_old=skipped_old,
            excluded=excluded, gap_suspected=gap, lag_p50_s=lag_p50, duration_ms=res.duration_ms,
        )

    # ---- 저장 도우미 -------------------------------------------------------

    def _save_success(self, feed_id: str, now: int, res: FetchResult, body_hash: str | None,
                      rate: float | None, item_count: int | None, interval: int, next_due: int) -> None:
        self.conn.execute(
            """UPDATE feeds SET etag = ?, last_modified = ?, body_hash = ?, last_attempt_at = ?,
                   last_success_at = ?, rate_per_h = ?, last_item_count = ?, interval_s = ?,
                   next_due_at = ?, consecutive_failures = 0, last_error = NULL
               WHERE id = ?""",
            (res.etag, res.last_modified, body_hash, now, now, rate, item_count, interval, next_due, feed_id),
        )

    def _log(self, feed_id: str, now: int, res: FetchResult, outcome: str, *, item_count: int | None = None,
             new_in_feed: int | None = None, new_articles: int | None = None, skipped_old: int | None = None,
             excluded: int | None = None, gap: bool = False, lag_p50_s: int | None = None, interval_s: int | None = None,
             error: str | None = None) -> None:
        self.conn.execute(
            """INSERT INTO fetch_log (feed_id, fetched_at, duration_ms, http_status, outcome, item_count,
                   new_in_feed, new_articles, skipped_old, excluded, gap_suspected, lag_p50_s, interval_s, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (feed_id, now, res.duration_ms, res.status, outcome, item_count, new_in_feed, new_articles,
             skipped_old, excluded, int(gap), lag_p50_s, interval_s, error),
        )
