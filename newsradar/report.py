"""터미널용 상태 보고: 피드별 수집 건강 상태와 최근 기사."""

from __future__ import annotations

import sqlite3
import statistics
import unicodedata

from .timeparse import TRUSTED_TIME_FLAGS, fmt_kst

_TRUSTED_SQL = ",".join(f"'{f}'" for f in TRUSTED_TIME_FLAGS)


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _pad(text: str, width: int, right: bool = False) -> str:
    gap = max(0, width - _width(text))
    return " " * gap + text if right else text + " " * gap


def _truncate(text: str, width: int) -> str:
    out, used = "", 0
    for ch in text:
        w = _width(ch)
        if used + w > width - 1:
            return out + "…"
        out += ch
        used += w
    return out


def table(headers: list[str], rows: list[list[str]], right: set[int] | None = None) -> str:
    right = right or set()
    widths = [max(_width(str(c)) for c in col) for col in zip(headers, *rows)]
    lines = ["  ".join(_pad(h, w, i in right) for i, (h, w) in enumerate(zip(headers, widths)))]
    lines.append("  ".join("-" * w for w in widths))
    for row in rows:
        lines.append("  ".join(_pad(str(c), w, i in right) for i, (c, w) in enumerate(zip(row, widths))))
    return "\n".join(lines)


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}초"
    if seconds < 3600:
        return f"{seconds // 60}분"
    return f"{seconds / 3600:.1f}시간"


def _quantile(values: list[int], q: float) -> int | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return int(statistics.quantiles(values, n=100, method="inclusive")[int(q * 100) - 1])


