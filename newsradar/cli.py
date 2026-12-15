"""명령줄: news-radar collect | run | status | recent | prune"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import time
from dataclasses import replace

from .collector import Collector, CollectResult
from .config import Config, ConfigError, load_config
from .db import connect, sync_feeds
from .fetcher import Fetcher
from .report import recent_articles, status_report
from .retention import prune
from .timeparse import fmt_kst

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


def cmd_run(args: argparse.Namespace) -> int:
    config, conn = _open(args)
    fetcher = Fetcher(config.settings)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    collector = Collector(conn, config, fetcher)
    log.info("수집 시작: 피드 %d개, DB %s", len(collector.enabled_ids()), config.settings.db_path)
    next_prune = 0.0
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
            except Exception:  # DB 잠금 같은 일시 오류로 수집 루프 전체가 죽지 않게 한다
                log.exception("수집 중 오류. 잠시 뒤 다시 시도합니다")
                stop.wait(30)
                continue
            wake = collector.next_wakeup()
            delay = 30.0 if wake is None else min(max(wake - time.time(), 1.0), 60.0)
            stop.wait(delay)
    except KeyboardInterrupt:
        pass
    finally:
        log.info("수집 종료")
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
