"""기사 제목 정규화와 비교용 특징.

같은 사건을 다룬 기사는 언론사마다 제목이 조금씩 다르다.
  [속보] 국회 조희대 대법원장 탄핵소추단 발표…단장 서영교, 간사 박주민
  민주 등 범여권 5당 '조희대 탄핵소추단' 구성…단장 서영교·간사 박주민
말머리([속보], [포토]), 따옴표, 말줄임표, 문장부호를 걷어 내고, 어절 안의
글자 2-gram을 특징으로 쓴다. 한국어는 조사가 붙어 어절이 달라지기 쉬운데
("조희대" / "조희대를"), 글자 2-gram은 대부분이 겹쳐 그 차이에 덜 흔들린다.
"""

from __future__ import annotations

import re
import unicodedata

# 대괄호류 말머리는 통째로 지운다: [속보] [단독] [포토] [게시판] [OOO 칼럼] 【OOO】
_BRACKET_LABEL = re.compile(r"\[[^\]]*\]|【[^】]*】|〔[^〕]*〕|<[^>]*>|≪[^≫]*≫")
# 괄호 안이 이런 말이면 지운다: (종합) (종합2보) (1보) (상보) (속보) (영상) (사진) (인터뷰) (140410)
_PAREN_TAG = re.compile(
    r"\((?:종합\d*보?|\d+보|상보|속보|단독|영상|사진|포토|인터뷰|일문일답|전문|그래픽|\d{6}|[A-Z]{1,5})\)"
)
# 날짜(2026년 12월 15일자)는 지운다. 날짜만 남는 연재물 제목("[그림마당] 2026년 12월 15일",
# "[주식 매매 상위 종목] 2026년 12월 14일자")이 날짜 2-gram만으로 서로 묶이는 것을 막는다.
# "17일부터"처럼 조사가 붙어도 지우지만, "12월물"처럼 뒤에 다른 한글이 이어지면 둔다.
_DATE = re.compile(r"(?:\d{4}년|\d{1,2}월|\d{1,2}일)(?:자|부터|까지|째|에|엔|의)?(?![가-힣])")
# 따옴표·말줄임표·문장부호는 띄어쓰기로 바꾼다
_PUNCT = re.compile(r"[\"'‘’“”`´「」『』《》〈〉()…⋯·∙ㆍ,.!?;:~\-–—_/|+=*&^%$#@\\]+")
_SPACES = re.compile(r"\s+")


def normalize_title(title: str) -> str:
    text = unicodedata.normalize("NFKC", title)
    text = _BRACKET_LABEL.sub(" ", text)
    text = _PAREN_TAG.sub(" ", text)
    text = _DATE.sub(" ", text)
    text = _PUNCT.sub(" ", text)
    return _SPACES.sub(" ", text).strip().lower()


def title_features(title: str) -> set[str]:
    """정규화한 제목의 어절별 글자 2-gram. 한 글자 어절은 그대로 넣는다."""
    feats: set[str] = set()
    for word in normalize_title(title).split():
        if len(word) == 1:
            if word.isalnum() and not word.isascii():
                feats.add(word)
            continue
        for i in range(len(word) - 1):
            feats.add(word[i:i + 2])
    return feats
