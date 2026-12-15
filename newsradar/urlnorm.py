"""기사 URL 정리와 동일 기사 판별 키.

같은 기사가 추적 파라미터(utm_*, plink 등), 모바일 호스트(m.), http/https,
끝 슬래시 차이로 다른 URL처럼 들어오는 일을 막는다.
"""

from __future__ import annotations

import hashlib
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PARAMS = frozenset({
    "fbclid", "gclid", "dclid", "gbraid", "wbraid", "msclkid", "yclid",
    "igshid", "mc_cid", "mc_eid", "_ga",
    # 국내 언론사 RSS에서 실제로 본 추적 파라미터
    "plink", "cooper",
    "ref", "referer", "referrer", "from_rss",
})
TRACKING_PREFIXES = ("utm_",)
HOST_PREFIXES = ("www.", "m.", "mobile.")


def _is_tracking(key: str) -> bool:
    k = key.lower()
    return k in TRACKING_PARAMS or k.startswith(TRACKING_PREFIXES)


def clean_url(url: str) -> str:
    """보여주고 저장할 URL. 추적 파라미터와 #fragment만 뺀다."""
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError(f"기사 URL이 아닙니다: {url!r}")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _is_tracking(k)]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", urlencode(query), ""))


def identity_key(url: str) -> str:
    """같은 기사면 같은 값이 나오는 키.

    scheme을 무시하고, www./m. 접두어와 끝 슬래시를 떼고, 쿼리를 정렬한다.
    """
    parts = urlsplit(clean_url(url))
    host = parts.hostname or ""
    for prefix in HOST_PREFIXES:
        if host.startswith(prefix) and host.count(".") >= 2:
            host = host[len(prefix):]
            break
    if parts.port and parts.port not in (80, 443):
        host = f"{host}:{parts.port}"
    path = parts.path.rstrip("/") or "/"
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return f"{host}{path}?{query}" if query else f"{host}{path}"


def url_hash(url: str) -> str:
    return hashlib.sha1(identity_key(url).encode("utf-8")).hexdigest()
