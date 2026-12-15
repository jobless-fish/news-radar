"""AI 요약 평가 도구. 실제 API 없이 평가 세트 뽑기부터 채점 집계까지 이어지는지 본다."""

import csv
import json
import sys
from pathlib import Path

from test_summaries import BLOCKED, NOW, OUTLETS, FakeClient, article, feed, issue_story, reply

from newsradar import summaries
from newsradar.db import connect

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import label_eval  # noqa: E402


def test_auto_checks():
    case = {"titles": [{"title": "버스 3대 추돌, 1,200명 출근길 불편"}]}
    clean = {"name": "버스 추돌", "summary": "버스 3대가 추돌해 1200명이 불편을 겪었다.", "angle": ""}
    assert not any(label_eval.auto_checks(case, clean).values())
    bad = {"name": "[속보] 버스 3대 추돌 사고로 출근길 대혼잡 발생", "summary": "부상자 5명이 나왔다." * 12,
           "angle": ""}
    assert label_eval.auto_checks(case, bad) == {"name_len": True, "summary_len": True, "prefix": True,
                                                 "new_number": True}


def test_export_run_sheet_report(tmp_path, monkeypatch, capsys):
    db = tmp_path / "e.db"
    conn = connect(db)
    with conn:
        for i, o in enumerate(OUTLETS):
            feed(conn, f"f{i}", o)
        feed(conn, "blocked", BLOCKED, ai_allowed=0)
        s = issue_story(conn, n_outlets=3)
        article(conn, s, BLOCKED, NOW - 1000, "막힌 제목")
        for o in OUTLETS[3:7]:
            article(conn, s, o, NOW - 300, f"한강 다리 통제 {o} 후속")
    conn.close()
    cases = tmp_path / "cases.json"
    label_eval.main(["export", str(db), str(cases), "--from", "2026-12-15 10:30", "--to", "2026-12-15 10:59"])
    data = json.loads(cases.read_text(encoding="utf-8"))
    assert [c["case_id"] for c in data["cases"]] == [f"s{s}-first", f"s{s}-spread"]
    assert BLOCKED not in cases.read_text(encoding="utf-8")

    client = FakeClient(label=lambda req: reply({"name": "한강 다리 통제", "summary": "다리 2곳이 통제됐다.",
                                                 "angle": "", "mixed": False}))
    monkeypatch.setattr(summaries.Summarizer, "client", property(lambda self: client))
    out = tmp_path / "haiku.jsonl"
    label_eval.main(["run", str(cases), str(out), "--limit", "1"])
    label_eval.main(["run", str(cases), str(out)])  # 이어서 나머지만
    assert len(client.requests) == 2 and len(out.read_text().splitlines()) == 2

    sheet = tmp_path / "review.csv"
    label_eval.main(["sheet", str(cases), str(sheet), str(out)])
    with sheet.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert [r["auto_flags"] for r in rows] == ["new_number", "new_number"]  # '2곳'은 제목에 없는 숫자
    rows[0].update(name_ok="1", faithful="0")
    rows[1].update(name_ok="1", faithful="1")
    with sheet.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    capsys.readouterr()
    label_eval.main(["report", str(cases), str(out), "--review", str(sheet)])
    report = capsys.readouterr().out
    assert "성공 2/2 (100%)" in report
    assert "new_number   2/2 (100%)" in report
    assert "사람 채점 faithful  1/2 (50%)" in report
    assert "비용 $0.0001" in report
