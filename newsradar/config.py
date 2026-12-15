"""feeds.toml 설정 읽기."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

TZ_POLICIES = frozenset({"trust", "utc_label_is_kst"})
_FEED_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


@dataclass(frozen=True)
class Feed:
    id: str
    outlet: str
    url: str
    category: str = "전체"
    enabled: bool = True
    # 피드 저작권 고지에 'AI 학습 및 활용 금지'가 있으면 false. 이후 AI 단계에서 이 언론사 기사는 제외한다.
    ai_allowed: bool = True
    # trust: 피드에 적힌 시간대를 믿는다 (시간대가 없으면 KST로 본다)
    # utc_label_is_kst: GMT/+0000이라고 적혀 있지만 실제로는 KST인 피드
    tz_policy: str = "trust"
    # 이 경로로 시작하는 기사는 받지 않는다 (예: 조선일보 피드에 섞인 일본어판 "/jp/")
    exclude_paths: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class Settings:
    db_path: str = "data/news.db"
    user_agent: str = "news-radar/0.1 (RSS collector)"
    timeout_s: float = 20.0
    max_bytes: int = 10_000_000
    workers: int = 6
    # 수집 주기: 피드에서 기사가 밀려나기 전에 다시 오도록 계산하되, 이 범위 안에 둔다
    min_interval_s: int = 120
    max_interval_s: int = 300
    jitter_frac: float = 0.1
    # 실패가 이어지면 max_interval_s부터 두 배씩 늘려 이 값까지 기다린다
    max_backoff_s: int = 7200
    # 원본 기사 행은 이 기간만 보관하고, 지난 날짜는 일별 집계로 남긴다
    retain_days: int = 7
    log_retain_days: int = 30
    # 기사 시각이 수집 시각보다 이만큼 넘게 미래면 잘못된 시각으로 본다
    future_tolerance_s: int = 600
    # 같은 사건 묶기: 묶음 중심과의 제목 유사도 기준값, 묶음이 새 기사를 받는 시간
    story_threshold: float = 0.35
    story_window_s: int = 86400
    # 이슈 감지: 최근 창에 기사를 낸 언론사 중 이 비율 이상(최소 issue_min_outlets곳)이 다룬 묶음
    issue_window_s: int = 3600
    issue_min_outlets: int = 3
    issue_share: float = 0.3
    heat_half_life_s: int = 1800
    # AI 이름·요약(5단계). 켜면 run이 이슈마다 Claude를 부른다 (run --ai로도 켤 수 있다)
    ai_enabled: bool = False
    ai_model: str = "claude-haiku-5-5"
    ai_effort: str = "low"
    ai_daily_limit: int = 300   # 하루(KST) API 호출 상한
    ai_interval_s: int = 0      # AI 주기: 마지막 호출 뒤 이만큼 지나야 다시 부른다. 0이면 판정마다(수집과 같이)


@dataclass(frozen=True)
class Config:
    settings: Settings
    feeds: tuple[Feed, ...]

    def feed(self, feed_id: str) -> Feed:
        for f in self.feeds:
            if f.id == feed_id:
                return f
        raise KeyError(feed_id)


class ConfigError(ValueError):
    pass


def _build(cls, raw: dict, where: str):
    allowed = {f.name for f in fields(cls)}
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(f"{where}: 알 수 없는 항목 {sorted(unknown)}")
    raw = {k: tuple(v) if isinstance(v, list) else v for k, v in raw.items()}
    try:
        return cls(**raw)
    except TypeError as e:
        raise ConfigError(f"{where}: {e}") from None


def parse_config(data: dict) -> Config:
    settings = _build(Settings, data.get("settings", {}), "[settings]")
    feeds: list[Feed] = []
    seen: set[str] = set()
    for i, raw in enumerate(data.get("feeds", [])):
        feed = _build(Feed, raw, f"[[feeds]] #{i + 1}")
        if not _FEED_ID.match(feed.id):
            raise ConfigError(f"feed id는 영문 소문자·숫자·-·_만 씁니다: {feed.id!r}")
        if feed.id in seen:
            raise ConfigError(f"중복된 feed id: {feed.id}")
        if feed.tz_policy not in TZ_POLICIES:
            raise ConfigError(f"{feed.id}: tz_policy는 {sorted(TZ_POLICIES)} 중 하나")
        if any(not p.startswith("/") for p in feed.exclude_paths):
            raise ConfigError(f"{feed.id}: exclude_paths는 '/'로 시작하는 경로입니다")
        if not feed.url.startswith(("http://", "https://")):
            raise ConfigError(f"{feed.id}: url은 http(s)로 시작해야 합니다")
        seen.add(feed.id)
        feeds.append(feed)
    if not 0 < settings.story_threshold <= 1:
        raise ConfigError("story_threshold는 0보다 크고 1 이하입니다")
    if not 0 < settings.issue_share <= 1:
        raise ConfigError("issue_share는 0보다 크고 1 이하입니다")
    if settings.issue_min_outlets < 2:
        raise ConfigError("issue_min_outlets는 2 이상입니다")
    if settings.ai_effort not in {"low", "medium", "high", "xhigh", "max"}:
        raise ConfigError("ai_effort는 low, medium, high, xhigh, max 중 하나입니다")
    if settings.ai_daily_limit < 0:
        raise ConfigError("ai_daily_limit는 0 이상입니다")
    if settings.ai_interval_s < 0:
        raise ConfigError("ai_interval_s는 0 이상입니다")
    if settings.min_interval_s > settings.max_interval_s:
        raise ConfigError("min_interval_s가 max_interval_s보다 큽니다")
    return Config(settings=settings, feeds=tuple(feeds))


def load_config(path: str | Path) -> Config:
    text = Path(path).read_text(encoding="utf-8")
    return parse_config(tomllib.loads(text))
