"""언론사가 기사에 붙인 분류(섹션)를 공통 카테고리로 맞춘다.

피드마다 분류를 알려 주는 방법이 다르다. <category> 태그로 주는 곳(경향신문·이데일리·SBS·오마이뉴스),
기사 주소의 경로로 알 수 있는 곳(조선일보 /national/…, 매일경제 /news/economy/…, 머니투데이 /politics/…),
아무것도 주지 않는 곳이 있다. 기사에는 언론사가 붙인 이름을 그대로 저장하고(articles.section),
카테고리는 화면을 만들 때 이 표로 바꾼다. 그래서 표를 고치면 이미 저장한 기사에도 바로 반영된다.

묶음(story)의 카테고리는 분류를 가진 기사들의 다수결이다. 언론사마다 한 표.
분류를 주지 않는 언론사의 기사는 그 기사가 든 묶음의 카테고리를 따른다.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from functools import lru_cache
from urllib.parse import urlsplit

CATEGORIES = ("정치", "경제", "사회", "국제", "IT·과학", "문화·연예", "스포츠")
UNCLASSIFIED = "분류 없음"
MAX_SECTION_LEN = 40

# 한글 분류 이름: 이 낱말이 들어 있으면 그 카테고리. 위에서부터 먼저 맞는 것을 쓴다
# ("생활경제·소비자"는 경제, "방송통신"은 IT·과학이 되도록 순서를 정했다).
_KO_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("스포츠", ("스포츠", "야구", "축구", "농구", "배구", "골프", "올림픽", "e스포츠")),
    ("IT·과학", ("IT", "인터넷", "과학", "테크", "모바일", "게임", "통신", "반도체", "AI", "디지털")),
    ("국제", ("국제", "세계", "해외", "글로벌", "미국", "중국", "일본", "유럽", "중남미", "아시아", "중동",
              "아프리카")),
    ("경제", ("경제", "금융", "주식", "증권", "증시", "부동산", "산업", "기업", "재계", "통상", "소비자", "유통",
              "자동차", "에너지", "재테크", "마켓", "머니", "스타트업", "벤처")),
    ("정치", ("정치", "정당", "국회", "대통령", "행정", "북한", "외교", "국방", "선거")),
    ("문화·연예", ("문화", "연예", "방송", "영화", "음악", "공연", "도서", "출판", "여행", "라이프", "스타", "엔터",
                 "생활")),
    ("사회", ("사회", "사건", "사고", "법원", "법조", "검찰", "경찰", "교육", "노동", "환경", "지역", "지자체", "전국",
             "날씨", "의료", "보건", "복지", "인권", "사는이야기")),
)

# 영어 분류 이름과 주소 경로 낱말: 소문자로 바꾼 낱말이 그대로 같아야 한다
_EN_RULES: dict[str, str] = {
    **dict.fromkeys(("politics", "politic", "president", "assembly", "northkorea"), "정치"),
    **dict.fromkeys(("economy", "economic", "business", "finance", "financial", "stock", "stocks", "market",
                     "realestate", "estate", "industry", "policy", "money", "car", "auto"), "경제"),
    **dict.fromkeys(("national", "society", "social", "local", "region", "regional", "education", "accident"), "사회"),
    **dict.fromkeys(("international", "world", "global", "foreign"), "국제"),
    **dict.fromkeys(("it", "tech", "technology", "science", "digital", "game", "games"), "IT·과학"),
    **dict.fromkeys(("culture", "entertainments", "entertainment", "entertain", "broadcast", "life", "living",
                     "lifestyle", "star", "movie", "music", "travel", "book", "books"), "문화·연예"),
    **dict.fromkeys(("sports", "sport", "baseball", "soccer", "football", "golf", "basketball"), "스포츠"),
}

_HANGUL = re.compile(r"[가-힣]")
_WORDS = re.compile(r"[a-z]+")


@lru_cache(maxsize=4096)
def category_of(section: str | None) -> str | None:
    """언론사가 붙인 분류 이름 하나를 공통 카테고리로. 모르는 이름이면 None."""
    if not section:
        return None
    text = section.strip()
    if _HANGUL.search(text):
        for category, words in _KO_RULES:
            if any(w in text for w in words):
                return category
        return None
    for word in _WORDS.findall(text.lower()):
        if word in _EN_RULES:
            return _EN_RULES[word]
    return None


def _path_words(url: str) -> list[str]:
    """주소 경로의 앞 두 칸. 숫자나 기사 번호뿐인 칸은 버린다."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return []
    out = []
    for part in [p for p in path.split("/") if p][:2]:
        if any(ch.isalpha() for ch in part) and not part.lower().endswith((".html", ".htm", ".php", ".do")):
            out.append(part)
    return out


def pick_section(tags: Iterable[str], url: str) -> str | None:
    """기사 하나의 분류 이름. 카테고리로 바꿀 수 있는 첫 태그, 없으면 주소 경로의 칸.
    둘 다 바꿀 수 없으면 첫 태그를 그대로 남긴다(나중에 표를 넓힐 때 보려고)."""
    tags = [t.strip()[:MAX_SECTION_LEN] for t in tags if t and t.strip()]
    for t in tags:
        if category_of(t):
            return t
    for part in _path_words(url):
        if category_of(part):
            return part[:MAX_SECTION_LEN]
    return tags[0] if tags else None


def story_categories(rows: Iterable[tuple[int, str, str | None]]) -> dict[int, str]:
    """(묶음, 언론사, 분류 이름) 줄들로 묶음마다 카테고리를 정한다. 언론사마다 한 표(그 언론사 기사들의 다수결).
    표가 같으면 CATEGORIES 순서가 앞선 쪽. 분류를 가진 기사가 없는 묶음은 결과에 없다."""
    per_outlet: dict[tuple[int, str], Counter[str]] = {}
    for story_id, outlet, section in rows:
        c = category_of(section)
        if c is None or story_id is None:
            continue
        per_outlet.setdefault((story_id, outlet), Counter())[c] += 1
    votes: dict[int, Counter[str]] = {}
    order = {c: i for i, c in enumerate(CATEGORIES)}
    for (story_id, _), counts in per_outlet.items():
        best = min(counts, key=lambda c: (-counts[c], order[c]))
        votes.setdefault(story_id, Counter())[best] += 1
    return {sid: min(v, key=lambda c: (-v[c], order[c])) for sid, v in votes.items()}
