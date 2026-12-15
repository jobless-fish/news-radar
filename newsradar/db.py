"""SQLite 스키마와 연결. 시각은 모두 UTC epoch 초(INTEGER)로 저장한다."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import Feed

SCHEMA_VERSION = 6

SCHEMA = """
CREATE TABLE IF NOT EXISTS feeds (
    id                   TEXT PRIMARY KEY,
    outlet               TEXT NOT NULL,
    url                  TEXT NOT NULL,
    category             TEXT NOT NULL,
    enabled              INTEGER NOT NULL,
    ai_allowed           INTEGER NOT NULL,
    tz_policy            TEXT NOT NULL,
    -- 수집 상태
    etag                 TEXT,
    last_modified        TEXT,
    body_hash            TEXT,
    last_attempt_at      INTEGER,
    last_success_at      INTEGER,
    next_due_at          INTEGER NOT NULL DEFAULT 0,
    interval_s           INTEGER,
    rate_per_h           REAL,
    last_item_count      INTEGER,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error           TEXT
);

-- 기사 한 건 = 정규화한 URL 하나. 본문은 저장하지 않는다.
CREATE TABLE IF NOT EXISTS articles (
    id            INTEGER PRIMARY KEY,
    url_hash      TEXT NOT NULL UNIQUE,
    url           TEXT NOT NULL,
    outlet        TEXT NOT NULL,
    first_feed_id TEXT NOT NULL,
    title         TEXT NOT NULL,
    title_first   TEXT NOT NULL,
    title_changes INTEGER NOT NULL DEFAULT 0,
    published_at  INTEGER NOT NULL,      -- 보정한 기사 시각
    published_raw TEXT,                  -- 피드에 적힌 원래 문자열
    time_flag     TEXT NOT NULL,         -- ok | assumed_kst | tz_fixed | missing | unparsed | future
    backfill      INTEGER NOT NULL DEFAULT 0,  -- 피드 첫 수집 때 이미 올라와 있던 기사
    first_seen_at INTEGER NOT NULL,
    last_seen_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_articles_published ON articles(published_at);
CREATE INDEX IF NOT EXISTS idx_articles_first_seen ON articles(first_seen_at);
CREATE INDEX IF NOT EXISTS idx_articles_feed ON articles(first_feed_id, first_seen_at);

-- 어떤 피드에서 그 기사를 봤는가 (같은 언론사의 전체·섹션 피드가 겹칠 때)
CREATE TABLE IF NOT EXISTS article_feeds (
    article_id    INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    feed_id       TEXT NOT NULL,
    first_seen_at INTEGER NOT NULL,
    PRIMARY KEY (article_id, feed_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS fetch_log (
    id            INTEGER PRIMARY KEY,
    feed_id       TEXT NOT NULL,
    fetched_at    INTEGER NOT NULL,
    duration_ms   INTEGER,
    http_status   INTEGER,
    outcome       TEXT NOT NULL,         -- new | no_new | not_modified | unchanged | error
    item_count    INTEGER,
    new_in_feed   INTEGER,
    new_articles  INTEGER,
    skipped_old   INTEGER,
    excluded      INTEGER,
    gap_suspected INTEGER NOT NULL DEFAULT 0,
    lag_p50_s     INTEGER,
    interval_s    INTEGER,
    error         TEXT
);
CREATE INDEX IF NOT EXISTS idx_fetch_log_feed ON fetch_log(feed_id, fetched_at);
CREATE INDEX IF NOT EXISTS idx_fetch_log_time ON fetch_log(fetched_at);

-- 원본 행을 지우기 전에 남기는 하루 단위 집계 (KST 날짜, 수집 시각 기준)
CREATE TABLE IF NOT EXISTS daily_feed_stats (
    day           TEXT NOT NULL,
    feed_id       TEXT NOT NULL,
    outlet        TEXT NOT NULL,
    articles      INTEGER NOT NULL DEFAULT 0,
    time_missing  INTEGER NOT NULL DEFAULT 0,
    time_fixed    INTEGER NOT NULL DEFAULT 0,
    time_future   INTEGER NOT NULL DEFAULT 0,
    retitled      INTEGER NOT NULL DEFAULT 0,
    fetches       INTEGER NOT NULL DEFAULT 0,
    errors        INTEGER NOT NULL DEFAULT 0,
    gaps          INTEGER NOT NULL DEFAULT 0,
    lag_p50_s     INTEGER,
    PRIMARY KEY (day, feed_id)
);

-- 집계를 마친 날짜. 한 번 마친 날짜는 다시 계산하지 않는다.
CREATE TABLE IF NOT EXISTS rollup_days (
    day       TEXT PRIMARY KEY,
    rolled_at INTEGER NOT NULL
);
"""


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate_v2(conn: sqlite3.Connection) -> None:
    """같은 사건 기사 묶음(stories). 중간에 멈춰도 다시 실행하면 이어지도록 모든 단계를 멱등하게 둔다."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS stories (
            id            INTEGER PRIMARY KEY,
            title         TEXT NOT NULL,        -- 대표 제목: 묶음 중심에 가장 가까운 기사
            first_at      INTEGER NOT NULL,     -- 묶음 안 가장 이른 기사 시각
            last_at       INTEGER NOT NULL,     -- 묶음 안 가장 늦은 기사 시각
            article_count INTEGER NOT NULL,
            outlet_count  INTEGER NOT NULL,
            updated_at    INTEGER NOT NULL      -- 묶음에 기사가 마지막으로 붙은 수집 시각
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_stories_last ON stories(last_at)")
    cols = _columns(conn, "articles")
    if "story_id" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN story_id INTEGER REFERENCES stories(id) ON DELETE SET NULL")
    if "story_sim" not in cols:
        conn.execute("ALTER TABLE articles ADD COLUMN story_sim REAL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_articles_story ON articles(story_id)")
    # 0.1.0 초기본에는 fetch_log.excluded가 없었다
    if "excluded" not in _columns(conn, "fetch_log"):
        conn.execute("ALTER TABLE fetch_log ADD COLUMN excluded INTEGER")


def _migrate_v3(conn: sqlite3.Connection) -> None:
    """이슈 판정 기록(3단계). 5분마다와 새 이슈가 생길 때 화제도 상위 묶음과 이슈인 묶음을 남긴다."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS trend_snapshots (
            at             INTEGER NOT NULL,   -- 판정 시각
            story_id       INTEGER NOT NULL,   -- 묶음이 합쳐지면 남은 묶음 번호로 옮긴다
            rank           INTEGER NOT NULL,   -- 화제도 순위
            heat           REAL NOT NULL,
            outlets        INTEGER NOT NULL,   -- 최근 창 안 언론사 수
            sources        INTEGER NOT NULL,   -- 동시 공개한 언론사들을 하나로 센 수 (이슈 판정 기준)
            new_outlets    INTEGER NOT NULL,   -- 그중 창 안에서 처음 다룬 언론사 수
            articles       INTEGER NOT NULL,
            is_issue       INTEGER NOT NULL,
            active_outlets INTEGER NOT NULL,   -- 그때 창 안에 기사를 낸 언론사 수
            issue_min      INTEGER NOT NULL,   -- 그때의 이슈 기준 언론사 수
            PRIMARY KEY (at, story_id)
        ) WITHOUT ROWID"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_snapshots_story ON trend_snapshots(story_id, at)")


def _migrate_v4(conn: sqlite3.Connection) -> None:
    """AI 이름·요약과 브리핑(5단계). 다시 만들 때마다 한 줄씩 쌓아, 지난 시각 보기에서 그때의 요약을 보여 준다."""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS story_labels (
            id            INTEGER PRIMARY KEY,
            story_id      INTEGER NOT NULL,   -- 묶음이 합쳐지면 남는 묶음 번호로 옮긴다
            created_at    INTEGER NOT NULL,   -- 저장한 시각 (화면에 보이기 시작한 시각)
            basis_at      INTEGER NOT NULL,   -- 이 시각까지 본 제목으로 만들었다
            model         TEXT NOT NULL,
            status        TEXT NOT NULL,      -- ok | refused | error
            input_hash    TEXT NOT NULL,      -- 모델과 보낸 기사 목록. 같은 입력으로 다시 묻지 않는다
            article_ids   TEXT NOT NULL,      -- 보낸 기사 id (JSON)
            titles_n      INTEGER NOT NULL,
            outlets_n     INTEGER NOT NULL,
            name          TEXT,
            summary       TEXT,
            angle         TEXT,
            mixed         INTEGER,
            error         TEXT,
            input_tokens  INTEGER,
            output_tokens INTEGER,
            latency_ms    INTEGER
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_labels_story ON story_labels(story_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_labels_time ON story_labels(created_at)")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS briefings (
            id            INTEGER PRIMARY KEY,
            created_at    INTEGER NOT NULL,
            basis_at      INTEGER NOT NULL,
            model         TEXT NOT NULL,
            status        TEXT NOT NULL,      -- ok | refused | error
            input_hash    TEXT NOT NULL,
            story_ids     TEXT NOT NULL,      -- 브리핑에 넣은 이슈 묶음 (JSON)
            lines         TEXT,               -- 브리핑 줄 (JSON)
            error         TEXT,
            input_tokens  INTEGER,
            output_tokens INTEGER,
            latency_ms    INTEGER
        )"""
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_briefings_time ON briefings(created_at)")


def _migrate_v5(conn: sqlite3.Connection) -> None:
    """언론사가 붙인 분류 이름(섹션). 카테고리는 sections.py가 화면을 만들 때 바꾼다.
    이 열이 생기기 전에 모은 기사는 비어 있다(묶음 다수결과 같은 묶음의 다른 기사로 채운다)."""
    if "section" not in _columns(conn, "articles"):
        conn.execute("ALTER TABLE articles ADD COLUMN section TEXT")


def _migrate_v6(conn: sqlite3.Connection) -> None:
    """피드 메모(설정의 note). 꺼 둔 피드는 왜 껐는지 수집 상태 화면에 보여 준다."""
    if "note" not in _columns(conn, "feeds"):
        conn.execute("ALTER TABLE feeds ADD COLUMN note TEXT")


MIGRATIONS = {2: _migrate_v2, 3: _migrate_v3, 4: _migrate_v4, 5: _migrate_v5, 6: _migrate_v6}


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.executescript(SCHEMA)
    version = conn.execute("PRAGMA user_version").fetchone()[0] or 1
    for target in sorted(MIGRATIONS):
        if version < target:
            with conn:
                MIGRATIONS[target](conn)
                conn.execute(f"PRAGMA user_version = {target}")
            version = target
    return conn


def sync_feeds(conn: sqlite3.Connection, feeds: tuple[Feed, ...]) -> None:
    """설정 파일의 피드를 DB에 반영한다. 수집 상태는 건드리지 않고,
    URL이 바뀐 피드만 캐시 정보(ETag 등)를 지운다. 설정에서 빠진 피드는 끈다."""
    with conn:
        for f in feeds:
            conn.execute(
                """
                INSERT INTO feeds (id, outlet, url, category, enabled, ai_allowed, tz_policy, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    outlet = excluded.outlet,
                    note = excluded.note,
                    category = excluded.category,
                    enabled = excluded.enabled,
                    ai_allowed = excluded.ai_allowed,
                    tz_policy = excluded.tz_policy,
                    etag = CASE WHEN feeds.url = excluded.url THEN feeds.etag END,
                    last_modified = CASE WHEN feeds.url = excluded.url THEN feeds.last_modified END,
                    body_hash = CASE WHEN feeds.url = excluded.url THEN feeds.body_hash END,
                    url = excluded.url
                """,
                (f.id, f.outlet, f.url, f.category, int(f.enabled), int(f.ai_allowed), f.tz_policy, f.note or None),
            )
        ids = [f.id for f in feeds]
        placeholders = ",".join("?" * len(ids)) or "''"
        conn.execute(f"UPDATE feeds SET enabled = 0 WHERE id NOT IN ({placeholders})", ids)
