"""같은 사건을 다룬 기사 묶기 (2단계).

방법
  1. 제목을 정규화하고 어절 안 글자 2-gram을 뽑는다 (textnorm).
  2. 보관 중인 전체 기사로 IDF를 계산해 TF-IDF 단위 벡터를 만든다.
     "행정안전부", "대통령"처럼 흔한 조각은 가중치가 낮아진다.
  3. 새 기사를 들어온 순서대로 하나씩, 최근 묶음의 중심(구성 기사 벡터의 합)과
     코사인 유사도로 비교한다. 가장 가까운 묶음이 기준값 이상이면 거기에 넣고,
     아니면 새 묶음을 연다.
  4. 이번에 바뀐 묶음의 중심을 이웃 묶음의 중심과 비교해, 기준값 이상이면 합친다.
     순서대로 한 건씩 묶으면, 두 묶음을 이어 줄 기사가 늦게 와서 한 사건이 여러 묶음으로
     쪼개진 채 남는다. 평가에서 놓친 쌍의 대부분이 이 경우였다.

기사끼리 한 쌍만 닮아도 묶는 방식(single-link)은 A~B, B~C가 이어져
며칠짜리 거대 묶음이 생긴다. 중심과 비교하면 묶음의 주제가 흐려지지 않는다.

기사의 배정은 합칠 때를 빼고는 바꾸지 않는다. 합칠 때는 먼저 생긴 묶음의 번호를 남긴다.
그래야 묶음 번호가 안정되어 3단계(이슈 감지)가 시간에 따른 묶음 크기 변화를 셀 수 있다.
기준값을 바꿨을 때는 rebuild로 전부 다시 묶는다.
"""

from __future__ import annotations

import math
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .textnorm import title_features

# 특징이 이보다 적은 짧은 제목("[포토] 첫눈")은 다른 묶음에 들어가지도, 다른 기사를 받지도 않는다
MIN_FEATURES = 4
# 전체 기사의 이 비율보다 흔한 2-gram은 후보 묶음을 찾을 때 쓰지 않는다 (유사도 계산에는 쓴다)
CANDIDATE_DF_FRAC = 0.02


@dataclass(frozen=True)
class StoryParams:
    threshold: float = 0.35  # tools/story_eval.py로 고른 값 (README 2단계 참고)
    window_s: int = 24 * 3600  # 묶음의 마지막 기사에서 이 시간 안의 기사만 받는다
    merge: bool = True  # 이번에 바뀐 묶음을 중심이 닮은 이웃 묶음과 합친다 (기준값은 threshold)


@dataclass(frozen=True)
class ClusterResult:
    assigned: int
    joined: int
    new_stories: int
    merged: int = 0


class Idf:
    def __init__(self, df: Counter, n_docs: int):
        self.df = df
        self.n = n_docs
        self.candidate_cap = max(20, int(n_docs * CANDIDATE_DF_FRAC))

    def weight(self, feature: str) -> float:
        return math.log((self.n + 1) / (self.df.get(feature, 0) + 1)) + 1

    def vector(self, features: set[str]) -> dict[str, float]:
        vec = {f: self.weight(f) for f in features}
        norm = math.sqrt(sum(w * w for w in vec.values())) or 1.0
        return {f: w / norm for f, w in vec.items()}

    def selective(self, feature: str) -> bool:
        return self.df.get(feature, 0) <= self.candidate_cap


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(w * b.get(f, 0.0) for f, w in a.items())


