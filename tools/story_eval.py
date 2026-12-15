"""묶기 품질 평가: 표본 뽑기, 채점, 설정 비교.

    python tools/story_eval.py export data/news.db data/eval.csv
    (eval.csv의 label 칸을 채운다: 2 같은 사건, 1 같은 이슈의 다른 일, 0 무관)
    python tools/story_eval.py score data/eval.csv
    python tools/story_eval.py replay data/news.db data/eval.csv --threshold 0.35

표본은 두 종류다.
  joined     기존 묶음에 들어간 기사와 그 묶음을 연 기사
  near_miss  서로 다른 묶음에 있지만 제목이 꽤 닮은(기사끼리 코사인 0.25 이상) 24시간 안의 쌍

라벨 기준
  2 같은 사건      같은 주체가 같은 자리에서 한 같은 일(발표·사고·발언)과 그 후속 보도
                   예) 탄핵소추단 명단 속보와 (종합), 열차 중단과 운행 재개
  1 같은 이슈      같은 날 같은 사람·같은 행사의 다른 일
                   예) 새 장관의 첫 출근과 같은 날 국무회의, 같은 상의 다른 수상자
  0 무관           주제가 다르거나, 같은 회사·같은 정책이라도 다른 건
                   예) 두 지자체의 비슷한 정책, 한 회사의 서로 다른 수주

replay는 DB 사본을 주어진 설정으로 다시 묶은 뒤, 라벨 붙은 쌍이 같은 묶음에 들어갔는지로
정밀도와 재현율을 계산한다. 표본은 한 설정의 결과에서 뽑았으므로, 설정을 고른 뒤에는
그 설정에서 새 표본을 뽑아 다시 확인해야 한다(--exclude로 이미 본 쌍을 뺀다).

ai_allowed가 꺼진 언론사(연합뉴스 등)의 기사는 표본에서 뺀다. 표시를 AI에게 맡길 수도 있어서다.
실제 제목이 들어간 CSV는 저장소에 올리지 않는다(data/는 .gitignore).
"""

from __future__ import annotations

import argparse
import csv
import math
import random
import sqlite3
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from newsradar.db import connect  # noqa: E402
from newsradar.stories import StoryParams, build_idf, cosine, rebuild  # noqa: E402
from newsradar.textnorm import title_features  # noqa: E402

FIELDS = ["pair", "kind", "sim", "gap_min", "id_a", "outlet_a", "title_a", "id_b", "outlet_b", "title_b", "label"]
BANDS = [(0.25, 0.30), (0.30, 0.35), (0.35, 0.40), (0.40, 0.50), (0.50, 0.70), (0.70, 1.01)]


