from conftest import FEED_A, FEED_B, T0, items, rfc822, rss

from newsradar.config import Feed
from newsradar.db import sync_feeds

URL_A = FEED_A.url
URL_B = FEED_B.url


def test_first_collect_is_backfill(make_rig):
    rig = make_rig()
    rig.server.set(URL_A, rss(items(20, T0 - 60)), etag='"v1"')
    [r] = rig.collector.collect(force=True)
    assert (r.outcome, r.new_articles, r.new_in_feed, r.item_count) == ("new", 20, 20, 20)
    assert not r.gap_suspected and r.lag_p50_s is None
    rows = rig.rows("SELECT backfill, time_flag, outlet FROM articles")
    assert len(rows) == 20 and all(row["backfill"] == 1 and row["time_flag"] == "ok" for row in rows)
    feed = rig.rows("SELECT * FROM feeds WHERE id = 'a'")[0]
    assert feed["etag"] == '"v1"' and feed["rate_per_h"] > 0 and feed["next_due_at"] > T0


def test_not_modified_then_unchanged_then_new(make_rig):
    rig = make_rig()
    body = rss(items(20, T0 - 60))
    rig.server.set(URL_A, body, etag='"v1"')
    rig.collector.collect(force=True)

    rig.clock.advance(600)
    [r] = rig.collector.collect(force=True)
    assert r.outcome == "not_modified" and r.http_status == 304
    assert rig.server.requests[-1].headers["if-none-match"] == '"v1"'

    # ETag가 같아도 200과 같은 본문을 주는 서버
    rig.server.set(URL_A, body, etag='"v1"', honor_conditional=False)
    rig.clock.advance(600)
    [r] = rig.collector.collect(force=True)
    assert r.outcome == "unchanged" and r.http_status == 200

    # 새 기사 2건이 위에 붙음
    newer = items(2, rig.clock.t - 30, offset=100) + items(20, T0 - 60)
    rig.server.set(URL_A, rss(newer), etag='"v2"')
    rig.clock.advance(600)
    [r] = rig.collector.collect(force=True)
    assert (r.outcome, r.new_articles, r.new_in_feed) == ("new", 2, 2)
    assert r.lag_p50_s is not None and 600 <= r.lag_p50_s <= 700
    fresh = rig.rows("SELECT backfill FROM articles WHERE url LIKE '%/100' OR url LIKE '%/101'")
    assert [f["backfill"] for f in fresh] == [0, 0]
    outcomes = [row["outcome"] for row in rig.rows("SELECT outcome FROM fetch_log ORDER BY id")]
    assert outcomes == ["new", "not_modified", "unchanged", "new"]


def test_title_revision_keeps_first_title(make_rig):
    rig = make_rig()
    link = "https://news.example.com/article/7"
    rig.server.set(URL_A, rss([("[속보] 회의 결렬", link, rfc822(T0 - 60))]))
    rig.collector.collect(force=True)
    rig.server.set(URL_A, rss([("노사 협상 결렬, 내일 파업 예고", link, rfc822(T0 - 60))]))
    rig.clock.advance(300)
    [r] = rig.collector.collect(force=True)
    assert r.new_articles == 0 and r.outcome == "no_new"
    [row] = rig.rows("SELECT title, title_first, title_changes FROM articles")
    assert tuple(row) == ("노사 협상 결렬, 내일 파업 예고", "[속보] 회의 결렬", 1)


def test_same_article_in_two_feeds_is_stored_once(make_rig):
    rig = make_rig(feeds=(FEED_A, FEED_B))
    rig.server.set(URL_A, rss([("기사", "https://news.example.com/article/1?utm_source=rss", rfc822(T0))]))
    rig.server.set(URL_B, rss([("기사", "http://m.news.example.com/article/1/", rfc822(T0))]))
    results = {r.feed_id: r for r in rig.collector.collect(force=True)}
    assert results["a"].new_in_feed == 1 and results["b"].new_in_feed == 1
    assert results["a"].new_articles + results["b"].new_articles == 1
    assert rig.rows("SELECT COUNT(*) AS n FROM articles")[0]["n"] == 1
    assert {row["feed_id"] for row in rig.rows("SELECT feed_id FROM article_feeds")} == {"a", "b"}


