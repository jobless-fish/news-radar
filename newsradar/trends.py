"""지금 뜨는 이슈 찾기 (3단계).

2단계의 묶음 하나를 이슈 후보로 보고, 기사 수가 아니라 서로 다른 언론사 수를 센다.
한 언론사의 사진 연재나 후속 기사로는 이슈가 되지 않게 하기 위해서다.

기사 시각
  t = min(기사 시각, 처음 본 시각). 피드에 늦게 나타난 기사(조선일보는 밤에 쓴 기사가 오전에
  나타나기도 한다)를 지금의 화제로 세지 않기 위해 기사 시각을 쓴다. 다만 시각을 믿을 수 없는
  기사(pubDate 없음 등)는 처음 본 시각으로 대신 저장되어 있어서, 그중 첫 수집 때 이미 있던 기사는
  언제 기사인지 알 수 없으므로 뺀다.

화제도 (순위)
  언론사마다 그 묶음에서 가장 최근 기사의 나이로 점수를 매긴다: 0.5 ** (나이 / 반감기), 최대 1점.
  묶음의 화제도는 그 합이다. 언론사 수가 같으면 방금 퍼진 이슈가 위로 오고, 기사가 끊기면 저절로 내려간다.

이슈 판정 ("평소보다 많은 언론사")
  최근 창(기본 1시간)에 기사를 낸 언론사 가운데 share(기본 30%) 이상, 최소 min_outlets(기본 3곳)가
  다룬 묶음을 이슈로 본다. 낮에 13곳이 모두 기사를 내면 4곳, 밤에 5곳만 내면 3곳이 기준이 된다.

동시 공개 (보도 시점이 정해진 보도자료)
  정부·기업 보도자료는 "보도 시점 11:00"처럼 공개 시각이 정해져 있어, 여러 언론사가 정각 직후에
  한꺼번에 기사를 올린다. 2026-12-15 11:00과 12:00에는 공시가격, 자동차안전도평가, 보험사기 신고 포상금
  같은 묶음이 각각 14개, 17개씩 2~5곳에서 정각 직후에 나왔다. 저절로 퍼진 이슈는 첫 3분 안에 1~2곳뿐이었다.
  그래서 정각·30분 정각(KST)부터 3분 안에 첫 기사를 낸 언론사들은 출처 하나로 센다.
  나중에 따로 받아 쓰거나 후속 기사를 낸 언론사는 그대로 세므로, 정말 퍼지는 발표는 이슈가 된다.

사진 기사
  제목이 [포토]·[사진]·[화보]로 시작하는 기사는 세지 않는다. 사진 기자는 제작발표회 같은 정해진
  행사(포토콜)에 가서 한 언론사가 수십 장씩 올린다. 2026-12-15에는 영화 제작보고회 묶음에 두 곳이
  사진 기사만 34건을 올려, 글 기사를 낸 두 곳과 합쳐 이슈 기준(4곳)을 넘었다.
"""

from __future__ import annotations

import math
import sqlite3
from collections import defaultdict
from dataclasses import dataclass

from .timeparse import TRUSTED_TIME_FLAGS

SIMULTANEOUS_SLOT_S = 1800  # 정각과 30분 정각
SIMULTANEOUS_WITHIN_S = 180  # 그 뒤 3분 안

# 기사 시각으로 쓸 값과, :now에 알던 기사 가운데 시각을 알 수 없는 첫 수집 기사를 빼는 조건 (articles 별칭 a)
ARTICLE_TIME_SQL = "MIN(a.published_at, a.first_seen_at)"
TRUSTED_SQL = ",".join(f"'{f}'" for f in sorted(TRUSTED_TIME_FLAGS))
KNOWN_SQL = f"a.first_seen_at <= :now AND NOT (a.backfill = 1 AND a.time_flag NOT IN ({TRUSTED_SQL}))"
_T, _USABLE = ARTICLE_TIME_SQL, KNOWN_SQL
# 사진 기사 (articles 별칭 a). SQLite LIKE에서 [는 보통 글자다
PHOTO_SQL = "(a.title LIKE '[포토%' OR a.title LIKE '[사진%' OR a.title LIKE '[화보%')"