@dataclass(eq=False)
class _Story:
    id: int | None
    first_at: int
    last_at: int
    centroid: dict[str, float] = field(default_factory=dict)
    members: list[tuple[int, str, str, dict[str, float]]] = field(default_factory=list)  # (id, outlet, title, vec)
    touched: bool = False
    joinable: bool = True
    merged_into: _Story | None = None
    merge_sim: float | None = None
    _norm: float | None = None

    def norm(self) -> float:
        if self._norm is None:
            self._norm = math.sqrt(sum(w * w for w in self.centroid.values())) or 1.0
        return self._norm

    def add(self, article_id: int, outlet: str, title: str, vec: dict[str, float], at: int) -> None:
        for f, w in vec.items():
            self.centroid[f] = self.centroid.get(f, 0.0) + w
        self._norm = None
        self.members.append((article_id, outlet, title, vec))
        self.first_at = min(self.first_at, at)
        self.last_at = max(self.last_at, at)

    def absorb(self, other: _Story, sim: float) -> None:
        for f, w in other.centroid.items():
            self.centroid[f] = self.centroid.get(f, 0.0) + w
        self._norm = None
        self.members.extend(other.members)
        self.first_at = min(self.first_at, other.first_at)
        self.last_at = max(self.last_at, other.last_at)
        self.touched = True
        other.merged_into = self
        other.merge_sim = round(sim, 4)

    def similarity(self, vec: dict[str, float]) -> float:
        return cosine(vec, self.centroid) / self.norm()

    def similarity_to(self, other: _Story) -> float:
        return cosine(self.centroid, other.centroid) / (self.norm() * other.norm())

    def overlaps(self, other: _Story, window_s: int) -> bool:
        return other.first_at - self.last_at <= window_s and self.first_at - other.last_at <= window_s

    def final(self) -> _Story:
        s = self
        while s.merged_into is not None:
            s = s.merged_into
        return s

    def representative(self) -> str:
        """중심에 가장 가까운 기사의 제목. 같으면 먼저 들어온 기사."""
        best = max(self.members, key=lambda m: (round(self.similarity(m[3]), 6), -m[0]))
        return best[2]


def build_idf(conn: sqlite3.Connection) -> Idf:
    df: Counter = Counter()
    n = 0
    for (title,) in conn.execute("SELECT title FROM articles"):
        df.update(title_features(title))
        n += 1
    return Idf(df, n)


