"""이슈 감지 되돌려 보기: 수집한 기사를 처음 본 순서대로 빈 DB에 다시 흘려 넣으며
run과 똑같이 1분마다 묶고 판정해, 이슈를 언제 잡았는지 잰다.

    python tools/trend_backtest.py data/news.db
    python tools/trend_backtest.py data/news.db --share 0.4 --no-collapse --count-photos

묶기도 그 시점까지 본 기사만으로 다시 하므로, 나중에 들어온 기사로 묶음이 합쳐진 결과를
미리 아는 일(사후 확신)이 없다. 첫 수집 때 이미 올라와 있던 기사로 시작한 이슈는
감지 시간을 잴 수 없으므로 "수집 전 시작"으로 따로 센다.

걸린 시간은 둘로 나눈다.
  첫 기사 → 기준 도달: 기준 수만큼의 언론사가 기사를 낸 시각(기사 시각)까지. 언론사들이 퍼뜨리는 시간이다.
  기준 도달 → 판정: 피드에 늦게 나타나거나 수집 주기를 기다린 시간. 이 시스템이 줄일 수 있는 쪽이다.
"""

from __future__ import annotations

import argparse
import sqlite3
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from newsradar.db import connect  # noqa: E402
from newsradar.stories import StoryParams, cluster_pending  # noqa: E402
from newsradar.timeparse import fmt_kst  # noqa: E402
from newsradar.trends import PHOTO_SQL, TrendParams, compute_trends  # noqa: E402

COLUMNS = ["id", "url_hash", "url", "outlet", "first_feed_id", "title", "title_first", "title_changes",
           "published_at", "published_raw", "time_flag", "backfill", "first_seen_at", "last_seen_at"]


@dataclass
class Detected:
    founder: int                 # 묶음을 연 기사 번호 (합쳐져도 따라갈 수 있게)
    flagged_at: int
    crossed_at: int              # 판정 때 본 기사들로 따져, 기사 시각으로 기준을 넘긴 시각
    sources_at_flag: int
    outlets_at_flag: tuple[str, ...]
    ticks: list[int] = field(default_factory=list)
    peak_sources: int = 0


def replay(src: Path, step_s: int, story: StoryParams, trend: TrendParams,
           start: int | None = None,
           end: int | None = None) -> tuple[dict[int, Detected], sqlite3.Connection, int, int]:
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    rows = s.execute(f"SELECT {', '.join(COLUMNS)} FROM articles ORDER BY first_seen_at, id").fetchall()
    s.close()
    first_fetch = rows[0][COLUMNS.index("first_seen_at")]
    start = start or first_fetch
    end = end or rows[-1][COLUMNS.index("first_seen_at")]
    tmp = Path(tempfile.mkdtemp()) / "replay.db"
    conn = connect(tmp)
    seen_col = COLUMNS.index("first_seen_at")
    marks = ",".join("?" * len(COLUMNS))
    i = 0
    detected: dict[int, Detected] = {}  # founder → 기록
    t = start
    while t <= end + step_s:
        batch = []
        while i < len(rows) and rows[i][seen_col] <= t:
            batch.append(rows[i])
            i += 1
        if batch:
            with conn:
                conn.executemany(f"INSERT INTO articles ({', '.join(COLUMNS)}) VALUES ({marks})", batch)
            cluster_pending(conn, t, story)
        board = compute_trends(conn, t, trend)
        for tr in board.issues:
            founder = conn.execute("SELECT MIN(id) FROM articles WHERE story_id = ?", (tr.story_id,)).fetchone()[0]
            d = detected.get(founder)
            if d is None:
                d = detected[founder] = Detected(founder, t, _crossed_at(conn, tr, board, t, trend), tr.sources,
                                                 tr.outlet_names)
            d.ticks.append(t)
            d.peak_sources = max(d.peak_sources, tr.sources)
        t += step_s
    return detected, conn, first_fetch, start


def _counted(trend: TrendParams) -> str:
    return "1" if trend.count_photos else f"NOT {PHOTO_SQL}"


def _crossed_at(conn: sqlite3.Connection, tr, board, now: int, trend: TrendParams) -> int:
    """창 안 언론사를 첫 기사 시각 순으로 세워, 기준 수(동시 공개로 하나로 센 만큼 더해)째 언론사의 시각."""
    firsts = sorted(r[0] for r in conn.execute(
        f"""SELECT MIN(MIN(a.published_at, a.first_seen_at)) FROM articles a
            WHERE a.story_id = ? AND a.first_seen_at <= ? AND MIN(a.published_at, a.first_seen_at) > ?
              AND {_counted(trend)}
            GROUP BY a.outlet""",
        (tr.story_id, now, now - trend.window_s),
    ))
    need = board.issue_min + (tr.outlets - tr.sources)
    return firsts[min(need, len(firsts)) - 1] if firsts else now


