import pytest

from newsradar.sections import CATEGORIES, category_of, pick_section, story_categories


@pytest.mark.parametrize(("section", "category"), [
    ("사회 일반", "사회"), ("사건·사고", "사회"), ("지자체", "사회"),
    ("정치일반", "정치"), ("대통령실/행정", "정치"), ("정당", "정치"),
    ("생활경제·소비자", "경제"),     # '생활'(문화)보다 '경제'가 먼저
    ("산업/통상", "경제"), ("벤처·스타트업", "경제"),  # '스타'(연예)로 가지 않는다
    ("IT/인터넷", "IT·과학"), ("방송통신", "IT·과학"),
    ("미국·중남미", "국제"), ("민족·국제", "국제"),
    ("국내야구소식", "스포츠"), ("문화 일반", "문화·연예"), ("스타", "문화·연예"),
    # 영어: 낱말이 그대로 같아야 한다 ('POLITICS' 안의 'IT'으로 IT·과학이 되지 않는다)
    ("POLITICS", "정치"), ("GLOBAL", "국제"), ("SPORTS", "스포츠"),
    ("national", "사회"), ("entertainments", "문화·연예"), ("economy-jp", "경제"), ("it", "IT·과학"),
    # 모르는 이름
    ("정책", None), ("인물일반", None), ("SBS 뉴스", None), ("헤드라인", None), ("article", None), ("", None), (None, None),
])
def test_category_of(section, category):
    assert category_of(section) == category


def test_pick_section_prefers_tags_then_url():
    assert pick_section(["SBS 뉴스", "일반기사", "사회", "정치"], "https://news.sbs.co.kr/news/endPage.do?x=1") == "사회"
    # 태그가 모두 모르는 이름이면 주소 경로
    assert pick_section(["헤드라인"], "https://www.mk.co.kr/news/business/11234567") == "business"
    assert pick_section([], "https://www.chosun.com/national/court_law/2026/12/15/ABC/") == "national"
    assert pick_section([], "https://news.mt.co.kr/politics/2026/12/15/2026121510000000000") == "politics"
    # 둘 다 모르면 첫 태그를 그대로(나중에 표를 넓힐 때 보려고), 태그도 없으면 None
    assert pick_section(["인물일반"], "https://www.khan.co.kr/article/202612151530001") == "인물일반"
    assert pick_section([], "https://www.yna.co.kr/view/AKR20261215137300062") is None
    assert pick_section(["  ", "x" * 100], "https://a.co.kr/1") == "x" * 40


def test_story_categories_vote_once_per_outlet():
    rows = [
        # 묶음 1: 한 언론사가 경제 기사를 여러 건 내도 한 표. 사회 2곳 > 경제 1곳
        (1, "가", "경제 일반"), (1, "가", "산업"), (1, "가", "금융"),
        (1, "나", "사회 일반"), (1, "다", "national"), (1, "라", None),
        # 묶음 2: 1:1이면 CATEGORIES 순서가 앞선 정치
        (2, "가", "사회"), (2, "나", "POLITICS"),
        # 묶음 3: 분류를 아는 기사가 없다
        (3, "가", "헤드라인"), (3, "나", None),
        (None, "가", "사회"),
    ]
    assert story_categories(rows) == {1: "사회", 2: "정치"}
    assert CATEGORIES.index("정치") < CATEGORIES.index("사회")