def cluster_pending(conn: sqlite3.Connection, now: int, params: StoryParams = StoryParams()) -> ClusterResult:
    """아직 묶음이 없는 기사를 묶는다.

    배정은 쓰기 잠금(BEGIN IMMEDIATE) 안에서 하므로, 수집기와 동시에 돌려도
    같은 기사를 두 번 배정하지 않는다. 가장 오래 걸리는 IDF 계산(7일치 5.6만 건에서 약 0.8초)은
    잠금을 잡기 전에 해서 그동안 수집기가 기다리지 않게 한다. 그 사이 들어온 기사의 2-gram은
    IDF에 없어 가중치가 가장 높게 잡히는데, 통계값이라 결과에 거의 영향이 없다.
    """
    if conn.execute("SELECT 1 FROM articles WHERE story_id IS NULL LIMIT 1").fetchone() is None:
        return ClusterResult(0, 0, 0)
    idf = build_idf(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = _cluster_locked(conn, now, params, idf)
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise


def _load_stories(conn: sqlite3.Connection, since: int, idf: Idf) -> list[_Story]:
    """since 이후에 기사가 있었던 묶음을 불러와 중심을 다시 계산한다."""
    stories = {
        r["id"]: _Story(r["id"], r["first_at"], r["last_at"])
        for r in conn.execute("SELECT id, first_at, last_at FROM stories WHERE last_at >= ?", (since,))
    }
    ids = list(stories)
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        marks = ",".join("?" * len(chunk))
        for r in conn.execute(
            f"""SELECT id, outlet, title, published_at, story_id FROM articles
                WHERE story_id IN ({marks}) ORDER BY first_seen_at, published_at, id""",
            chunk,
        ):
            feats = title_features(r["title"])
            story = stories[r["story_id"]]
            story.add(r["id"], r["outlet"], r["title"], idf.vector(feats), r["published_at"])
            if len(story.members) == 1 and len(feats) < MIN_FEATURES:
                story.joinable = False
    return list(stories.values())


def _cluster_locked(conn: sqlite3.Connection, now: int, params: StoryParams, idf: Idf) -> ClusterResult:
    pending = conn.execute(
        """SELECT id, outlet, title, published_at FROM articles
           WHERE story_id IS NULL ORDER BY first_seen_at, published_at, id"""
    ).fetchall()
    if not pending:
        return ClusterResult(0, 0, 0)

    # 이번에 배정할 기사들과 시간이 겹칠 수 있는 기존 묶음만 불러온다
    earliest = min(r["published_at"] for r in pending)
    active = _load_stories(conn, earliest - params.window_s, idf)
    index: dict[str, set[int]] = defaultdict(set)  # 2-gram → active 안의 위치

    def index_story(pos: int) -> None:
        s = active[pos]
        if not s.joinable:
            return
        for f in s.centroid:
            if idf.selective(f):
                index[f].add(pos)

    def candidates(vec: dict[str, float]) -> set[int]:
        found: set[int] = set()
        for f in vec:
            if idf.selective(f):
                found.update(index.get(f, ()))
        return found

    for pos in range(len(active)):
        index_story(pos)

    assignments: list[tuple[int, _Story, float | None]] = []
    joined = 0
    for r in pending:
        feats = title_features(r["title"])
        vec = idf.vector(feats)
        at = r["published_at"]
        best: tuple[float, int] | None = None
        if len(feats) >= MIN_FEATURES:
            for pos in candidates(vec):
                s = active[pos]
                if at - s.last_at > params.window_s or s.first_at - at > params.window_s:
                    continue
                sim = s.similarity(vec)
                if sim >= params.threshold and (best is None or sim > best[0]):
                    best = (sim, pos)
        if best is not None:
            story = active[best[1]]
            story.add(r["id"], r["outlet"], r["title"], vec, at)
            story.touched = True
            index_story(best[1])
            assignments.append((r["id"], story, round(best[0], 4)))
            joined += 1
        else:
            story = _Story(None, at, at, touched=True, joinable=len(feats) >= MIN_FEATURES)
            story.add(r["id"], r["outlet"], r["title"], vec, at)
            active.append(story)
            index_story(len(active) - 1)
            assignments.append((r["id"], story, None))

    merged = _merge_touched(active, index_story, candidates, params) if params.merge else 0

    # 저장: 살아남은 묶음 먼저(새 번호를 받는다), 그다음 합쳐져 사라진 기존 묶음의 기사를 옮긴다
    new_stories = 0
    for story in active:
        if not story.touched or story.merged_into is not None:
            continue
        values = (story.representative(), story.first_at, story.last_at, len(story.members),
                  len({m[1] for m in story.members}), now)
        if story.id is None:
            story.id = conn.execute(
                """INSERT INTO stories (title, first_at, last_at, article_count, outlet_count, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                values,
            ).lastrowid
            new_stories += 1
        else:
            conn.execute(
                """UPDATE stories SET title = ?, first_at = ?, last_at = ?, article_count = ?,
                       outlet_count = ?, updated_at = ? WHERE id = ?""",
                (*values, story.id),
            )
    for story in active:
        if story.merged_into is None or story.id is None:
            continue
        # 사라지는 묶음을 연 기사는 이제 '시작'이 아니므로 합칠 때의 유사도를 적어 둔다
        conn.execute("UPDATE articles SET story_sim = ? WHERE story_id = ? AND story_sim IS NULL",
                     (story.merge_sim, story.id))
        keep_id = story.final().id
        conn.execute("UPDATE articles SET story_id = ? WHERE story_id = ?", (keep_id, story.id))
        # 이슈 기록도 남는 묶음으로 옮긴다. 같은 시각에 둘 다 있으면 남는 묶음의 기록을 둔다
        conn.execute(
            """DELETE FROM trend_snapshots WHERE story_id = ?
                   AND at IN (SELECT at FROM trend_snapshots WHERE story_id = ?)""",
            (story.id, keep_id),
        )
        conn.execute("UPDATE trend_snapshots SET story_id = ? WHERE story_id = ?", (keep_id, story.id))
        # AI 요약도 옮긴다. 남는 묶음의 제목이 늘었으니 run이 필요하면 다시 요약한다
        conn.execute("UPDATE story_labels SET story_id = ? WHERE story_id = ?", (keep_id, story.id))
        conn.execute("DELETE FROM stories WHERE id = ?", (story.id,))
    conn.executemany(
        "UPDATE articles SET story_id = ?, story_sim = ? WHERE id = ?",
        [
            (story.final().id, story.merge_sim if sim is None and story.merged_into else sim, article_id)
            for article_id, story, sim in assignments
        ],
    )
    return ClusterResult(assigned=len(assignments), joined=joined, new_stories=new_stories, merged=merged)


def _merge_touched(active: list[_Story], index_story, candidates, params: StoryParams) -> int:
    """이번에 바뀐 묶음마다 중심이 가장 닮은 이웃을 찾아 기준값 이상이면 합친다.
    합친 묶음은 중심이 달라지므로 다시 이웃을 찾는다."""
    merged = 0
    work = [pos for pos, s in enumerate(active) if s.touched and s.joinable]
    while work:
        pos = work.pop()
        s = active[pos]
        if s.merged_into is not None:
            continue
        best: tuple[float, int] | None = None
        for other_pos in candidates(s.centroid):
            o = active[other_pos]
            if o is s or o.merged_into is not None or not o.joinable or not s.overlaps(o, params.window_s):
                continue
            sim = s.similarity_to(o)
            if sim >= params.threshold and (best is None or sim > best[0]):
                best = (sim, other_pos)
        if best is None:
            continue
        # 저장된 번호가 있는 쪽, 둘 다 있으면 먼저 생긴 쪽, 둘 다 새것이면 먼저 열린 쪽을 남긴다
        keep_pos, gone_pos = sorted(
            (pos, best[1]),
            key=lambda p: (active[p].id is None, active[p].id or 0, p),
        )
        active[keep_pos].absorb(active[gone_pos], best[0])
        index_story(keep_pos)
        work.append(keep_pos)
        merged += 1
    return merged


def rebuild(conn: sqlite3.Connection, now: int, params: StoryParams = StoryParams()) -> ClusterResult:
    """묶음을 모두 지우고 처음부터 다시 묶는다. 기준값을 바꾼 뒤에 쓴다.
    묶음 번호가 처음부터 다시 매겨지므로 옛 묶음 번호로 남긴 이슈 판정 기록과 AI 요약도 지운다."""
    with conn:
        conn.execute("UPDATE articles SET story_id = NULL, story_sim = NULL")
        conn.execute("DELETE FROM trend_snapshots")
        conn.execute("DELETE FROM story_labels")
        conn.execute("DELETE FROM briefings")
        conn.execute("DELETE FROM stories")
    return cluster_pending(conn, now, params)


def refresh_after_prune(conn: sqlite3.Connection) -> int:
    """오래된 기사를 지운 뒤, 기사가 남지 않은 묶음을 지우고 일부만 남은 묶음의 숫자를 다시 센다.
    호출하는 쪽이 트랜잭션을 연다."""
    deleted = conn.execute(
        "DELETE FROM stories WHERE NOT EXISTS (SELECT 1 FROM articles a WHERE a.story_id = stories.id)"
    ).rowcount
    conn.execute("DELETE FROM trend_snapshots WHERE story_id NOT IN (SELECT id FROM stories)")
    conn.execute("DELETE FROM story_labels WHERE story_id NOT IN (SELECT id FROM stories)")
    conn.execute(
        """UPDATE stories SET
               article_count = (SELECT COUNT(*) FROM articles a WHERE a.story_id = stories.id),
               outlet_count = (SELECT COUNT(DISTINCT outlet) FROM articles a WHERE a.story_id = stories.id),
               first_at = (SELECT MIN(published_at) FROM articles a WHERE a.story_id = stories.id)
           WHERE article_count != (SELECT COUNT(*) FROM articles a WHERE a.story_id = stories.id)"""
    )
    return deleted