def summarize(detected: dict[int, Detected], conn: sqlite3.Connection, first_fetch: int, step_s: int,
              trend: TrendParams = TrendParams()) -> str:
    # 합쳐진 묶음은 최종 묶음 하나로 모은다
    final: dict[int, list[Detected]] = {}
    for d in detected.values():
        sid = conn.execute("SELECT story_id FROM articles WHERE id = ?", (d.founder,)).fetchone()[0]
        final.setdefault(sid, []).append(d)
    lines, lat_pub, lat_seen, lat_spread, lat_ours, flicker, before = [], [], [], [], [], 0, 0
    for sid, ds in sorted(final.items(), key=lambda x: min(d.flagged_at for d in x[1])):
        info = conn.execute(
            """SELECT s.title, MIN(MIN(a.published_at, a.first_seen_at)) AS t0, MIN(a.first_seen_at) AS seen0,
                      COUNT(DISTINCT a.outlet) AS outlets
               FROM articles a JOIN stories s ON s.id = a.story_id WHERE a.story_id = ? AND """ + _counted(trend),
            (sid,),
        ).fetchone()
        first = min(ds, key=lambda d: d.flagged_at)
        flagged = first.flagged_at
        ticks = sorted({t for d in ds for t in d.ticks})
        runs = 1 + sum(1 for a, b in zip(ticks, ticks[1:]) if b - a > step_s)
        flicker += runs > 1
        pre = info["t0"] < first_fetch
        before += pre
        if not pre:
            lat_pub.append((flagged - info["t0"]) / 60)
            lat_seen.append((flagged - info["seen0"]) / 60)
            lat_spread.append((first.crossed_at - info["t0"]) / 60)
            lat_ours.append((flagged - first.crossed_at) / 60)
        spread, ours = round((first.crossed_at - info["t0"]) / 60), round((flagged - first.crossed_at) / 60)
        took = "수집 전 시작" if pre else f"{spread + ours}분 = {spread}+{ours}"
        peak, kept = max(d.peak_sources for d in ds), len(ticks) * step_s // 60
        lines.append(f"  {fmt_kst(info['t0'], '%H:%M')}  {fmt_kst(flagged, '%H:%M')}  {took:>12}  "
                     f"{kept:>4}분  {runs:>2}  {peak:>2}/{info['outlets']:<2} {info['title'][:42]}")
    head = "  첫 기사  판정       걸린 시간(=기준 도달+판정까지)  이슈 유지  구간  최대출처/전체  대표 제목"
    out = [head, *lines, ""]
    out.append(f"이슈 {len(final)}개 (수집 전 시작 {before}개), 두 번 이상 켜졌다 꺼진 이슈 {flicker}개")
    if lat_pub:
        q = statistics.quantiles(lat_pub, n=10) if len(lat_pub) >= 2 else [lat_pub[0]] * 9
        out.append(f"수집 중 시작한 이슈 {len(lat_pub)}개: 첫 기사→판정 중앙값 {statistics.median(lat_pub):.0f}분, "
                   f"p90 {q[8]:.0f}분 / 첫 기사를 처음 본 뒤→판정 중앙값 {statistics.median(lat_seen):.0f}분")
        out.append(f"  그중 첫 기사→기준 도달(언론사들이 퍼뜨리는 시간) 중앙값 {statistics.median(lat_spread):.0f}분, "
                   f"기준 도달→판정(피드 지연·수집 주기) 중앙값 {statistics.median(lat_ours):.0f}분, "
                   f"최대 {max(lat_ours):.0f}분")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("db", type=Path)
    p.add_argument("--step", type=int, default=60, help="판정 간격 (초)")
    p.add_argument("--threshold", type=float, default=StoryParams.threshold)
    p.add_argument("--min-outlets", type=int, default=TrendParams.min_outlets)
    p.add_argument("--share", type=float, default=TrendParams.share)
    p.add_argument("--window", type=int, default=TrendParams.window_s)
    p.add_argument("--no-collapse", action="store_true", help="동시 공개를 따로 세지 않는다")
    p.add_argument("--count-photos", action="store_true", help="사진 기사도 센다")
    args = p.parse_args(argv)
    trend = TrendParams(window_s=args.window, min_outlets=args.min_outlets, share=args.share,
                        collapse_simultaneous=not args.no_collapse, count_photos=args.count_photos)
    started = time.perf_counter()
    detected, conn, first_fetch, _ = replay(args.db, args.step, StoryParams(threshold=args.threshold), trend)
    print(f"{trend}\n수집 시작 {fmt_kst(first_fetch)} · {time.perf_counter() - started:.0f}초\n")
    print(summarize(detected, conn, first_fetch, args.step, trend))


if __name__ == "__main__":
    main()
