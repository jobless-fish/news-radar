from datetime import datetime, timezone

import pytest

from newsradar.timeparse import kst_day_index, parse_feed_time, resolve_published


def utc(*args) -> int:
    return int(datetime(*args, tzinfo=timezone.utc).timestamp())


# 2026-12-15 09:37:42 KST = 00:37:42 UTC
EXPECTED = utc(2026, 12, 15, 0, 37, 42)


@pytest.mark.parametrize("raw", [
    "Tue, 15 Dec 2026 09:37:42 +0900",
    "Tue,15 Dec 2026 09:37:42 +0900",        # 쉼표 뒤 공백 없음
    "Tue, 15 Dec 2026 09:37:42 +09:00",      # 콜론 오프셋
    "15 Dec 2026 00:37:42 GMT",              # 요일 없음
    "\n   15 Dec 2026 00:37:42 GMT   \n",    # CDATA 안 공백
    "2026-12-15T09:37:42+09:00",
    "2026-12-15T00:37:42Z",
    "Tue, 15 Dec 2026 09:37:42 KST",
])
def test_real_world_formats(raw):
    parsed = parse_feed_time(raw)
    assert parsed is not None and parsed.epoch == EXPECTED
    assert parsed.has_tz


def test_colon_offset_is_not_read_as_utc():
    # 표준 라이브러리만 쓰면 이 문자열이 +0000으로 읽혀 9시간 미래가 된다
    assert parse_feed_time("Tue, 15 Dec 2026 09:38:57 +09:00").epoch == utc(2026, 12, 15, 0, 38, 57)


@pytest.mark.parametrize("raw", [
    "Tue, 15 Dec 2026 09:37:42",
    "2026-12-15T09:37:42",
    "2026-12-15 09:37:42",
    "2026.12.15 09:37:42",
])
def test_naive_times_are_kst(raw):
    parsed = parse_feed_time(raw)
    assert parsed.epoch == EXPECTED
    assert not parsed.has_tz and not parsed.utc_labelled


def test_utc_label_is_detected():
    assert parse_feed_time("Tue, 15 Dec 2026 00:37:42 GMT").utc_labelled
    assert parse_feed_time("2026-12-15T00:37:42+00:00").utc_labelled
    assert not parse_feed_time("Tue, 15 Dec 2026 09:37:42 +0900").utc_labelled


@pytest.mark.parametrize("raw", [None, "", "   ", "어제 오후", "Mon, 01 Jan 1900 00:00:00 GMT"])
def test_unreadable(raw):
    assert parse_feed_time(raw) is None


FETCHED = utc(2026, 12, 15, 0, 44)  # 09:44 KST


def resolve(raw, policy="trust"):
    return resolve_published(raw, tz_policy=policy, fetched_at=FETCHED, future_tolerance_s=600)


def test_missing_and_unparsed_fall_back_to_fetch_time():
    assert resolve(None) == (FETCHED, "missing")
    assert resolve("내일") == (FETCHED, "unparsed")


def test_kst_labelled_as_gmt_is_fixed_by_policy():
    # 노컷뉴스: 실제로 05:00 KST인 기사가 '05:00 GMT'로 나온다
    raw = "Tue, 15 Dec 2026 05:00:00 GMT"
    assert resolve(raw, "utc_label_is_kst") == (utc(2026, 12, 14, 20, 0), "tz_fixed")
    # 정책 없이 믿으면 4시간 뒤 미래 기사가 되므로 미래 시각으로 걸러진다
    assert resolve(raw) == (FETCHED, "future")


def test_policy_does_not_touch_real_offsets():
    raw = "Tue, 15 Dec 2026 09:30:00 +0900"
    assert resolve(raw, "utc_label_is_kst") == (utc(2026, 12, 15, 0, 30), "ok")


def test_future_tolerance():
    assert resolve("Tue, 15 Dec 2026 09:53:00 +0900")[1] == "ok"       # 9분 미래: 서버 시계 차이로 봄
    assert resolve("Tue, 15 Dec 2026 09:55:00 +0900") == (FETCHED, "future")


def test_assumed_kst_flag():
    assert resolve("2026-12-15 09:00:00") == (utc(2026, 12, 15, 0, 0), "assumed_kst")


def test_kst_day_boundaries():
    assert kst_day_index(utc(2026, 12, 15, 14, 59)) == kst_day_index(utc(2026, 12, 15, 0, 0))  # 23:59 KST
    assert kst_day_index(utc(2026, 12, 15, 15, 0)) == kst_day_index(utc(2026, 12, 15, 0, 0)) + 1  # 다음날 00:00 KST
