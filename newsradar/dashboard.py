"""대시보드(4단계)에 내보낼 데이터. web.py가 JSON으로 내보낸다.

모든 함수는 기준 시각 at에 알던 것만 쓴다: 처음 본 시각, 수집 시각, 판정 시각이 at 이하인 행.
그래서 지난 시각을 넣으면 그때의 화면을 다시 볼 수 있다. 다만 묶음 배정은 지금 상태이므로,
나중에 합쳐진 묶음은 합쳐진 채로 보인다. 사후 확신 없이 다시 보려면 tools/trend_backtest.py를 쓴다.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from typing import Any

from .sections import CATEGORIES, UNCLASSIFIED, category_of, story_categories
from .summaries import MODEL_NAMES, blocked_outlets, labels_at
from .trends import ARTICLE_TIME_SQL as T
from .trends import KNOWN_SQL, PHOTO_SQL, TRUSTED_SQL, TrendBoard, TrendParams, compute_trends

HOUR = 3600
# 판정 기록 사이가 이보다 벌어지면 그 사이에는 run이 멈춰 있었던 것으로 본다
SNAPSHOT_GAP_S = 15 * 60
# 마지막 수집이 이보다 오래되면 수집기가 멈춘 것으로 본다 (가장 긴 수집 주기 5분의 두 배)
COLLECTING_WITHIN_S = 600
# 이보다 오래된 AI 브리핑은 지금의 브리핑으로 보여 주지 않는다
BRIEF_FRESH_S = 3600
# 공개 페이지에서 제목을 싣지 않는 언론사의 기사 자리에 쓰는 글 (링크는 그대로 둔다)
HIDDEN_TITLE = "제목은 원문에서 확인 (재배포 금지 고지)"
# 카테고리별 기사 흐름의 칸 크기: 범위마다 24칸 안팎
CATEGORY_BUCKET_S = {3: 600, 6: 900, 12: 1800, 24: 3600}
# 묶음마다 싣는 화제도 추이 점의 최대 개수
HISTORY_POINTS = 36


def overview(conn: sqlite3.Connection, at: int, params: TrendParams = TrendParams(), hours: int = 6,
             limit: int = 30, hide: frozenset[str] = frozenset(), cadence_s: int | None = None) -> dict[str, Any]:
    """화면 한 장에 필요한 모든 것. 한 번에 계산해 숫자끼리 어긋나지 않게 한다.
    hide: 제목을 싣지 않을 언론사(공개 페이지용). cadence_s: run 대신 정해진 간격으로 한 번씩 돌 때 그 간격."""
    since = at - hours * HOUR
    gap_s = max(SNAPSHOT_GAP_S, 3 * cadence_s) if cadence_s else SNAPSHOT_GAP_S
    stale_s = max(COLLECTING_WITHIN_S, 3 * cadence_s) if cadence_s else COLLECTING_WITHIN_S
    board = compute_trends(conn, at, params)
    feeds = feed_status(conn, at, stale_s=stale_s)
    timeline = issue_timeline(conn, since, at, gap_s=gap_s, hide=hide)
    # 카테고리: 범위 안 기사와 화면에 오를 묶음 모두에 대해 한 번에 정한다
    window = _window_articles(conn, min(since, at - 2 * HOUR), at)
    multi = [t for t in board.trends if t.outlets >= 2]
    cats = story_category_map(conn, {r[0] for r in window} | {t.story_id for t in multi}
                              | {st["story_id"] for st in timeline["stories"]}, at)
    categories = category_hot(window, board, cats, since, at, CATEGORY_BUCKET_S.get(hours, max(600, hours * 150)))
    # 순위표에 오를 묶음(두 곳 이상이 다룬 앞 limit개), 이슈 전부, 카테고리별 상위 묶음.
    # 제목은 모두 display_titles를 거친다
    tops = [t["story_id"] for r in categories["rows"] for t in r["top"]]
    shown_ids = [t.story_id for t in multi][:limit] + [t.story_id for t in board.issues] + tops
    titles = display_titles(conn, list(dict.fromkeys(shown_ids)), at, hide)
    rows = board_rows(board, params, limit, titles, cats)
    history = story_history(conn, [r["story_id"] for r in rows["rows"]], since, at)
    for r in rows["rows"]:
        r["history"] = history.get(r["story_id"], [])
    for r in categories["rows"]:
        for t in r["top"]:
            t["title"] = titles.get(t["story_id"], t["title"])
    for st in timeline["stories"]:
        st["category"] = cats.get(st["story_id"])
    shown = [r["story_id"] for r in rows["rows"]] + [s["story_id"] for s in timeline["stories"]] + tops
    return {
        "at": at,
        "since": since,
        "hours": hours,
        "bounds": bounds(conn),
        "params": {"window_s": params.window_s, "share": params.share, "min_outlets": params.min_outlets,
                   "half_life_s": params.half_life_s},
        "summary": summary(conn, at, board, feeds, titles, stale_s=stale_s),
        "board": rows,
        "categories": categories,
        "timeline": timeline,
        "activity": outlet_activity(conn, since, at),
        "feeds": feeds,
        "ai": ai_overview(conn, at, list(dict.fromkeys(shown))),
    }


def _window_articles(conn: sqlite3.Connection, since: int, at: int) -> list[tuple[int | None, str, str | None, int]]:
    """since 뒤 기사 시각을 가진, at에 알던 기사(사진 기사 빼고): (묶음, 언론사, 분류 이름, 기사 시각)."""
    return [tuple(r) for r in conn.execute(
        f"""SELECT a.story_id, a.outlet, a.section, {T} AS t FROM articles a
            WHERE {KNOWN_SQL} AND NOT {PHOTO_SQL} AND {T} > :since""",
        {"now": at, "since": since},
    )]


def story_category_map(conn: sqlite3.Connection, story_ids: set[int] | list[int], at: int) -> dict[int, str]:
    """묶음마다 카테고리: at까지 본 기사들의 분류 이름을 언론사마다 한 표로 모은 다수결."""
    ids = [i for i in story_ids if i is not None]
    if not ids:
        return {}
    rows = conn.execute(
        """SELECT a.story_id, a.outlet, a.section FROM articles a
           WHERE a.first_seen_at <= :now AND a.section IS NOT NULL
             AND a.story_id IN (SELECT value FROM json_each(:ids))""",
        {"now": at, "ids": json.dumps(sorted(ids))},
    ).fetchall()
    return story_categories((r[0], r[1], r[2]) for r in rows)


def category_hot(window: list[tuple[int | None, str, str | None, int]], board: TrendBoard, cats: dict[int, str],
                 since: int, at: int, bucket_s: int, top_n: int = 3) -> dict[str, Any]:
    """카테고리별 HOT 지표.
    화제도: 두 곳 이상이 다룬 묶음의 화제도 합(그 묶음의 카테고리로). 기사 수: 사진 기사를 뺀 기사,
    기사에 분류가 없으면 그 기사가 든 묶음의 카테고리로 센다. 그래도 모르면 '분류 없음'."""
    start = since - since % bucket_s
    buckets = list(range(start, at, bucket_s))
    names = [*CATEGORIES, UNCLASSIFIED]
    rows = {c: {"category": c, "heat": 0.0, "stories": 0, "issues": 0, "articles_1h": 0, "articles_prev_1h": 0,
                "articles": 0, "series": [0] * len(buckets), "top": []} for c in names}
    own_1h = 0
    total_1h = 0
    classified_1h = 0
    for story_id, _outlet, section, t in window:
        own = category_of(section)
        c = own or cats.get(story_id) or UNCLASSIFIED
        r = rows[c]
        if t > at - HOUR:
            own_1h += own is not None
            r["articles_1h"] += 1
            total_1h += 1
            classified_1h += c != UNCLASSIFIED
        elif t > at - 2 * HOUR:
            r["articles_prev_1h"] += 1
        if t > since:
            r["articles"] += 1
            i = (t - start) // bucket_s
            if 0 <= i < len(buckets):
                r["series"][i] += 1
    for t in board.trends:
        if t.outlets < 2:
            continue
        r = rows[cats.get(t.story_id, UNCLASSIFIED)]
        r["heat"] += t.heat
        r["stories"] += 1
        r["issues"] += t.is_issue
        if len(r["top"]) < top_n:
            r["top"].append({"story_id": t.story_id, "title": t.title, "heat": round(t.heat, 2),
                             "sources": t.sources, "is_issue": t.is_issue})
    heat_total = sum(r["heat"] for r in rows.values())
    for r in rows.values():
        r["heat_share"] = r["heat"] / heat_total if heat_total else 0.0
        r["heat"] = round(r["heat"], 2)
    ranked = sorted((rows[c] for c in CATEGORIES),
                    key=lambda r: (-r["heat"], -r["articles_1h"], names.index(r["category"])))
    out = ranked + [rows[UNCLASSIFIED]]
    return {"bucket_s": bucket_s, "buckets": buckets, "until": at, "articles_1h": total_1h,
            "classified_share_1h": classified_1h / total_1h if total_1h else None,
            "own_section_share_1h": own_1h / total_1h if total_1h else None, "rows": out}


def story_history(conn: sqlite3.Connection, story_ids: list[int], since: int, at: int,
                  points: int = HISTORY_POINTS) -> dict[int, list[list[float | int]]]:
    """판정 기록으로 본 묶음별 화제도·출처 수 추이 [[시각, 화제도, 출처 수, 이슈 여부], ...].
    범위를 points칸으로 나눠 칸마다 마지막 기록만 남긴다."""
    if not story_ids:
        return {}
    step = max(300, (at - since) // points)
    out: dict[int, dict[int, list[float | int]]] = {}
    for r in conn.execute(
        """SELECT story_id, at, heat, sources, is_issue FROM trend_snapshots
           WHERE at > :since AND at <= :now AND story_id IN (SELECT value FROM json_each(:ids)) ORDER BY at""",
        {"since": since, "now": at, "ids": json.dumps(story_ids)},
    ):
        out.setdefault(r["story_id"], {})[(r["at"] - since) // step] = [r["at"], round(r["heat"], 2), r["sources"],
                                                                         int(r["is_issue"])]
    return {sid: list(v.values()) for sid, v in out.items()}


def ai_overview(conn: sqlite3.Connection, at: int, story_ids: list[int]) -> dict[str, Any]:
    """at까지 저장된 AI 이름·요약과 가장 최근 브리핑. AI를 한 번도 돌리지 않았으면 seen이 거짓이다."""
    seen = conn.execute("SELECT 1 FROM story_labels WHERE created_at <= ? LIMIT 1", (at,)).fetchone() is not None
    labels = {sid: label_dict(r) for sid, r in labels_at(conn, story_ids, at).items()}
    b = conn.execute(
        """SELECT * FROM briefings WHERE status = 'ok' AND created_at <= ? AND created_at > ?
           ORDER BY created_at DESC, id DESC LIMIT 1""",
        (at, at - BRIEF_FRESH_S),
    ).fetchone()
    briefing = None if b is None else {
        "created_at": b["created_at"], "lines": json.loads(b["lines"]), "story_ids": json.loads(b["story_ids"]),
        "model": b["model"], "model_name": MODEL_NAMES.get(b["model"], b["model"]),
    }
    return {"seen": seen, "labels": labels, "briefing": briefing, "excluded_outlets": sorted(blocked_outlets(conn))}


def label_dict(r: sqlite3.Row) -> dict[str, Any]:
    return {"name": r["name"], "summary": r["summary"], "angle": r["angle"] or "", "mixed": bool(r["mixed"]),
            "created_at": r["created_at"], "basis_at": r["basis_at"], "titles_n": r["titles_n"],
            "outlets_n": r["outlets_n"], "model": r["model"], "model_name": MODEL_NAMES.get(r["model"], r["model"])}


def bounds(conn: sqlite3.Connection) -> dict[str, int | None]:
    """되돌려 볼 수 있는 범위: 가장 오래된 수집부터 마지막 수집까지."""
    first, last = conn.execute("SELECT MIN(first_seen_at), MAX(first_seen_at) FROM articles").fetchone()
    last_fetch = conn.execute("SELECT MAX(fetched_at) FROM fetch_log").fetchone()[0]
    first_record = conn.execute("SELECT MIN(at) FROM trend_snapshots").fetchone()[0]
    return {"first": first, "last": max(filter(None, (last, last_fetch)), default=None),
            "first_record": first_record}


def display_titles(conn: sqlite3.Connection, story_ids: list[int], at: int,
                   hide: frozenset[str] = frozenset()) -> dict[int, str]:
    """화면에 쓸 묶음 제목. 묶음 제목이 사진 기사 제목이면 at까지 본 첫 일반 기사 제목으로 바꾼다.
    hide에 든 언론사만 쓴 제목이면 다른 언론사의 첫 제목으로 바꾸고, 그런 제목이 없으면 싣지 않는다."""
    ids = json.dumps(story_ids)
    story_photo = PHOTO_SQL.replace("a.title", "s.title")
    reps = {r[0]: (r[1], bool(r[2])) for r in conn.execute(
        f"SELECT s.id, s.title, {story_photo} FROM stories s WHERE s.id IN (SELECT value FROM json_each(?))", (ids,))}
    arts: dict[int, list[tuple[str, str, bool, bool]]] = {}
    for r in conn.execute(
        f"""SELECT a.story_id, a.outlet, a.title, {PHOTO_SQL} AS photo, a.first_seen_at <= :now AS seen
            FROM articles a WHERE a.story_id IN (SELECT value FROM json_each(:ids))
            ORDER BY a.story_id, {T}, a.id""",
        {"now": at, "ids": ids},
    ):
        arts.setdefault(r[0], []).append((r[1], r[2], bool(r[3]), bool(r[4])))
    out = {}
    for sid, (title, photo) in reps.items():
        every = arts.get(sid, [])
        # 대표 제목을 쓴 기사가 모두 hide 언론사 것이면 그 제목은 싣지 않는다
        hidden_only = bool(hide) and not any(t == title and o not in hide for o, t, _, _ in every)
        if photo or hidden_only:
            usable = [(t, p) for o, t, p, seen in every if seen and o not in hide]
            pick = next((t for t, p in usable if not p), None)
            if pick is None and hidden_only:
                pick = usable[0][0] if usable else HIDDEN_TITLE
            title = pick or title
        out[sid] = title
    return out


def board_rows(board: TrendBoard, params: TrendParams, limit: int = 30,
               titles: dict[int, str] | None = None, cats: dict[int, str] | None = None) -> dict[str, Any]:
    """화제도 순위. 두 곳 이상이 다룬 묶음만."""
    titles = titles or {}
    cats = cats or {}
    rows = []
    for t in board.trends:
        if t.outlets < 2:
            continue
        rows.append({
            "story_id": t.story_id, "title": titles.get(t.story_id, t.title), "heat": t.heat,
            "outlets": t.outlets, "sources": t.sources,
            "simultaneous": t.simultaneous, "photo_only": t.photo_only, "new_outlets": t.new_outlets,
            "articles": t.articles, "first_at": t.first_at, "last_at": t.last_at,
            "outlet_names": list(t.outlet_names), "is_issue": t.is_issue,
            "is_new": t.first_at > board.at - params.window_s,
            "category": cats.get(t.story_id),
        })
        if len(rows) >= limit:
            break
    return {"active_outlets": board.active_outlets, "issue_min": board.issue_min, "rows": rows}


def summary(conn: sqlite3.Connection, at: int, board: TrendBoard, feeds: list[dict[str, Any]],
            titles: dict[int, str] | None = None, stale_s: int = COLLECTING_WITHIN_S) -> dict[str, Any]:
    # 최근 12시간의 정시별 기사 수. 첫 수집 전 시간은 피드에 남아 있던 일부 기사뿐이라 뺀다
    collected_from = conn.execute("SELECT MIN(first_seen_at) FROM articles").fetchone()[0] or at
    start = max((at // HOUR - 11) * HOUR, collected_from - collected_from % HOUR)
    args = {"now": at, "since": at - HOUR, "start": start}
    new_1h = conn.execute(f"SELECT COUNT(*) FROM articles a WHERE {KNOWN_SQL} AND {T} > :since", args).fetchone()[0]
    by_hour = dict(conn.execute(
        f"""SELECT ({T} / {HOUR}) * {HOUR} AS b, COUNT(*) FROM articles a
            WHERE {KNOWN_SQL} AND {T} >= :start GROUP BY b""",
        args,
    ).fetchall())
    hourly = [{"start": b, "count": by_hour.get(b, 0)} for b in range(args["start"], at, HOUR)]
    lags = _lags(conn, at - HOUR, at)
    enabled = [f for f in feeds if f["enabled"]]
    last_fetch = max((f["last_fetch_at"] or 0 for f in enabled), default=0) or None
    issues = board.issues
    return {
        "issues": len(issues),
        "top_issue": (titles or {}).get(issues[0].story_id, issues[0].title) if issues else None,
        "top_issue_id": issues[0].story_id if issues else None,
        "active_outlets": board.active_outlets,
        "issue_min": board.issue_min,
        "new_articles_1h": new_1h,
        "hourly": hourly,
        "lag_p50_s": _quantile(lags, 0.5),
        "lag_n": len(lags),
        "feeds_ok": sum(1 for f in enabled if f["state"] == "ok"),
        "feeds_enabled": len(enabled),
        "last_fetch_at": last_fetch,
        "collecting": last_fetch is not None and at - last_fetch <= stale_s,
    }


def issue_timeline(conn: sqlite3.Connection, since: int, until: int, gap_s: int = SNAPSHOT_GAP_S,
                   hide: frozenset[str] = frozenset()) -> dict[str, Any]:
    """판정 기록(trend_snapshots)으로 본 이슈 구간. run이 실제로 남긴 기록이므로 사후 확신이 없다.
    기록 사이가 gap_s보다 벌어지면 그 사이는 기록이 끊긴 것으로 본다."""
    times = [r[0] for r in conn.execute(
        "SELECT DISTINCT at FROM trend_snapshots WHERE at > ? AND at <= ? ORDER BY at", (since, until))]
    recorded: list[list[int]] = []
    for t in times:
        if recorded and t - recorded[-1][1] <= gap_s:
            recorded[-1][1] = t
        else:
            recorded.append([t, t])
    first_record = conn.execute("SELECT MIN(at) FROM trend_snapshots").fetchone()[0]
    index = {t: i for i, t in enumerate(times)}

    issue_times: dict[int, list[int]] = {}
    peak: dict[int, int] = {}
    titles: dict[int, str] = {}
    for r in conn.execute(
        """SELECT p.story_id, p.at, p.sources, s.title FROM trend_snapshots p JOIN stories s ON s.id = p.story_id
           WHERE p.is_issue = 1 AND p.at > ? AND p.at <= ? ORDER BY p.story_id, p.at""",
        (since, until),
    ):
        issue_times.setdefault(r["story_id"], []).append(r["at"])
        peak[r["story_id"]] = max(peak.get(r["story_id"], 0), r["sources"])
        titles[r["story_id"]] = r["title"]
    if not issue_times:
        return {"since": since, "until": until, "recorded": recorded, "stories": []}

    titles.update(display_titles(conn, list(issue_times), until, hide))
    args = {"now": until, "ids": json.dumps(list(issue_times))}
    first_flag = dict(conn.execute(
        """SELECT story_id, MIN(at) FROM trend_snapshots
           WHERE is_issue = 1 AND at <= :now AND story_id IN (SELECT value FROM json_each(:ids))
           GROUP BY story_id""",
        args,
    ).fetchall())
    # 첫 기사 시각은 이슈 판정과 같은 기준(시각을 아는 기사, 사진 기사 빼고)
    first_at = dict(conn.execute(
        f"""SELECT a.story_id, MIN({T}) FROM articles a
            WHERE {KNOWN_SQL} AND NOT {PHOTO_SQL} AND a.story_id IN (SELECT value FROM json_each(:ids))
            GROUP BY a.story_id""",
        args,
    ).fetchall())

    stories = []
    for sid, ts in issue_times.items():
        segments = []
        for t in ts:
            i = index[t]
            if segments and segments[-1]["_i"] == i - 1 and t - times[i - 1] <= gap_s:
                segments[-1]["_i"], segments[-1]["last"] = i, t
            else:
                segments.append({"_i": i, "start": t, "last": t})
        out = []
        for seg in segments:
            j = seg["_i"] + 1
            follows = j < len(times) and times[j] - seg["last"] <= gap_s
            out.append({"start": seg["start"], "end": times[j] if follows else seg["last"],
                        "ongoing": j == len(times) and until - seg["last"] <= gap_s})
        flagged = first_flag[sid]
        before_record = flagged == first_record
        first = first_at.get(sid)
        stories.append({
            "story_id": sid, "title": titles[sid], "first_at": first, "first_flagged_at": flagged,
            "lag_s": None if before_record or first is None else max(0, flagged - first),
            "before_record": before_record, "peak_sources": peak[sid],
            "issue_s": sum(s["end"] - s["start"] for s in out), "segments": out,
        })
    stories.sort(key=lambda s: (s["first_flagged_at"], s["story_id"]))
    return {"since": since, "until": until, "recorded": recorded, "stories": stories}


def outlet_activity(conn: sqlite3.Connection, since: int, until: int) -> dict[str, Any]:
    """언론사 × 시간(KST 정시 단위) 기사 수와 언론사별 피드 지연."""
    start = since - since % HOUR  # KST는 UTC+9시간이라 UTC 정시가 곧 KST 정시다
    buckets = list(range(start, until, HOUR))
    outlets = [r[0] for r in conn.execute(
        "SELECT outlet FROM feeds WHERE enabled = 1 GROUP BY outlet ORDER BY MIN(rowid)")]
    counts: dict[str, dict[int, int]] = {}
    for outlet, b, n in conn.execute(
        f"""SELECT a.outlet, ({T} / {HOUR}) * {HOUR} AS b, COUNT(*) FROM articles a
            WHERE {KNOWN_SQL} AND {T} >= :start GROUP BY a.outlet, b""",
        {"now": until, "start": start},
    ):
        counts.setdefault(outlet, {})[b] = n
    outlets += sorted(set(counts) - set(outlets))
    lags: dict[str, list[int]] = {}
    for outlet, lag in conn.execute(
        f"""SELECT outlet, first_seen_at - published_at FROM articles
            WHERE first_seen_at > ? AND first_seen_at <= ? AND backfill = 0 AND time_flag IN ({TRUSTED_SQL})""",
        (since, until),
    ):
        lags.setdefault(outlet, []).append(max(0, lag))
    rows = []
    for o in outlets:
        series = [counts.get(o, {}).get(b, 0) for b in buckets]
        lag = lags.get(o, [])
        rows.append({"outlet": o, "counts": series, "total": sum(series),
                     "lag_p50_s": _quantile(lag, 0.5), "lag_p90_s": _quantile(lag, 0.9), "lag_n": len(lag)})
    return {"bucket_s": HOUR, "buckets": buckets, "until": until, "rows": rows,
            "max": max((c for r in rows for c in r["counts"]), default=0)}


def feed_status(conn: sqlite3.Connection, at: int, hours: int = 24,
                stale_s: int = COLLECTING_WITHIN_S) -> list[dict[str, Any]]:
    """피드별 수집 상태. 수집 기록(fetch_log)에서 at 이전만 보고 다시 계산한다."""
    since = at - hours * HOUR
    out = []
    for f in conn.execute("SELECT id, outlet, category, enabled, note FROM feeds ORDER BY enabled DESC, rowid"):
        last = conn.execute(
            """SELECT fetched_at, outcome, http_status, interval_s, error FROM fetch_log
               WHERE feed_id = ? AND fetched_at <= ? ORDER BY fetched_at DESC, id DESC LIMIT 1""",
            (f["id"], at),
        ).fetchone()
        last_ok = conn.execute(
            "SELECT MAX(fetched_at) FROM fetch_log WHERE feed_id = ? AND fetched_at <= ? AND outcome != 'error'",
            (f["id"], at),
        ).fetchone()[0]
        fails = conn.execute(
            """SELECT COUNT(*) FROM fetch_log
               WHERE feed_id = ? AND fetched_at <= ? AND fetched_at > ? AND outcome = 'error'""",
            (f["id"], at, last_ok or 0),
        ).fetchone()[0]
        w = conn.execute(
            """SELECT COUNT(*) AS n, SUM(outcome IN ('not_modified', 'unchanged')) AS quiet,
                      SUM(outcome = 'error') AS errors, SUM(gap_suspected) AS gaps
               FROM fetch_log WHERE feed_id = ? AND fetched_at > ? AND fetched_at <= ?""",
            (f["id"], since, at),
        ).fetchone()
        new = conn.execute(
            """SELECT COUNT(*) FROM articles
               WHERE first_feed_id = ? AND backfill = 0 AND first_seen_at > ? AND first_seen_at <= ?""",
            (f["id"], since, at),
        ).fetchone()[0]
        lags = _lags(conn, since, at, f["id"])
        interval = last["interval_s"] if last else None
        if not f["enabled"]:
            state = "off"
        elif last is None:
            state = "none"
        elif fails >= 3:
            state = "critical"
        elif fails:
            state = "warning"
        elif at - last["fetched_at"] > max(3 * (interval or 300), stale_s):
            state = "stale"
        else:
            state = "ok"
        out.append({
            "id": f["id"], "outlet": f["outlet"], "category": f["category"], "enabled": bool(f["enabled"]),
            "note": f["note"],
            "state": state, "last_fetch_at": last["fetched_at"] if last else None, "last_ok_at": last_ok,
            "last_outcome": last["outcome"] if last else None, "http_status": last["http_status"] if last else None,
            "last_error": last["error"] if last and last["outcome"] == "error" else None,
            "interval_s": interval, "consecutive_failures": fails,
            "fetches": w["n"], "quiet_share": (w["quiet"] or 0) / w["n"] if w["n"] else None,
            "errors": w["errors"] or 0, "gaps": w["gaps"] or 0, "new_articles": new,
            "lag_p50_s": _quantile(lags, 0.5), "lag_p90_s": _quantile(lags, 0.9),
        })
    return out


def story_flow(conn: sqlite3.Connection, story_id: int, at: int,
               hide: frozenset[str] = frozenset()) -> dict[str, Any] | None:
    """묶음 하나가 언론사들 사이에 퍼진 과정: 기사마다 기사 시각과 수집기가 처음 본 시각.
    hide에 든 언론사의 기사는 제목 대신 HIDDEN_TITLE을 싣는다."""
    s = conn.execute("SELECT id, title FROM stories WHERE id = ?", (story_id,)).fetchone()
    if s is None:
        return None
    articles = []
    for r in conn.execute(
        f"""SELECT a.id, a.outlet, a.title, a.url, a.published_at, a.first_seen_at, {T} AS t, a.time_flag,
                   a.backfill, a.section, {PHOTO_SQL} AS photo,
                   NOT (a.backfill = 1 AND a.time_flag NOT IN ({TRUSTED_SQL})) AS datable
            FROM articles a WHERE a.story_id = :story AND a.first_seen_at <= :now ORDER BY t, a.id""",
        {"story": story_id, "now": at},
    ):
        url = r["url"] if r["url"].startswith(("https://", "http://")) else None
        articles.append({
            "id": r["id"], "outlet": r["outlet"], "title": HIDDEN_TITLE if r["outlet"] in hide else r["title"],
            "url": url, "t": r["t"],
            "published_at": r["published_at"], "first_seen_at": r["first_seen_at"], "time_flag": r["time_flag"],
            "backfill": bool(r["backfill"]), "photo": bool(r["photo"]), "datable": bool(r["datable"]),
            "section": r["section"], "category": category_of(r["section"]),
        })
    if not articles:
        return None
    outlets: list[str] = []
    for a in sorted(articles, key=lambda a: (a["photo"] or not a["datable"], a["t"])):
        if a["outlet"] not in outlets:
            outlets.append(a["outlet"])
    snapshots = [dict(r) for r in conn.execute(
        """SELECT at, rank, heat, outlets, sources, is_issue, issue_min FROM trend_snapshots
           WHERE story_id = ? AND at <= ? ORDER BY at""",
        (story_id, at),
    )]
    flagged = next((p["at"] for p in snapshots if p["is_issue"]), None)
    title = display_titles(conn, [story_id], at, hide).get(story_id, HIDDEN_TITLE if hide else s["title"])
    label = labels_at(conn, [story_id], at).get(story_id)
    category = story_category_map(conn, [story_id], at).get(story_id)
    return {"story_id": s["id"], "title": title, "label": None if label is None else label_dict(label), "at": at,
            "category": category, "articles": articles, "outlets": outlets, "first_flagged_at": flagged,
            "snapshots": snapshots}


def _lags(conn: sqlite3.Connection, since: int, until: int, feed_id: str | None = None) -> list[int]:
    """그 사이에 처음 본 기사(첫 수집 기사 빼고, 시각을 믿을 수 있는 것)의 피드 지연."""
    query = f"""SELECT first_seen_at - published_at FROM articles
                WHERE first_seen_at > ? AND first_seen_at <= ? AND backfill = 0 AND time_flag IN ({TRUSTED_SQL})"""
    params: tuple = (since, until)
    if feed_id is not None:
        query += " AND first_feed_id = ?"
        params += (feed_id,)
    return [max(0, r[0]) for r in conn.execute(query, params)]


def _quantile(values: list[int], q: float) -> int | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return int(statistics.quantiles(values, n=100, method="inclusive")[round(q * 100) - 1])