def test_duplicate_links_inside_one_feed(make_rig):
    rig = make_rig()
    rig.server.set(URL_A, rss([("기사", "https://news.example.com/x", rfc822(T0))] * 3))
    [r] = rig.collector.collect(force=True)
    assert (r.item_count, r.new_articles) == (1, 1)


def test_gap_suspected_when_everything_is_new(make_rig):
    rig = make_rig()
    rig.server.set(URL_A, rss(items(12, T0 - 60)))
    rig.collector.collect(force=True)
    rig.clock.advance(3600)
    rig.server.set(URL_A, rss(items(12, rig.clock.t - 60, offset=500)))
    [r] = rig.collector.collect(force=True)
    assert r.gap_suspected and r.interval_s == rig.config.settings.min_interval_s
    assert rig.rows("SELECT gap_suspected FROM fetch_log ORDER BY id DESC LIMIT 1")[0][0] == 1


def test_old_items_are_not_admitted(make_rig):
    rig = make_rig(retain_days=7)
    old = [("2주 전 기사", "https://news.example.com/old", rfc822(T0 - 14 * 86400))]
    rig.server.set(URL_A, rss(items(3, T0) + old))
    [r] = rig.collector.collect(force=True)
    assert (r.new_articles, r.skipped_old, r.item_count) == (3, 1, 4)


def test_excluded_paths(make_rig):
    feed = Feed(id="c", outlet="다라일보", url="https://feeds.example.com/c.xml", exclude_paths=("/jp/",))
    rig = make_rig(feeds=(feed,))
    rig.server.set(feed.url, rss([
        ("한국어 기사", "https://news.example.com/politics/1", rfc822(T0)),
        ("日本語の記事", "https://news.example.com/jp/economy-jp/2", rfc822(T0)),
    ]))
    [r] = rig.collector.collect(force=True)
    assert (r.new_articles, r.excluded, r.item_count) == (1, 1, 2)
    assert [row["title"] for row in rig.rows("SELECT title FROM articles")] == ["한국어 기사"]


def test_time_quality_flags(make_rig):
    rig = make_rig()
    rig.server.set(URL_A, rss([
        ("날짜 없음", "https://news.example.com/1", None),
        ("미래", "https://news.example.com/2", rfc822(T0 + 4 * 3600)),
        ("시간대 없음", "https://news.example.com/3", "2026-12-15 09:30:00"),
    ]))
    rig.collector.collect(force=True)
    flags = {row["title"]: (row["time_flag"], row["published_at"])
             for row in rig.rows("SELECT title, time_flag, published_at FROM articles")}
    assert flags["날짜 없음"] == ("missing", T0)
    assert flags["미래"] == ("future", T0)
    assert flags["시간대 없음"] == ("assumed_kst", T0 - 1800)


def test_tz_policy_from_config(make_rig):
    feed = Feed(id="nocut", outlet="노컷", url="https://feeds.example.com/n.xml", tz_policy="utc_label_is_kst")
    rig = make_rig(feeds=(feed,))
    # 09:55 KST에 올라온 기사가 '09:55 GMT'로 표기됨 (수집 시각 10:00 KST)
    rig.server.set(feed.url, rss([("기사", "https://news.example.com/n1", "Tue, 15 Dec 2026 09:55:00 GMT")]))
    rig.collector.collect(force=True)
    [row] = rig.rows("SELECT time_flag, published_at FROM articles")
    assert tuple(row) == ("tz_fixed", T0 - 300)


def test_errors_back_off_and_recover(make_rig):
    rig = make_rig(max_interval_s=600, max_backoff_s=7200)
    rig.server.set(URL_A, status=500)
    [r] = rig.collector.collect(force=True)
    assert r.outcome == "error" and r.error == "HTTP 500" and r.next_due_at == T0 + 600
    rig.clock.advance(600)
    [r] = rig.collector.collect()
    assert r.next_due_at == rig.clock.t + 1200
    feed = rig.rows("SELECT consecutive_failures, last_error FROM feeds")[0]
    assert tuple(feed) == (2, "HTTP 500")

    rig.server.set(URL_A, rss(items(5, T0)))
    rig.clock.advance(1200)
    [r] = rig.collector.collect()
    assert r.outcome == "new"
    assert tuple(rig.rows("SELECT consecutive_failures, last_error FROM feeds")[0]) == (0, None)