def _articles(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT a.id, a.outlet, a.title, a.published_at, a.story_id, a.story_sim
           FROM articles a JOIN feeds f ON f.id = a.first_feed_id
           WHERE f.ai_allowed = 1 AND a.story_id IS NOT NULL ORDER BY a.id"""
    ).fetchall()


def _labeled(path: Path) -> list[dict]:
    return [r for r in csv.DictReader(path.open(encoding="utf-8")) if r["label"].strip() in ("0", "1", "2")]


def export(db: Path, out: Path, n_joined: int, n_near: int, seed: int, exclude: Path | None) -> None:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = _articles(conn)
    by_id = {r["id"]: r for r in rows}
    seen = set()
    if exclude:
        for r in csv.DictReader(exclude.open(encoding="utf-8")):
            seen.add(frozenset((int(r["id_a"]), int(r["id_b"]))))
    founders = {r["story_id"]: r for r in rows if r["story_sim"] is None}
    rng = random.Random(seed)

    # 실행마다 같은 표본이 나오도록 정렬한 뒤 뽑는다 (집합·사전 순서는 문자열 해시에 따라 바뀐다)
    joined = [r for r in rows if r["story_sim"] is not None and r["story_id"] in founders
              and frozenset((r["id"], founders[r["story_id"]]["id"])) not in seen]
    joined = rng.sample(joined, min(n_joined, len(joined)))
    pairs = [("joined", r["story_sim"], founders[r["story_id"]], r) for r in joined]

    # 서로 다른 묶음 사이에서 닮은 쌍 찾기 (2-gram 역색인으로 후보를 줄인다)
    idf = build_idf(conn)
    vecs = {r["id"]: idf.vector(title_features(r["title"])) for r in rows}
    index: dict[str, list[int]] = defaultdict(list)
    for aid, vec in vecs.items():
        for f in vec:
            if idf.selective(f):
                index[f].append(aid)
    per_band: dict[int, list] = defaultdict(list)
    for aid, vec in vecs.items():
        a = by_id[aid]
        for bid in sorted({b for f in vec if idf.selective(f) for b in index[f] if b > aid}):
            b = by_id[bid]
            if a["story_id"] == b["story_id"] or abs(a["published_at"] - b["published_at"]) > 86400:
                continue
            if frozenset((aid, bid)) in seen:
                continue
            sim = cosine(vec, vecs[bid])
            band = next((i for i, (lo, hi) in enumerate(BANDS) if lo <= sim < hi), None)
            if band is not None:
                per_band[band].append((sim, aid, bid))
    # 유사도 구간마다 고르게 뽑는다
    quota = max(1, n_near // max(1, len(per_band)))
    for band in sorted(per_band):
        group = sorted(per_band[band], key=lambda x: (x[1], x[2]))
        for sim, aid, bid in rng.sample(group, min(quota, len(group))):
            pairs.append(("near_miss", sim, by_id[aid], by_id[bid]))

    rng.shuffle(pairs)  # 표시할 때 종류와 유사도를 짐작하지 않도록 섞는다
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for i, (kind, sim, a, b) in enumerate(pairs, 1):
            w.writerow({
                "pair": i, "kind": kind, "sim": f"{sim:.3f}",
                "gap_min": round(abs(a["published_at"] - b["published_at"]) / 60),
                "id_a": a["id"], "outlet_a": a["outlet"], "title_a": a["title"],
                "id_b": b["id"], "outlet_b": b["outlet"], "title_b": b["title"], "label": "",
            })
    n_near_pairs = len(pairs) - len(joined)
    print(f"{out}: joined {len(joined)}쌍, near_miss {n_near_pairs}쌍, 기사 {len(rows)}건")


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def _rate(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{k / n:>4.0%} ({lo:.0%}~{hi:.0%})"


def score(path: Path) -> str:
    rows = _labeled(path)
    lines = ["종류       유사도        쌍   같은 사건(2)       같은 이슈 이상(1~2)"]
    for kind in ("joined", "near_miss"):
        group = [r for r in rows if r["kind"] == kind]
        if not group:
            continue
        for name, lo, hi in [("전체", 0, 2)] + [(f"{lo:.2f}~{min(hi, 1):.2f}", lo, hi) for lo, hi in BANDS]:
            band = [r for r in group if lo <= float(r["sim"]) < hi]
            if not band:
                continue
            strict = sum(r["label"] == "2" for r in band)
            loose = sum(r["label"] in ("1", "2") for r in band)
            lines.append(f"{kind if name == '전체' else '':<10} {name:<11} {len(band):>4}   "
                         f"{_rate(strict, len(band)):<17}  {_rate(loose, len(band))}")
    return "\n".join(lines)


def replay(db: Path, path: Path, params: StoryParams) -> str:
    """DB 사본을 다시 묶고, 라벨 붙은 쌍이 같은 묶음에 들어갔는지 센다."""
    rows = _labeled(path)
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "replay.db"
        src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        dst = sqlite3.connect(copy)
        src.backup(dst)
        src.close()
        dst.close()
        conn = connect(copy)
        started = time.perf_counter()
        result = rebuild(conn, int(time.time()), params)
        took = time.perf_counter() - started
        story = dict(conn.execute("SELECT id, story_id FROM articles"))
        multi, biggest = conn.execute(
            "SELECT COUNT(*), MAX(article_count) FROM stories WHERE outlet_count >= 2").fetchone()
        conn.close()
    same = [r for r in rows if story[int(r["id_a"])] == story[int(r["id_b"])]]
    apart = [r for r in rows if story[int(r["id_a"])] != story[int(r["id_b"])]]

    def count(group: list[dict], labels: str) -> int:
        return sum(r["label"] in labels for r in group)

    lines = [
        f"{params}  ({took:.1f}초)",
        f"  묶음 {result.new_stories}개, 기존 묶음에 들어간 기사 {result.joined}건, 합친 횟수 {result.merged}, "
        f"2곳 이상 묶음 {multi}개, 가장 큰 묶음 {biggest}건",
        f"  같은 묶음에 든 라벨 쌍 {len(same)}: 같은 사건 {count(same, '2')}, 같은 이슈 {count(same, '1')}, "
        f"무관 {count(same, '0')}",
        f"  떨어진 라벨 쌍 {len(apart)}: 같은 사건 {count(apart, '2')}, 같은 이슈 {count(apart, '1')}, "
        f"무관 {count(apart, '0')}",
    ]
    if same:
        lines.append(f"  정밀도  엄격 {count(same, '2') / len(same):.0%}  느슨 {count(same, '12') / len(same):.0%}")
    strict_total = count(rows, "2")
    if strict_total:
        lines.append(f"  재현율(같은 사건 쌍 중 같은 묶음) {count(same, '2') / strict_total:.0%}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="라벨을 붙일 표본 CSV 만들기")
    e.add_argument("db", type=Path)
    e.add_argument("out", type=Path)
    e.add_argument("--joined", type=int, default=80)
    e.add_argument("--near", type=int, default=80)
    e.add_argument("--seed", type=int, default=7)
    e.add_argument("--exclude", type=Path, help="이미 라벨을 붙인 CSV (같은 쌍은 다시 뽑지 않는다)")
    s = sub.add_parser("score", help="라벨 붙은 CSV 채점")
    s.add_argument("csv", type=Path)
    r = sub.add_parser("replay", help="설정을 바꿔 다시 묶고 라벨 쌍으로 비교")
    r.add_argument("db", type=Path)
    r.add_argument("csv", type=Path)
    r.add_argument("--threshold", type=float, default=StoryParams.threshold)
    r.add_argument("--no-merge", action="store_true")
    args = p.parse_args(argv)
    if args.cmd == "export":
        export(args.db, args.out, args.joined, args.near, args.seed, args.exclude)
    elif args.cmd == "score":
        print(score(args.csv))
    else:
        print(replay(args.db, args.csv, StoryParams(threshold=args.threshold, merge=not args.no_merge)))


if __name__ == "__main__":
    main()
