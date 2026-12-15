import random

import pytest

from newsradar.schedule import backoff, bootstrap_rate, jitter, next_interval, update_rate


@pytest.mark.parametrize("count, rate, expected", [
    (120, 80, 600),      # 연합: 회전 90분 → 30분이지만 신선도 상한 10분
    (50, 300, 200),      # 회전 10분 → 3분 20초
    (20, 1000, 180),     # 회전 72초 → 하한 3분
    (100, None, 600),    # 속도를 모르면 상한
    (None, 50, 600),
    (30, 0.0, 600),
])
def test_next_interval(count, rate, expected):
    assert next_interval(count, rate, 180, 600) == expected


def test_bootstrap_rate_uses_short_span_when_feed_is_fast():
    now = 10_000_000
    published = [now - i * 43 for i in range(50)]  # 50건이 약 35분에 몰림
    assert bootstrap_rate(published, now) == pytest.approx(50 / (49 * 43 / 3600), rel=0.01)


def test_bootstrap_rate_ignores_old_stragglers():
    now = 10_000_000
    published = [now - 600 * i for i in range(10)] + [now - 14 * 86400] * 5  # 2주 된 기사 섞임
    assert bootstrap_rate(published, now) == pytest.approx(10 / (5400 / 3600))


def test_bootstrap_rate_without_dates():
    assert bootstrap_rate([], 10_000_000) is None


def test_update_rate_is_ewma():
    assert update_rate(None, 10, 3600) == 10
    assert update_rate(10, 0, 3600) == pytest.approx(7.0)
    assert update_rate(10, 5, 0) == 10


def test_backoff_doubles_up_to_cap():
    assert [backoff(n, 600, 7200) for n in range(1, 7)] == [600, 1200, 2400, 4800, 7200, 7200]


def test_jitter():
    rng = random.Random(1)
    assert jitter(600, 0, rng) == 600
    values = [jitter(600, 0.1, rng) for _ in range(200)]
    assert min(values) >= 540 and max(values) <= 660 and len(set(values)) > 10
