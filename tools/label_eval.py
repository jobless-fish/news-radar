"""AI 이름·요약 평가: 평가 세트 뽑기, 모델별 실행, 자동 검사와 사람 채점 집계.

    python tools/label_eval.py export data/news.db data/label_eval.json \
        --from "2026-12-15 10:41" --to "2026-12-15 13:24"
    python tools/label_eval.py run data/label_eval.json data/label_haiku.jsonl --model claude-haiku-5-5
    python tools/label_eval.py run data/label_eval.json data/label_opus.jsonl --model claude-opus-5-5
    python tools/label_eval.py sheet data/label_eval.json data/label_review.csv \
        data/label_haiku.jsonl data/label_opus.jsonl
    (label_review.csv의 채점 칸을 채운다)
    python tools/label_eval.py report data/label_eval.json data/label_haiku.jsonl data/label_opus.jsonl \\
        --review data/label_review.csv

평가 세트는 구간을 1분 간격으로 따라가며 이슈로 판정된 묶음마다 만든다.
  first   처음 이슈로 판정된 시각에 알던 제목 (run이 처음 요약할 때와 같은 입력)
  spread  구간 끝에 알던 제목. 처음보다 3건 이상 늘었을 때만 (다시 요약할 때와 같은 입력)
제목 고르기는 run과 같은 select_headlines를 쓴다: ai_allowed가 꺼진 언론사와 사진 기사 제목은 빠진다.

run은 실제 API를 부르므로 돈이 든다. 시작 전에 건수와 어림 비용을 보여 준다.
거절(refusal)은 대체 모델로 다시 묻지 않고 그대로 기록한다. 모델끼리 같은 조건으로 비교하려는 것이다.

자동 검사(report)
  name_len     이름이 20자를 넘음          summary_len  요약이 100자를 넘음
  prefix       이름에 [속보] 같은 머리말    new_number   제목에 없는 숫자가 이름·요약·강조점에 나옴
사람 채점(sheet → report --review). 칸마다 1(맞음)이나 0(틀림), 해당 없으면 비운다.
  name_ok      이름이 이 묶음의 사건을 가리킨다
  faithful     요약에 제목에 없는 사실(원인·수치·인물·결과·평가)이 없다
  angle_ok     강조점을 썼다면 제목들에서 실제로 보이는 차이다 (안 썼으면 비운다)

실제 제목이 담긴 파일(평가 세트, 실행 결과, 채점표)은 저장소에 올리지 않는다(data/는 .gitignore).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from newsradar.summaries import MODEL_NAMES, AIParams, Headline, Summarizer, select_headlines  # noqa: E402
from newsradar.timeparse import KST, fmt_kst  # noqa: E402
from newsradar.trends import TrendParams, compute_trends  # noqa: E402

# 1백만 토큰당 달러 (입력, 출력). Haiku 5.5는 프롬프트 10만 토큰 이하 가격
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0)}
REGROW = 3
REVIEW_COLS = ("name_ok", "faithful", "angle_ok")


def _ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _parse_at(text: str) -> int:
    return int(datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=KST).timestamp())


def _case(story_id: int, variant: str, at: int, headlines: list[Headline]) -> dict:
    return {"case_id": f"s{story_id}-{variant}", "story_id": story_id, "variant": variant, "basis_at": at,
            "titles": [{"article_id": h.article_id, "outlet": h.outlet, "title": h.title, "t": h.t}
                       for h in headlines]}


def cmd_export(args: argparse.Namespace) -> None:
    conn = _ro(args.db)
    start, end = _parse_at(args.start), _parse_at(args.end)
    params, ai = TrendParams(), AIParams()
    first: dict[int, int] = {}
    for now in range(start, end + 1, 60):
        for t in compute_trends(conn, now, params).issues:
            first.setdefault(t.story_id, now)
    cases = []
    for sid, at in sorted(first.items(), key=lambda kv: (kv[1], kv[0])):
        early = select_headlines(conn, sid, at, ai.max_titles)
        if len(early) < ai.min_titles:
            print(f"  [{sid}] 보낼 수 있는 제목이 {len(early)}건이라 뺌")
            continue
        cases.append(_case(sid, "first", at, early))
        late = select_headlines(conn, sid, end, ai.max_titles)
        if len(late) - len(early) >= REGROW:
            cases.append(_case(sid, "spread", end, late))
    out = {"source": args.db.name, "from": start, "to": end, "max_titles": ai.max_titles, "cases": cases}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    n_first = sum(c["variant"] == "first" for c in cases)
    print(f"이슈 {len(first)}개 → 평가 사례 {len(cases)}개 "
          f"(first {n_first}, spread {len(cases) - n_first}) → {args.out}")


def _headlines(case: dict) -> list[Headline]:
    return [Headline(x["article_id"], x["outlet"], x["title"], x["t"]) for x in case["titles"]]


def _cost(model: str, tokens_in: int, tokens_out: int) -> float | None:
    if model not in PRICES:
        return None
    p_in, p_out = PRICES[model]
    return (tokens_in * p_in + tokens_out * p_out) / 1e6


def cmd_run(args: argparse.Namespace) -> None:
    cases = json.loads(args.cases.read_text(encoding="utf-8"))["cases"][: args.limit]
    done = set()
    if args.out.exists():  # 끊긴 실행은 이어서 한다
        done = {json.loads(line)["case_id"] for line in args.out.read_text(encoding="utf-8").splitlines() if line}
    todo = [c for c in cases if c["case_id"] not in done]
    rough = _cost(args.model, 900 * len(todo), 600 * len(todo))  # 사례당 입력 약 900, 출력(사고 포함) 약 600 토큰
    print(f"{args.model}, effort {args.effort}: {len(todo)}건 실행 (이미 한 것 {len(done)}건)"
          + (f", 어림 비용 ${rough:.3f}" if rough is not None else ""))
    if not todo:
        return
    summarizer = Summarizer(AIParams(model=args.model, effort=args.effort, timeout_s=120))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a", encoding="utf-8") as f:
        for c in todo:
            res = summarizer.label(_headlines(c))
            row = {"case_id": c["case_id"], "model": args.model, "effort": args.effort, "status": res.status,
                   "data": res.data, "error": res.error, "input_tokens": res.input_tokens,
                   "output_tokens": res.output_tokens, "latency_ms": res.latency_ms, "request_id": res.request_id,
                   "ran_at": int(time.time())}
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            shown = res.data["name"] if res.data else res.error
            print(f"  {c['case_id']:<14} {res.status:<7} {res.latency_ms or 0:>6}ms  {shown}")
            if res.fatal:
                sys.exit(f"오류: {res.error}")


# ---------- 자동 검사 ----------

_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def _numbers(text: str) -> set[str]:
    return {m.replace(",", "") for m in _NUM.findall(text)}


def auto_checks(case: dict, data: dict) -> dict[str, bool]:
    titles = " ".join(x["title"] for x in case["titles"])
    said = " ".join((data["name"], data["summary"], data.get("angle", "")))
    return {
        "name_len": len(data["name"]) > 20,
        "summary_len": len(data["summary"]) > 100,
        "prefix": bool(re.search(r"\[|속보|단독|종합", data["name"])),
        "new_number": bool(_numbers(said) - _numbers(titles)),
    }


def _load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _pct(n: int, d: int) -> str:
    return f"{n}/{d} ({n / d:.0%})" if d else "-"


def cmd_sheet(args: argparse.Namespace) -> None:
    """사람 채점표. 모델 이름은 가려 순서를 섞지 않고 A, B…로만 적는다(결과 파일 순서)."""
    cases = {c["case_id"]: c for c in json.loads(args.cases.read_text(encoding="utf-8"))["cases"]}
    runs = [{r["case_id"]: r for r in _load(p)} for p in args.results]
    with args.out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["case_id", "system", "titles", "name", "summary", "angle", "mixed", "auto_flags", *REVIEW_COLS,
                    "note"])
        for cid, case in cases.items():
            titles = "\n".join(f"{fmt_kst(x['t'], '%H:%M')} {x['outlet']} | {x['title']}" for x in case["titles"])
            for i, run in enumerate(runs):
                r = run.get(cid)
                if r is None:
                    continue
                d = r["data"] or {}
                flags = ",".join(k for k, v in auto_checks(case, d).items() if v) if d else r["status"]
                w.writerow([cid, chr(65 + i), titles, d.get("name", ""), d.get("summary", ""), d.get("angle", ""),
                            d.get("mixed", ""), flags, "", "", "", ""])
    print(f"채점표 → {args.out} (system A..: {', '.join(p.name for p in args.results)})")


def cmd_report(args: argparse.Namespace) -> None:
    cases = {c["case_id"]: c for c in json.loads(args.cases.read_text(encoding="utf-8"))["cases"]}
    review: dict[tuple[str, str], dict] = {}
    if args.review:
        with args.review.open(encoding="utf-8-sig") as f:
            review = {(r["case_id"], r["system"]): r for r in csv.DictReader(f)}
    for i, path in enumerate(args.results):
        rows = [r for r in _load(path) if r["case_id"] in cases]
        if not rows:
            continue
        model = rows[0]["model"]
        ok = [r for r in rows if r["status"] == "ok"]
        print(f"\n[{chr(65 + i)}] {MODEL_NAMES.get(model, model)} (effort {rows[0]['effort']}) · {path.name}")
        print(f"  성공 {_pct(len(ok), len(rows))}, 거절 {sum(r['status'] == 'refused' for r in rows)}, "
              f"오류 {sum(r['status'] == 'error' for r in rows)}")
        flags = [auto_checks(cases[r["case_id"]], r["data"]) for r in ok]
        for k in ("name_len", "summary_len", "prefix", "new_number"):
            print(f"  자동 검사 {k:<12} {_pct(sum(f[k] for f in flags), len(ok))}")
        print(f"  강조점을 씀 {_pct(sum(bool(r['data']['angle']) for r in ok), len(ok))}, "
              f"섞임 표시 {_pct(sum(r['data']['mixed'] for r in ok), len(ok))}")
        lat = sorted(r["latency_ms"] for r in rows if r["latency_ms"] is not None)
        tin = sum(r["input_tokens"] or 0 for r in rows)
        tout = sum(r["output_tokens"] or 0 for r in rows)
        cost = _cost(model, tin, tout)
        if lat:
            p90 = lat[min(len(lat) - 1, int(0.9 * len(lat)))]
            print(f"  응답 시간 중앙값 {statistics.median(lat) / 1000:.1f}초, 90% {p90 / 1000:.1f}초")
        print(f"  토큰 입력 {tin:,} · 출력 {tout:,} (건당 출력 {tout / len(rows):.0f})"
              + (f" · 비용 ${cost:.4f}, 1,000건이면 ${cost / len(rows) * 1000:.2f}" if cost is not None else ""))
        graded = [review[(r["case_id"], chr(65 + i))] for r in ok if (r["case_id"], chr(65 + i)) in review]
        for col in REVIEW_COLS:
            marks = [g[col].strip() for g in graded if g[col].strip() in {"0", "1"}]
            if marks:
                print(f"  사람 채점 {col:<9} {_pct(marks.count('1'), len(marks))}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("export", help="DB 구간에서 평가 세트 뽑기 (DB는 읽기만 한다)")
    p.add_argument("db", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--from", dest="start", required=True, help='KST "YYYY-MM-DD HH:MM"')
    p.add_argument("--to", dest="end", required=True)
    p.set_defaults(func=cmd_export)
    p = sub.add_parser("run", help="모델 하나로 평가 세트 실행 (API 비용이 든다)")
    p.add_argument("cases", type=Path)
    p.add_argument("out", type=Path, help="결과 JSONL. 이미 있으면 빠진 사례만 이어서 한다")
    p.add_argument("--model", default="claude-haiku-5-5")
    p.add_argument("--effort", default="low", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--limit", type=int, default=None, help="앞에서 몇 건만 (시험용)")
    p.set_defaults(func=cmd_run)
    p = sub.add_parser("sheet", help="사람 채점표 CSV 만들기")
    p.add_argument("cases", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("results", type=Path, nargs="+")
    p.set_defaults(func=cmd_sheet)
    p = sub.add_parser("report", help="자동 검사, 비용, 응답 시간, 사람 채점 집계")
    p.add_argument("cases", type=Path)
    p.add_argument("results", type=Path, nargs="+")
    p.add_argument("--review", type=Path, help="채운 채점표 CSV")
    p.set_defaults(func=cmd_report)
    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
