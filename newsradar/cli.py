"""명령줄: news-radar collect | run | status | recent | prune | cluster | stories | story | trends | issues
| summarize | serve | site"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from pathlib import Path
from dataclasses import replace

from .collector import Collector, CollectResult
from .config import Config, ConfigError, load_config
from .db import connect, sync_feeds
from .fetcher import Fetcher
from .report import issues_report, recent_articles, status_report, stories_report, story_detail, trends_report
from .retention import prune
from .stories import StoryParams, cluster_pending, rebuild
from .summaries import AIParams, Labeler, Summarizer
from .timeparse import KST, fmt_kst
from .trends import IssueWatcher, Trend, TrendParams, compute_trends

log = logging.getLogger("newsradar")


def _describe(r: CollectResult) -> str:
    head = f"{r.feed_id:<10} {r.outcome:<12}"
    if r.outcome == "error":
        return f"{head} {r.error}"
    parts = [f"HTTP {r.http_status}"]
    if r.outcome in ("new", "no_new"):
        parts.append(f"새 기사 {r.new_articles}/{r.item_count}")
        if r.skipped_old:
            parts.append(f"오래된 기사 건너뜀 {r.skipped_old}")
        if r.excluded:
            parts.append(f"제외 경로 {r.excluded}")
        if r.lag_p50_s is not None:
            parts.append(f"지연 p50 {r.lag_p50_s // 60}분")
        if r.gap_suspected:
            parts.append("누락 의심")
    parts.append(f"{r.duration_ms}ms")
    parts.append(f"다음 {fmt_kst(r.next_due_at, '%H:%M:%S')}")
    return f"{head} " + " · ".join(parts)


def _open(args: argparse.Namespace) -> tuple[Config, object]:
    config = load_config(args.config)
    if args.db:
        config = replace(config, settings=replace(config.settings, db_path=args.db))
    conn = connect(config.settings.db_path)
    sync_feeds(conn, config.feeds)
    return config, conn


def cmd_collect(args: argparse.Namespace) -> int:
    config, conn = _open(args)
    fetcher = Fetcher(config.settings)
    try:
        collector = Collector(conn, config, fetcher)
        results = collector.collect(args.feed or None, force=args.all)
        if not results:
            wake = collector.next_wakeup()
            print(f"지금 받을 차례인 피드가 없습니다. 다음 차례 {fmt_kst(wake, '%H:%M:%S')} (전부 받으려면 --all)")
        for r in sorted(results, key=lambda r: r.feed_id):
            print(_describe(r))
        return 1 if results and all(r.outcome == "error" for r in results) else 0
    finally:
        fetcher.close()
        conn.close()


def _story_params(config: Config) -> StoryParams:
    return StoryParams(threshold=config.settings.story_threshold, window_s=config.settings.story_window_s)


def _trend_params(config: Config) -> TrendParams:
    s = config.settings
    return TrendParams(window_s=s.issue_window_s, half_life_s=s.heat_half_life_s,
                       min_outlets=s.issue_min_outlets, share=s.issue_share)


def _minutes(text: str) -> int:
    n = int(text)
    if n < 0:
        raise argparse.ArgumentTypeError("0 이상의 분")
    return n


def _ai_params(config: Config, every_min: int | None = None) -> AIParams:
    s = config.settings
    interval = s.ai_interval_s if every_min is None else every_min * 60
    return AIParams(model=s.ai_model, effort=s.ai_effort, daily_limit=s.ai_daily_limit, interval_s=interval)


def _make_labeler(config: Config, inline: bool = False, every_min: int | None = None) -> Labeler | None:
    try:
        import anthropic  # noqa: F401
    except ImportError:
        log.error("AI 요약에는 anthropic 패키지가 필요합니다: pip install -e \".[ai]\"")
        return None
    return Labeler(Summarizer(_ai_params(config, every_min)), inline=inline)


# 새 기사가 들어와도 묶기는 이 간격보다 자주 하지 않는다 (IDF를 매번 다시 계산하므로)
CLUSTER_EVERY_S = 60
# 이슈 판정을 기록하는 간격
SNAPSHOT_EVERY_S = 300


def _describe_issue(t: Trend) -> str:
    same = "" if t.sources == t.outlets else f", 동시 공개를 하나로 세면 {t.sources}곳"
    return f"새 이슈: [{t.story_id}] {t.title} (언론사 {t.outlets}곳{same}: {', '.join(t.outlet_names)})"


def run_once(conn, config: Config, collector: Collector, labeler: Labeler | None, clock=time.time) -> int:
    """run 루프를 한 바퀴만 돈다: 보존 정리, 모든 피드 수집, 묶기, 판정 기록, AI 요약.
    GitHub Actions처럼 정해진 간격으로 불려 DB를 이어 쓰는 곳에서 쓴다. 모든 피드가 실패하면 1."""
    p = prune(conn, config.settings, int(clock()))
    if p.rolled_days or p.articles_deleted or p.logs_deleted:
        log.info("보존 정리: 집계 %s, 기사 %d건·로그 %d건 삭제",
                 p.rolled_days or "-", p.articles_deleted, p.logs_deleted)
    results = collector.collect(force=True)
    for r in sorted(results, key=lambda r: r.feed_id):
        (log.warning if r.outcome == "error" else log.info)(_describe(r))
    now = int(clock())
    c = cluster_pending(conn, now, _story_params(config))
    if c.assigned:
        log.info("묶기: 기사 %d건 (기존 묶음에 %d건, 새 묶음 %d개, 합치기 %d번)",
                 c.assigned, c.joined, c.new_stories, c.merged)
    watcher = IssueWatcher(_trend_params(config))
    # 지난 실행에서 이미 이슈였던 묶음은 새 이슈로 알리지 않는다. 기록이 없으면(첫 실행) 이번 판정을 기준으로만 삼는다
    if conn.execute("SELECT 1 FROM trend_snapshots LIMIT 1").fetchone() is not None:
        watcher.known = {r[0] for r in conn.execute("SELECT DISTINCT story_id FROM trend_snapshots WHERE is_issue = 1")}
    board, new_issues = watcher.check(conn, now, save=True)
    for t in new_issues:
        log.info(_describe_issue(t))
    if labeler is not None:
        for note in labeler.tick(conn, now, board):
            log.info(note)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # DB 파일 하나만 옮겨도 되게
    return 1 if results and all(r.outcome == "error" for r in results) else 0


def cmd_run(args: argparse.Namespace) -> int:
    config, conn = _open(args)
    fetcher = Fetcher(config.settings)
    if args.once:
        try:
            labeler = (_make_labeler(config, inline=True, every_min=args.ai_every)
                       if args.ai or config.settings.ai_enabled else None)
            return run_once(conn, config, Collector(conn, config, fetcher), labeler)
        finally:
            fetcher.close()
            conn.close()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    collector = Collector(conn, config, fetcher)
    log.info("수집 시작: 피드 %d개, DB %s", len(collector.enabled_ids()), config.settings.db_path)
    params = _story_params(config)
    watcher = IssueWatcher(_trend_params(config))
    labeler = _make_labeler(config, every_min=args.ai_every) if args.ai or config.settings.ai_enabled else None
    if labeler is not None:
        every = f", {labeler.params.interval_s // 60}분마다" if labeler.params.interval_s else ""
        log.info("AI 요약 켬: %s, 하루 최대 %d번%s", labeler.params.model, labeler.params.daily_limit, every)
    next_prune = 0.0
    next_cluster = 0.0
    next_snapshot = 0.0
    pending_cluster = True
    check_issues = False
    try:
        while not stop.is_set():
            if time.time() >= next_prune:
                p = prune(conn, config.settings, int(time.time()))
                if p.rolled_days or p.articles_deleted or p.logs_deleted:
                    log.info("보존 정리: 집계 %s, 기사 %d건·로그 %d건 삭제",
                             p.rolled_days or "-", p.articles_deleted, p.logs_deleted)
                next_prune = time.time() + 3600
            try:
                for r in collector.collect():
                    (log.warning if r.outcome == "error" else log.info)(_describe(r))
                    pending_cluster = pending_cluster or r.new_articles > 0
                if pending_cluster and time.time() >= next_cluster:
                    c = cluster_pending(conn, int(time.time()), params)
                    if c.assigned:
                        log.info("묶기: 기사 %d건 (기존 묶음에 %d건, 새 묶음 %d개, 합치기 %d번)",
                                 c.assigned, c.joined, c.new_stories, c.merged)
                    pending_cluster = False
                    next_cluster = time.time() + CLUSTER_EVERY_S
                    check_issues = True
                # 판정은 묶은 직후마다(최대 1분 간격), 기록은 5분마다와 새 이슈가 생길 때
                board = None
                if check_issues or time.time() >= next_snapshot:
                    save = time.time() >= next_snapshot
                    board, new_issues = watcher.check(conn, int(time.time()), save=save)
                    for t in new_issues:
                        log.info(_describe_issue(t))
                    if save:
                        next_snapshot = time.time() + SNAPSHOT_EVERY_S
                    check_issues = False
                if labeler is not None:  # 판정 직후에는 새 일을 내고, 그 사이에는 끝난 결과만 저장한다
                    for note in labeler.tick(conn, int(time.time()), board):
                        log.info(note)
            except Exception:  # DB 잠금 같은 일시 오류로 수집 루프 전체가 죽지 않게 한다
                log.exception("수집 중 오류. 잠시 뒤 다시 시도합니다")
                stop.wait(30)
                continue
            wake = collector.next_wakeup()
            delay = 30.0 if wake is None else min(max(wake - time.time(), 1.0), 60.0)
            if labeler is not None and labeler.busy:
                delay = min(delay, 5.0)  # AI 결과를 곧 저장하도록 자주 깬다
            stop.wait(delay)
    except KeyboardInterrupt:
        pass
    finally:
        log.info("수집 종료")
        if labeler is not None:
            labeler.close()
        fetcher.close()
        conn.close()
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    print(status_report(conn, int(time.time()), hours=args.hours))
    return 0


def cmd_recent(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    print(recent_articles(conn, limit=args.n, outlet=args.outlet))
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    config, conn = _open(args)
    p = prune(conn, config.settings, int(time.time()), dry_run=args.dry_run)
    verb = "지울 예정" if p.dry_run else "삭제"
    print(f"기준선 {fmt_kst(p.article_cutoff, '%Y-%m-%d %H:%M')} KST 이전")
    print(f"집계한 날짜: {', '.join(p.rolled_days) or '없음'}")
    print(f"기사 {p.articles_deleted}건, 수집 로그 {p.logs_deleted}건 {verb}")
    return 0


def cmd_cluster(args: argparse.Namespace) -> int:
    config, conn = _open(args)
    params = _story_params(config)
    if args.threshold is not None:
        params = replace(params, threshold=args.threshold)
    started = time.monotonic()
    fn = rebuild if args.rebuild else cluster_pending
    c = fn(conn, int(time.time()), params)
    print(f"기사 {c.assigned}건 배정: 기존 묶음에 {c.joined}건, 새 묶음 {c.new_stories}개, 묶음 합치기 {c.merged}번 "
          f"(기준값 {params.threshold}, {time.monotonic() - started:.1f}초)")
    return 0


def cmd_stories(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    print(stories_report(conn, int(time.time()), hours=args.hours, limit=args.n, min_outlets=args.min_outlets))
    return 0


def cmd_story(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    print(story_detail(conn, args.id))
    return 0


def _parse_at(text: str | None) -> int:
    if not text:
        return int(time.time())
    from datetime import datetime

    return int(datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=KST).timestamp())


def cmd_trends(args: argparse.Namespace) -> int:
    config, conn = _open(args)
    board = compute_trends(conn, _parse_at(args.at), _trend_params(config))
    print(trends_report(board, limit=args.n))
    return 0


def cmd_issues(args: argparse.Namespace) -> int:
    _, conn = _open(args)
    print(issues_report(conn, int(time.time()), hours=args.hours))
    return 0


def cmd_summarize(args: argparse.Namespace) -> int:
    """지금(또는 지난 구간을 step 간격으로 따라가며) 이슈를 AI로 요약한다.
    지난 구간을 줄 때는 그 시각에 알던 제목만 보내고 그 시각에 저장한 것으로 남겨, run이 그때 돌았던 것처럼 채운다."""
    config, conn = _open(args)
    labeler = _make_labeler(config, inline=True, every_min=0)  # 지난 시각을 다시 돌릴 때는 AI 주기를 쓰지 않는다
    if labeler is None:
        return 2
    params = _trend_params(config)
    start = _parse_at(args.start) if args.start else _parse_at(None)
    end = _parse_at(args.end) if args.end else start
    if end < start:
        print("오류: --to가 --from보다 이릅니다", file=sys.stderr)
        return 2
    if args.step < 1:
        print("오류: --step은 1분 이상이어야 합니다", file=sys.stderr)
        return 2
    t = start
    while t <= end:
        for note in labeler.tick(conn, t, compute_trends(conn, t, params)):
            print(f"{fmt_kst(t, '%H:%M')} {note}")
        if labeler.disabled:
            print(f"오류: {labeler.disabled}", file=sys.stderr)
            return 1
        t += args.step * 60
    return 0


def cmd_site(args: argparse.Namespace) -> int:
    from .site import export_site, publish_site

    config, conn = _open(args)
    try:
        ai_every = config.settings.ai_interval_s if args.ai_every is None else args.ai_every * 60
        make = publish_site if args.swap else export_site
        info = make(conn, Path(args.out), _parse_at(args.at), _trend_params(config), args.cadence * 60, ai_every,
                    live=args.live)
    finally:
        conn.close()
    print(f"정적 사이트 {args.out}: {fmt_kst(info['generated_at'], '%m-%d %H:%M')} 기준, "
          f"묶음 {info['stories']}개, 데이터 {info['bytes'] / 1024:.0f}KB")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .web import serve

    config, conn = _open(args)  # 스키마를 최신으로 맞춘 뒤 닫고, 서버는 읽기 전용으로 연다
    conn.close()
    serve(config.settings.db_path, args.host, args.port, _trend_params(config))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="news-radar", description="국내 언론사 RSS 수집기")
    parser.add_argument("--config", default="feeds.toml", help="설정 파일 (기본 feeds.toml)")
    parser.add_argument("--db", help="DB 경로 (설정 파일 값 대신)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("collect", help="차례가 된 피드를 한 번 수집")
    p.add_argument("--all", action="store_true", help="차례와 상관없이 켜진 피드 전부")
    p.add_argument("--feed", action="append", help="이 피드만 (여러 번 지정 가능)")
    p.set_defaults(func=cmd_collect)

    p = sub.add_parser("run", help="계속 돌면서 피드마다 정해진 주기로 수집")
    p.add_argument("--ai", action="store_true", help="이슈를 Claude로 요약 (설정의 ai_enabled와 같음)")
    p.add_argument("--once", action="store_true", help="한 바퀴만 돌고 끝냄 (정해진 간격으로 부를 때)")
    p.add_argument("--ai-every", type=_minutes, metavar="분",
                   help="AI 요약 주기(분). 마지막 호출 뒤 이만큼 지나야 다시 부른다 (설정의 ai_interval_s보다 우선)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("status", help="피드별 수집 상태")
    p.add_argument("--hours", type=int, default=24)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("recent", help="최근 기사")
    p.add_argument("-n", type=int, default=20)
    p.add_argument("--outlet")
    p.set_defaults(func=cmd_recent)

    p = sub.add_parser("prune", help="지난 날짜 집계 후 오래된 기사 삭제")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_prune)

    p = sub.add_parser("cluster", help="묶음이 없는 기사를 같은 사건끼리 묶기 (run은 스스로 함)")
    p.add_argument("--rebuild", action="store_true", help="묶음을 모두 지우고 처음부터 다시")
    p.add_argument("--threshold", type=float, help="이번만 쓸 유사도 기준값")
    p.set_defaults(func=cmd_cluster)

    p = sub.add_parser("stories", help="여러 언론사가 다룬 기사 묶음")
    p.add_argument("--hours", type=int, default=6)
    p.add_argument("-n", type=int, default=20)
    p.add_argument("--min-outlets", type=int, default=2)
    p.set_defaults(func=cmd_stories)

    p = sub.add_parser("story", help="묶음 하나의 기사 목록")
    p.add_argument("id", type=int)
    p.set_defaults(func=cmd_story)

    p = sub.add_parser("trends", help="지금 뜨는 묶음과 이슈 (화제도 순)")
    p.add_argument("-n", type=int, default=10)
    p.add_argument("--at", help='지난 시점 다시 보기, KST "YYYY-MM-DD HH:MM" (그때 알던 기사만 쓴다)')
    p.set_defaults(func=cmd_trends)

    p = sub.add_parser("issues", help="이슈 이력 (run이 남긴 판정 기록)")
    p.add_argument("--hours", type=int, default=24)
    p.set_defaults(func=cmd_issues)

    p = sub.add_parser("summarize", help="이슈를 AI로 요약 (run --ai는 스스로 함)")
    p.add_argument("--from", dest="start", help='지난 구간 시작, KST "YYYY-MM-DD HH:MM" (빼면 지금 한 번)')
    p.add_argument("--to", dest="end", help="지난 구간 끝 (빼면 시작과 같음)")
    p.add_argument("--step", type=int, default=5, help="지난 구간을 따라갈 간격(분), 기본 5")
    p.set_defaults(func=cmd_summarize)

    p = sub.add_parser("serve", help="대시보드 웹 서버 (읽기 전용, run과 함께 돌려도 됨)")
    p.add_argument("--host", default="127.0.0.1", help="기본 127.0.0.1 (밖에서 보려면 0.0.0.0)")
    p.add_argument("--port", type=int, default=8080)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("site", help="공개용 정적 사이트 만들기 (GitHub Pages 데모)")
    p.add_argument("--out", default="_site", help="만들 폴더 (있으면 지우고 새로 만듦)")
    p.add_argument("--at", help='기준 시각, KST "YYYY-MM-DD HH:MM" (빼면 지금)')
    p.add_argument("--cadence", type=int, default=15, help="run --once를 부르는 간격(분), --live면 화면 파일을 다시 만드는 간격. 화면 안내와 끊김 판단에 씀")
    p.add_argument("--ai-every", type=_minutes, metavar="분", help="AI 요약 주기(분). 화면 안내에만 씀")
    p.add_argument("--live", action="store_true",
                   help="상시 서버용 안내: run이 계속 수집하고 이 파일은 --cadence마다 다시 만든다")
    p.add_argument("--swap", action="store_true",
                   help="옆 폴더에 만든 뒤 --out 링크만 바꿔 끼운다 (웹 서버가 바로 내려 주는 폴더에 쓸 때)")
    p.set_defaults(func=cmd_site)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        return args.func(args)
    except (ConfigError, FileNotFoundError, KeyError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
