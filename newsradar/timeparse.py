"""피드 날짜 읽기와 보정.

국내 피드에서 실제로 본 형식:
  Tue, 15 Dec 2026 09:39:25 +0900     표준 RFC 822
  Tue,15 Dec 2026 09:37:42 +0900      쉼표 뒤 공백 없음
  Tue, 15 Dec 2026 09:38:57 +09:00    콜론 오프셋. email.utils는 이걸 +0000으로 읽는다 (9시간 오차)
  15 Dec 2026 00:41:52 GMT            요일 없음, CDATA 안 공백
  2026-12-15T09:40:29+09:00           ISO 8601
  Tue, 15 Dec 2026 05:00:00 GMT       실제로는 KST인데 GMT로 표기 (tz_policy로 보정)
  (없음)                              pubDate 자체가 없는 피드
"""

from __future__ import annotations

import calendar
import email.utils
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9), "KST")
KST_OFFSET_S = 9 * 3600

# 2000-01-01 ~ 2100-01-01 밖이면 읽지 못한 것으로 본다
_MIN_EPOCH = 946_684_800
_MAX_EPOCH = 4_102_444_800

_ISO_LIKE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_COLON_OFFSET = re.compile(r"([+-]\d{2}):(\d{2})$")
_KST_NAME = re.compile(r"\s+KST$", re.IGNORECASE)
_TZ_TOKEN = re.compile(r"(?:[+-]\d{4}|GMT|UTC|UT|Z|[ECMP][SD]T)$", re.IGNORECASE)
_NAIVE_FORMATS = (
    "%Y.%m.%d %H:%M:%S",
    "%Y.%m.%d %H:%M",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
)

# 기사 시각을 믿을 수 있는 경우. 수집 지연 같은 지표는 이 플래그만 쓴다.
TRUSTED_TIME_FLAGS = ("ok", "assumed_kst", "tz_fixed")


@dataclass(frozen=True)
class ParsedTime:
    epoch: int
    has_tz: bool          # 문자열에 시간대가 적혀 있었는가
    utc_labelled: bool    # 그 시간대가 GMT/UTC/+0000/Z 였는가


def parse_feed_time(raw: str | None) -> ParsedTime | None:
    if raw is None:
        return None
    s = " ".join(raw.split())
    if not s:
        return None
    parsed = _parse_iso(s) or _parse_rfc822(s) or _parse_naive(s)
    if parsed is None or not (_MIN_EPOCH <= parsed.epoch < _MAX_EPOCH):
        return None
    return parsed


def _from_datetime(dt: datetime) -> ParsedTime:
    if dt.tzinfo is None:
        return ParsedTime(int(dt.replace(tzinfo=KST).timestamp()), has_tz=False, utc_labelled=False)
    return ParsedTime(int(dt.timestamp()), has_tz=True, utc_labelled=dt.utcoffset() == timedelta(0))


def _parse_iso(s: str) -> ParsedTime | None:
    if not _ISO_LIKE.match(s):
        return None
    try:
        return _from_datetime(datetime.fromisoformat(s))
    except ValueError:
        return None


def _parse_rfc822(s: str) -> ParsedTime | None:
    s = _KST_NAME.sub(" +0900", s)
    s = _COLON_OFFSET.sub(r"\1\2", s)
    parts = email.utils.parsedate_tz(s)
    if parts is None:
        return None
    has_tz = bool(_TZ_TOKEN.search(s))
    try:
        if has_tz:
            offset = parts[9] or 0
            epoch = calendar.timegm(parts[:6]) - offset
            return ParsedTime(int(epoch), has_tz=True, utc_labelled=offset == 0)
        epoch = calendar.timegm(parts[:6]) - KST_OFFSET_S
        return ParsedTime(int(epoch), has_tz=False, utc_labelled=False)
    except (OverflowError, ValueError):
        return None


def _parse_naive(s: str) -> ParsedTime | None:
    for fmt in _NAIVE_FORMATS:
        try:
            return _from_datetime(datetime.strptime(s, fmt))
        except ValueError:
            continue
    return None


def resolve_published(
    raw: str | None,
    *,
    tz_policy: str,
    fetched_at: int,
    future_tolerance_s: int,
) -> tuple[int, str]:
    """기사 시각(UTC epoch)과 품질 플래그를 돌려준다.

    플래그: ok, assumed_kst(시간대 없음 → KST), tz_fixed(GMT 표기 → KST 보정),
    missing(날짜 없음), unparsed(읽지 못함), future(미래 시각).
    missing·unparsed·future는 수집 시각으로 대신한다.
    """
    if raw is None or not raw.strip():
        return fetched_at, "missing"
    parsed = parse_feed_time(raw)
    if parsed is None:
        return fetched_at, "unparsed"
    epoch = parsed.epoch
    flag = "ok" if parsed.has_tz else "assumed_kst"
    if tz_policy == "utc_label_is_kst" and parsed.utc_labelled:
        epoch -= KST_OFFSET_S
        flag = "tz_fixed"
    if epoch > fetched_at + future_tolerance_s:
        return fetched_at, "future"
    return epoch, flag


def kst_day_index(epoch: int) -> int:
    """KST 기준 날짜 번호. 같은 KST 날짜면 같은 값."""
    return (epoch + KST_OFFSET_S) // 86400


def kst_day_start(day_index: int) -> int:
    return day_index * 86400 - KST_OFFSET_S


def kst_day_label(day_index: int) -> str:
    return datetime.fromtimestamp(kst_day_start(day_index), KST).strftime("%Y-%m-%d")


def fmt_kst(epoch: int | None, fmt: str = "%m-%d %H:%M") -> str:
    if epoch is None:
        return "-"
    return datetime.fromtimestamp(epoch, KST).strftime(fmt)
