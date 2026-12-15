"""피드별 수집 주기 계산.

피드는 최신 N개만 보여준다. 새 기사가 시간당 r개 올라오면 기사 하나가
피드에서 밀려나기까지 N / r 시간이 걸린다(회전 시간). 그 안에 세 번은
들르도록 주기를 회전 시간의 1/3로 잡고, [min_interval, max_interval] 안에 둔다.
max_interval은 신선도 상한이다. 기사가 느리게 올라오는 피드도 이보다 늦게 보지 않는다.
"""

from __future__ import annotations

import random

BOOTSTRAP_WINDOW_S = 3 * 3600


def bootstrap_rate(published: list[int], now: int, window_s: int = BOOTSTRAP_WINDOW_S) -> float | None:
    """첫 수집 때 기사 시각으로 시간당 기사 수를 어림한다.

    오래된 기사가 섞인 피드가 있어서 최근 window_s만 본다. 피드 전체가
    그보다 짧은 시간을 덮으면 그 시간으로 나눈다.
    """
    recent = [t for t in published if now - window_s <= t <= now]
    if not recent:
        return None
    span = max(now - min(recent), 600)
    return len(recent) / (span / 3600)


def update_rate(prev: float | None, new_items: int, elapsed_s: int, alpha: float = 0.3) -> float | None:
    """지수 이동 평균으로 시간당 새 기사 수를 갱신한다. 304·변화 없음은 0건으로 넣는다."""
    if elapsed_s <= 0:
        return prev
    inst = new_items / (elapsed_s / 3600)
    return inst if prev is None else alpha * inst + (1 - alpha) * prev


def next_interval(item_count: int | None, rate_per_h: float | None, min_s: int, max_s: int) -> int:
    if not item_count or not rate_per_h or rate_per_h <= 0:
        return max_s
    turnover_s = item_count / rate_per_h * 3600
    return int(min(max(turnover_s / 3, min_s), max_s))


def backoff(failures: int, base_s: int, cap_s: int) -> int:
    return int(min(base_s * 2 ** max(failures - 1, 0), cap_s))


def jitter(seconds: int, frac: float, rng: random.Random) -> int:
    """여러 피드가 같은 순간에 몰리지 않게 ±frac만큼 흔든다."""
    if frac <= 0:
        return seconds
    return max(1, int(seconds * (1 + rng.uniform(-frac, frac))))
