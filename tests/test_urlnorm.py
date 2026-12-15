import pytest

from newsradar.urlnorm import clean_url, identity_key, url_hash


def test_strips_utm_params_and_fragment():
    url = ("https://www.khan.co.kr/article/202612150934001/"
           "?utm_source=khan_rss&utm_medium=rss&utm_campaign=total_news#comments")
    assert clean_url(url) == "https://www.khan.co.kr/article/202612150934001/"


def test_sbs_link_and_guid_are_same_article():
    link = "https://news.sbs.co.kr/news/endPage.do?news_id=N1008893222&plink=RSSLINK&cooper=RSSREADER"
    guid = "https://news.sbs.co.kr/news/endPage.do?news_id=N1008893222"
    assert url_hash(link) == url_hash(guid)


def test_keeps_meaningful_query_params():
    a = "https://www.edaily.co.kr/News/Read?newsId=02256646645678848"
    b = "https://www.edaily.co.kr/News/Read?newsId=02256646645678849"
    assert url_hash(a) != url_hash(b)
    assert "newsId=02256646645678848" in clean_url(a)


@pytest.mark.parametrize("variant", [
    "http://www.example.co.kr/news/1",
    "https://example.co.kr/news/1/",
    "https://m.example.co.kr/news/1",
    "HTTPS://WWW.EXAMPLE.CO.KR/news/1#top",
    "https://www.example.co.kr:443/news/1",
])
def test_variants_share_identity(variant):
    assert identity_key(variant) == identity_key("https://www.example.co.kr/news/1")


def test_query_order_does_not_matter():
    assert url_hash("https://x.co.kr/v?a=1&b=2") == url_hash("https://x.co.kr/v?b=2&a=1")


def test_short_hosts_keep_their_prefix():
    # m.com 같은 2단 도메인은 'm.'이 이름 자체이므로 떼지 않는다
    assert identity_key("https://m.com/a") == "m.com/a"


@pytest.mark.parametrize("bad", ["", "javascript:alert(1)", "/relative/path", "ftp://x.com/a"])
def test_rejects_non_article_urls(bad):
    with pytest.raises(ValueError):
        clean_url(bad)