@dataclass(frozen=True)
class TrendParams:
    window_s: int = 3600       # 이슈 판정에 쓰는 최근 창
    half_life_s: int = 1800    # 화제도 반감기
    min_outlets: int = 3       # 이슈가 되려면 창 안에서 최소 이만큼의 언론사
    share: float = 0.3         # 창 안에 기사를 낸 언론사 가운데 이 비율 이상
    lookback_s: int = 6 * 3600  # 화제도 계산에서 이보다 오래된 기사는 보지 않는다 (0.5**12 ≈ 0)
    collapse_simultaneous: bool = True  # 동시 공개한 언론사들을 출처 하나로 센다
    count_photos: bool = False  # 사진 기사도 센다


@dataclass(frozen=True)
class Trend:
    story_id: int
    title: str
    heat: float
    outlets: int            # 창 안에서 이 묶음을 다룬 언론사 수
    sources: int            # 동시 공개한 언론사들을 하나로 센 수. 이슈 판정에 쓴다
    simultaneous: int       # 정각 직후 3분 안에 첫 기사를 낸 언론사 수 (2곳 미만이면 0)
    photo_only: int         # 창 안에서 사진 기사만 낸 언론사 수 (outlets에 들지 않는다)
    new_outlets: int        # 그중 창 안에서 처음 이 묶음을 다룬 언론사 수
    articles: int           # 창 안 기사 수
    first_at: int           # 묶음의 첫 기사 시각
    last_at: int            # 묶음의 마지막 기사 시각
    outlet_names: tuple[str, ...]  # 창 안 언론사, 먼저 다룬 순
    is_issue: bool


@dataclass(frozen=True)
class TrendBoard:
    at: int
    active_outlets: int     # 창 안에 기사를 하나라도 낸 언론사 수
    issue_min: int          # 이번 판정에 쓴 최소 언론사 수
    trends: tuple[Trend, ...]  # 화제도 순

    @property
    def issues(self) -> tuple[Trend, ...]:
        return tuple(t for t in self.trends if t.is_issue)


def issue_threshold(active_outlets: int, params: TrendParams) -> int:
    return max(params.min_outlets, math.ceil(params.share * active_outlets - 1e-9))


def compute_trends(conn: sqlite3.Connection, now: int, params: TrendParams = TrendParams()) -> TrendBoard:
    """now 시점에 알고 있던 기사(처음 본 시각 <= now)만으로 화제도와 이슈를 계산한다.
    지난 시점을 넣으면 그때 알던 기사만으로 다시 계산한다. 다만 묶음 배정은 지금 상태라
    나중에 합쳐진 묶음은 합쳐진 채로 센다. 사후 확신 없이 보려면 tools/trend_backtest.py를 쓴다."""
    args = {"now": now, "since": now - params.window_s, "lookback": now - params.lookback_s,
            "photos": params.count_photos}
    counted = _USABLE if params.count_photos else f"{_USABLE} AND NOT {PHOTO_SQL}"
    active = conn.execute(
        f"SELECT COUNT(DISTINCT a.outlet) FROM articles a WHERE {counted} AND {_T} > :since", args
    ).fetchone()[0]
    issue_min = issue_threshold(active, params)

    # 최근에 기사가 붙은 묶음의 기사 전체 (처음 다룬 언론사를 가리려면 창 밖 기사도 필요하다)
    rows = conn.execute(
        f"""SELECT a.story_id, a.outlet, {_T} AS t, s.title, {PHOTO_SQL} AND NOT :photos AS photo
            FROM articles a JOIN stories s ON s.id = a.story_id
            WHERE {_USABLE} AND a.story_id IN (
                SELECT a.story_id FROM articles a
                WHERE {_USABLE} AND a.story_id IS NOT NULL AND {_T} > :lookback)
            ORDER BY a.story_id, t""",
        args,
    ).fetchall()
    by_story: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        by_story[r["story_id"]].append(r)

    trends = []
    for story_id, all_arts in by_story.items():
        arts = [r for r in all_arts if not r["photo"]]
        if not arts:
            continue
        first_by_outlet: dict[str, int] = {}
        last_by_outlet: dict[str, int] = {}
        for r in arts:  # t 순
            first_by_outlet.setdefault(r["outlet"], r["t"])
            last_by_outlet[r["outlet"]] = r["t"]
        burst = _simultaneous(first_by_outlet) if params.collapse_simultaneous else set()
        scores = {o: 0.5 ** ((now - t) / params.half_life_s) for o, t in last_by_outlet.items() if t > args["lookback"]}
        heat = sum(v for o, v in scores.items() if o not in burst)
        heat += max((v for o, v in scores.items() if o in burst), default=0.0)
        in_window = [r for r in arts if r["t"] > args["since"]]
        window_outlets: dict[str, int] = {}
        for r in in_window:
            window_outlets.setdefault(r["outlet"], r["t"])
        new = sum(1 for o in window_outlets if first_by_outlet[o] > args["since"])
        photo_only = {r["outlet"] for r in all_arts if r["photo"] and r["t"] > args["since"]} - window_outlets.keys()
        burst_in_window = len(burst & window_outlets.keys())
        sources = len(window_outlets) - max(0, burst_in_window - 1)
        trends.append(Trend(
            story_id=story_id,
            title=arts[0]["title"],
            heat=round(heat, 3),
            outlets=len(window_outlets),
            sources=sources,
            simultaneous=len(burst),
            photo_only=len(photo_only),
            new_outlets=new,
            articles=len(in_window),
            first_at=arts[0]["t"],
            last_at=arts[-1]["t"],
            outlet_names=tuple(sorted(window_outlets, key=window_outlets.get)),
            is_issue=sources >= issue_min,
        ))
    trends.sort(key=lambda t: (-t.heat, -t.sources, -t.last_at, t.story_id))
    return TrendBoard(at=now, active_outlets=active, issue_min=issue_min, trends=tuple(trends))