def test_retry_after_is_respected(make_rig):
    rig = make_rig()
    rig.server.set(URL_A, status=429, headers={"Retry-After": "120"})
    [r] = rig.collector.collect(force=True)
    assert r.next_due_at == T0 + 120


def test_parse_failure_does_not_poison_cache(make_rig):
    rig = make_rig()
    rig.server.set(URL_A, b"<html>maintenance</html>", etag='"broken"')
    [r] = rig.collector.collect(force=True)
    assert r.outcome == "error" and r.error.startswith("파싱 실패")
    feed = rig.rows("SELECT etag, body_hash FROM feeds")[0]
    assert tuple(feed) == (None, None)


def test_only_due_feeds_are_collected(make_rig):
    rig = make_rig(feeds=(FEED_A, FEED_B))
    rig.server.set(URL_A, rss(items(3, T0)))
    rig.server.set(URL_B, rss(items(3, T0, offset=50)))
    assert sorted(rig.collector.due_ids()) == ["a", "b"]  # 처음에는 둘 다 차례
    rig.collector.collect()
    assert rig.collector.due_ids() == []
    assert rig.collector.collect() == []
    rig.clock.advance(rig.config.settings.max_interval_s)
    assert sorted(rig.collector.due_ids()) == ["a", "b"]


def test_sync_resets_cache_when_url_changes_and_disables_removed_feeds(make_rig):
    rig = make_rig(feeds=(FEED_A, FEED_B))
    rig.server.set(URL_A, rss(items(3, T0)), etag='"v1"')
    rig.server.set(URL_B, rss(items(3, T0, offset=50)))
    rig.collector.collect(force=True)
    moved = Feed(id="a", outlet=FEED_A.outlet, url="https://feeds.example.com/a2.xml")
    sync_feeds(rig.conn, (moved,))
    rows = {r["id"]: r for r in rig.rows("SELECT id, url, etag, body_hash, enabled FROM feeds")}
    assert rows["a"]["url"].endswith("a2.xml") and rows["a"]["etag"] is None and rows["a"]["body_hash"] is None
    assert rows["b"]["enabled"] == 0


def test_sync_keeps_feed_note_current(make_rig):
    rig = make_rig(feeds=(FEED_A,))
    noted = Feed(id="a", outlet=FEED_A.outlet, url=FEED_A.url, enabled=False, note="예비 피드: 경제지가 이미 넷")
    sync_feeds(rig.conn, (noted,))
    row = rig.rows("SELECT enabled, note FROM feeds WHERE id = 'a'")[0]
    assert (row["enabled"], row["note"]) == (0, "예비 피드: 경제지가 이미 넷")
    sync_feeds(rig.conn, (FEED_A,))  # 메모를 지우면 DB에서도 지운다
    row = rig.rows("SELECT enabled, note FROM feeds WHERE id = 'a'")[0]
    assert (row["enabled"], row["note"]) == (1, None)


def test_section_from_category_tag_or_url(make_rig):
    rig = make_rig()
    body = f"""<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0"><channel><title>t</title>
      <item><title>태그 기사</title><link>https://news.example.com/article/1</link>
        <pubDate>{rfc822(T0 - 60)}</pubDate><category>헤드라인</category><category>사회 일반</category></item>
      <item><title>주소 기사</title><link>https://news.example.com/economy/2026/12/15/2</link>
        <pubDate>{rfc822(T0 - 60)}</pubDate></item>
      <item><title>모르는 기사</title><link>https://news.example.com/article/3</link>
        <pubDate>{rfc822(T0 - 60)}</pubDate></item>
    </channel></rss>""".encode()
    rig.server.set(URL_A, body)
    rig.collector.collect(force=True)
    got = {r["title"]: r["section"] for r in rig.rows("SELECT title, section FROM articles")}
    assert got == {"태그 기사": "사회 일반", "주소 기사": "economy", "모르는 기사": None}