def status_report(conn: sqlite3.Connection, now: int, hours: int = 24) -> str:
    since = now - hours * 3600
    feeds = conn.execute("SELECT * FROM feeds ORDER BY enabled DESC, id").fetchall()
    logs = {
        r["feed_id"]: r
        for r in conn.execute(
            """SELECT feed_id, COUNT(*) AS n, SUM(outcome = 'error') AS errors,
                      SUM(outcome IN ('not_modified', 'unchanged')) AS quiet,
                      SUM(gap_suspected) AS gaps
               FROM fetch_log WHERE fetched_at >= ? GROUP BY feed_id""",
            (since,),
        )
    }
    articles: dict[str, int] = {
        r["feed_id"]: r["n"]
        for r in conn.execute(
            """SELECT first_feed_id AS feed_id, COUNT(*) AS n FROM articles
               WHERE first_seen_at >= ? AND backfill = 0 GROUP BY first_feed_id""",
            (since,),
        )
    }
    lags: dict[str, list[int]] = {}
    for r in conn.execute(
        f"""SELECT first_feed_id AS feed_id, first_seen_at - published_at AS lag FROM articles
            WHERE first_seen_at >= ? AND backfill = 0 AND time_flag IN ({_TRUSTED_SQL})""",
        (since,),
    ):
        lags.setdefault(r["feed_id"], []).append(max(0, r["lag"]))

    headers = ["피드", "언론사", "마지막 성공", "주기", "시간당", "수집", "변화없음", "오류", "누락의심",
               f"새 기사({hours}h)", "지연 p50", "지연 p90", "상태"]
    rows = []
    for f in feeds:
        lg = logs.get(f["id"])
        n = lg["n"] if lg else 0
        state = "꺼짐" if not f["enabled"] else ("정상" if not f["consecutive_failures"] else
                                                 f"실패 {f['consecutive_failures']}회: {f['last_error']}")
        rows.append([
            f["id"], f["outlet"], fmt_kst(f["last_success_at"]), _duration(f["interval_s"]),
            "-" if f["rate_per_h"] is None else f"{f['rate_per_h']:.0f}",
            str(n), f"{(lg['quiet'] or 0) / n:.0%}" if n else "-", str(lg["errors"] or 0) if lg else "0",
            str(lg["gaps"] or 0) if lg else "0", str(articles.get(f["id"], 0)),
            _duration(_quantile(lags.get(f["id"], []), 0.5)), _duration(_quantile(lags.get(f["id"], []), 0.9)),
            _truncate(state, 40),
        ])
    out = [f"수집 상태 (최근 {hours}시간, {fmt_kst(now, '%Y-%m-%d %H:%M')} KST)", "",
           table(headers, rows, right={4, 5, 6, 7, 8, 9, 10, 11})]

    total = conn.execute("SELECT COUNT(*), MIN(first_seen_at) FROM articles").fetchone()
    flags = conn.execute("SELECT time_flag, COUNT(*) AS n FROM articles GROUP BY time_flag ORDER BY n DESC").fetchall()
    multi = conn.execute(
        "SELECT COUNT(*) FROM (SELECT article_id FROM article_feeds GROUP BY article_id HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    retitled = conn.execute("SELECT COUNT(*) FROM articles WHERE title_changes > 0").fetchone()[0]
    days = conn.execute("SELECT COUNT(*) FROM rollup_days").fetchone()[0]
    out += [
        "",
        f"보관 중인 기사 {total[0]:,}건 (가장 오래된 수집 {fmt_kst(total[1])})  ·  일별 집계 {days}일",
        "시각 품질: " + ", ".join(f"{r['time_flag']} {r['n']:,}" for r in flags),
        f"여러 피드에 실린 기사 {multi:,}건  ·  제목이 바뀐 기사 {retitled:,}건",
    ]
    return "\n".join(out)


def recent_articles(conn: sqlite3.Connection, limit: int = 20, outlet: str | None = None) -> str:
    query = "SELECT * FROM articles"
    params: list = []
    if outlet:
        query += " WHERE outlet = ?"
        params.append(outlet)
    query += " ORDER BY published_at DESC, id DESC LIMIT ?"
    params.append(limit)
    rows = []
    for r in conn.execute(query, params):
        flag = "" if r["time_flag"] == "ok" else r["time_flag"]
        rows.append([fmt_kst(r["published_at"]), r["outlet"], _truncate(r["title"], 60), flag])
    return table(["기사 시각", "언론사", "제목", "시각 플래그"], rows)


def stories_report(conn: sqlite3.Connection, now: int, hours: int = 6, limit: int = 20,
                   min_outlets: int = 2) -> str:
    rows = []
    for s in conn.execute(
        """SELECT * FROM stories WHERE last_at >= ? AND outlet_count >= ?
           ORDER BY outlet_count DESC, article_count DESC, last_at DESC LIMIT ?""",
        (now - hours * 3600, min_outlets, limit),
    ):
        outlets = [r["outlet"] for r in conn.execute(
            "SELECT outlet, MIN(published_at) AS t FROM articles WHERE story_id = ? GROUP BY outlet ORDER BY t",
            (s["id"],),
        )]
        rows.append([str(s["id"]), fmt_kst(s["first_at"], "%H:%M"), fmt_kst(s["last_at"], "%H:%M"),
                     str(s["outlet_count"]), str(s["article_count"]), _truncate(s["title"], 50),
                     _truncate(", ".join(outlets), 36)])
    head = f"기사 묶음 (최근 {hours}시간, 언론사 {min_outlets}곳 이상, {fmt_kst(now, '%Y-%m-%d %H:%M')} KST)"
    if not rows:
        return head + "\n\n해당하는 묶음이 없습니다."
    return head + "\n\n" + table(["번호", "처음", "마지막", "언론사", "기사", "대표 제목", "언론사 목록"],
                                 rows, right={0, 3, 4})


def story_detail(conn: sqlite3.Connection, story_id: int) -> str:
    s = conn.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()
    if s is None:
        return f"{story_id}번 묶음이 없습니다."
    rows = []
    for a in conn.execute(
        "SELECT * FROM articles WHERE story_id = ? ORDER BY published_at, id", (story_id,)
    ):
        sim = "시작" if a["story_sim"] is None else f"{a['story_sim']:.2f}"
        rows.append([fmt_kst(a["published_at"]), a["outlet"], sim, _truncate(a["title"], 60)])
    head = (f"{story_id}번 묶음: {s['title']}\n"
            f"언론사 {s['outlet_count']}곳 · 기사 {s['article_count']}건 · "
            f"{fmt_kst(s['first_at'])} ~ {fmt_kst(s['last_at'])}")
    return head + "\n\n" + table(["기사 시각", "언론사", "유사도", "제목"], rows, right={2})


def trends_report(board, limit: int = 10) -> str:
    """지금 화제도 순위. 두 곳 이상이 다룬 묶음만 보인다."""
    rows = []
    for rank, t in enumerate((t for t in board.trends if t.outlets >= 2), 1):
        if rank > limit:
            break
        note = []
        if t.simultaneous:
            note.append(f"동시 공개 {t.simultaneous}곳")
        if t.photo_only:
            note.append(f"사진만 {t.photo_only}곳")
        if t.first_at > board.at - 3600:
            note.append("새 묶음")
        rows.append([str(rank), "★" if t.is_issue else "", f"{t.heat:.1f}", f"{t.sources}/{t.outlets}",
                     str(t.new_outlets), fmt_kst(t.first_at, "%H:%M"), _truncate(t.title, 44),
                     _truncate(", ".join(t.outlet_names), 30), " ".join(note)])
    head = (f"지금 뜨는 묶음 ({fmt_kst(board.at, '%Y-%m-%d %H:%M')} KST)\n"
            f"최근 1시간 기사를 낸 언론사 {board.active_outlets}곳 → 이슈 기준 {board.issue_min}곳 이상 (★)")
    if not rows:
        return head + "\n\n두 곳 이상이 다룬 묶음이 없습니다."
    return head + "\n\n" + table(
        ["순위", "이슈", "화제도", "출처/언론사", "새로", "첫 기사", "대표 제목", "최근 1시간 언론사", "비고"],
        rows, right={0, 2, 3, 4},
    )


def issues_report(conn: sqlite3.Connection, now: int, hours: int = 24) -> str:
    """run이 남긴 판정 기록으로 본 이슈 이력: 언제 처음 이슈로 잡혔고 얼마나 갔는가.
    기록을 시작한 첫 판정에서 이미 이슈였다면 언제 이슈가 됐는지 모르므로 걸린 시간을 비운다."""
    rows = []
    started = conn.execute("SELECT MIN(at) FROM trend_snapshots").fetchone()[0]
    for r in conn.execute(
        """SELECT p.story_id, s.title, s.first_at, MIN(p.at) AS flagged, MAX(p.at) AS last_flagged,
                  MAX(p.sources) AS peak, COUNT(*) AS snaps
           FROM trend_snapshots p JOIN stories s ON s.id = p.story_id
           WHERE p.is_issue = 1 AND p.at >= ?
           GROUP BY p.story_id ORDER BY flagged DESC""",
        (now - hours * 3600,),
    ):
        took = "기록 전" if r["flagged"] == started else f"{max(0, r['flagged'] - r['first_at']) // 60}분"
        rows.append([str(r["story_id"]), fmt_kst(r["first_at"], "%m-%d %H:%M"), fmt_kst(r["flagged"], "%H:%M"),
                     took, fmt_kst(r["last_flagged"], "%H:%M"), str(r["peak"]), _truncate(r["title"], 50)])
    head = f"이슈 이력 (최근 {hours}시간, {fmt_kst(now, '%Y-%m-%d %H:%M')} KST)"
    if not rows:
        return head + "\n\n기록된 이슈가 없습니다. `run`이 5분마다, 그리고 새 이슈가 생길 때 판정을 남깁니다."
    return head + "\n\n" + table(
        ["번호", "첫 기사", "이슈 판정", "걸린 시간", "마지막 판정", "최대 출처", "대표 제목"], rows, right={0, 3, 5},
    )