def _simultaneous(first_by_outlet: dict[str, int]) -> set[str]:
    """정각·30분 정각부터 3분 안에 첫 기사를 낸 언론사들 (2곳 이상일 때만).
    KST는 UTC+9시간이라 epoch 초를 1800으로 나눈 나머지로 KST 정각·30분을 알 수 있다.
    묶음의 첫 기사가 그 3분 안에 있어야 한다. 이미 퍼지던 이슈를 뒤늦게 다룬 언론사 둘이
    우연히 정각 직후에 기사를 낸 경우(탄핵소추단 묶음에서 실제로 있었다)는 동시 공개가 아니다."""
    if not first_by_outlet:
        return set()
    start = min(first_by_outlet.values())
    slot = start - start % SIMULTANEOUS_SLOT_S
    if start - slot >= SIMULTANEOUS_WITHIN_S:
        return set()
    burst = {o for o, t in first_by_outlet.items() if slot <= t < slot + SIMULTANEOUS_WITHIN_S}
    return burst if len(burst) >= 2 else set()


def save_snapshot(conn: sqlite3.Connection, board: TrendBoard, top: int = 20) -> int:
    """화제도 상위 묶음을 남긴다. 이슈인 묶음은 순위와 상관없이 모두 남긴다.
    4단계 대시보드가 이슈가 언제 떠서 얼마나 갔는지를 그릴 때 쓴다."""
    keep = [(rank, t) for rank, t in enumerate(board.trends, 1) if rank <= top or t.is_issue]
    with conn:
        conn.executemany(
            """INSERT OR REPLACE INTO trend_snapshots
                   (at, story_id, rank, heat, outlets, sources, new_outlets, articles, is_issue,
                    active_outlets, issue_min)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [(board.at, t.story_id, rank, t.heat, t.outlets, t.sources, t.new_outlets, t.articles, int(t.is_issue),
              board.active_outlets, board.issue_min) for rank, t in keep],
        )
    return len(keep)


class IssueWatcher:
    """run 루프에서 쓴다. 판정할 때마다 처음 이슈가 된 묶음을 돌려준다.
    첫 판정은 기준으로만 삼는다: 재시작했을 때 이미 이슈였던 묶음을 새 이슈로 알리지 않기 위해서다.
    이슈가 기준선을 오르내려도 한 번만 알린다. 새 이슈가 생긴 판정은 save가 아니어도 기록해
    이슈 이력의 "처음 판정" 시각이 기록 간격(5분)만큼 늦어지지 않게 한다."""

    def __init__(self, params: TrendParams = TrendParams()):
        self.params = params
        self.known: set[int] | None = None

    def check(self, conn: sqlite3.Connection, now: int, save: bool = False) -> tuple[TrendBoard, list[Trend]]:
        board = compute_trends(conn, now, self.params)
        current = {t.story_id for t in board.issues}
        new = [] if self.known is None else [t for t in board.issues if t.story_id not in self.known]
        self.known = current if self.known is None else self.known | current
        if save or new:
            save_snapshot(conn, board)
        return board, new
