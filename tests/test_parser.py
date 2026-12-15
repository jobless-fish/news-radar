import dataclasses

import pytest

from newsradar.parser import FeedParseError, RawItem, parse_feed


def test_rss_with_cdata_entities_and_tags():
    body = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>t</title>
      <item><title><![CDATA[[속보] 회의 &#39;결렬&#39; <b>확정</b>]]></title>
        <link>https://a.co.kr/1</link><pubDate>Tue, 15 Dec 2026 09:00:00 +0900</pubDate></item>
      <item><title>A &amp; B</title><link>https://a.co.kr/2</link><dc:date>2026-12-15T09:01:00+09:00</dc:date></item>
      <item><title>링크 없음</title></item>
      <item><title>guid만 있음</title><guid>https://a.co.kr/3</guid></item>
      <item><title>  </title><link>https://a.co.kr/4</link></item>
    </channel></rss>""".encode()
    items = parse_feed(body)
    assert [i.title for i in items] == ["[속보] 회의 '결렬' 확정", "A & B", "guid만 있음"]
    assert items[0].published_raw == "Tue, 15 Dec 2026 09:00:00 +0900"
    assert items[1].published_raw == "2026-12-15T09:01:00+09:00"
    assert items[2].link == "https://a.co.kr/3" and items[2].published_raw is None


def test_atom():
    body = b"""<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom"><title>t</title>
      <entry><title>Atom article</title><link href="https://a.co.kr/atom/1"/>
        <updated>2026-12-15T00:00:00Z</updated></entry>
    </feed>"""
    [item] = parse_feed(body)
    assert item == RawItem("Atom article", "https://a.co.kr/atom/1", "2026-12-15T00:00:00Z")


def test_empty_channel_is_not_an_error():
    assert parse_feed(b'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title></channel></rss>') == []


@pytest.mark.parametrize("body", [b"", b"not xml at all", b"<html><body><p>error page</p></body></html>"])
def test_non_feeds_raise(body):
    with pytest.raises(FeedParseError):
        parse_feed(body)


def test_body_text_is_never_kept():
    # 제목·링크·시각과 언론사가 붙인 분류 이름(<category>)만. 본문(description, content)은 없다
    assert {f.name for f in dataclasses.fields(RawItem)} == {"title", "link", "published_raw", "tags"}


def test_category_tags_are_kept_as_plain_text():
    body = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0"><channel><title>t</title>
      <item><title>기사</title><link>https://a.co.kr/1</link>
        <category><![CDATA[사회 <b>일반</b>]]></category><category>POLITICS</category><category> </category>
        <description>본문은 버린다</description></item>
      <item><title>분류 없음</title><link>https://a.co.kr/2</link></item>
    </channel></rss>""".encode()
    a, b = parse_feed(body)
    assert a.tags == ("사회 일반", "POLITICS")
    assert b.tags == ()
