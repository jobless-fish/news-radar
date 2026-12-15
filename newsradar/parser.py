"""RSS/Atom 본문에서 제목·링크·시각과 언론사가 붙인 분류 이름만 꺼낸다.

본문(description, content)은 읽어도 저장하지 않는다. 저작권 때문에
이 프로젝트는 제목, 링크, 시각(과 분류 이름)만 다룬다.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

import feedparser

_TAG = re.compile(r"<[^>]+>")


class FeedParseError(Exception):
    pass


@dataclass(frozen=True)
class RawItem:
    title: str
    link: str
    published_raw: str | None
    tags: tuple[str, ...] = ()   # <category> 태그 (언론사가 붙인 분류 이름)


def clean_title(raw: str) -> str:
    text = html.unescape(_TAG.sub("", raw or ""))
    return " ".join(text.split())


def parse_feed(body: bytes) -> list[RawItem]:
    parsed = feedparser.parse(body)
    if not parsed.entries:
        # 기사가 없는 정상 피드는 빈 목록, 오류 페이지(HTML 등)는 실패로 본다
        if not parsed.get("version"):
            raise FeedParseError(str(parsed.get("bozo_exception") or "RSS/Atom 문서가 아닙니다"))
        return []
    items: list[RawItem] = []
    for entry in parsed.entries:
        title = clean_title(entry.get("title", ""))
        link = (entry.get("link") or "").strip()
        guid = (entry.get("id") or "").strip()
        if not link and guid.startswith(("http://", "https://")):
            link = guid
        if not title or not link:
            continue
        published_raw = entry.get("published") or entry.get("updated") or entry.get("created")
        tags = tuple(clean_title(t.get("term") or "") for t in entry.get("tags") or [] if isinstance(t, dict))
        items.append(RawItem(title=title, link=link, published_raw=published_raw,
                             tags=tuple(t for t in tags if t)))
    return items
