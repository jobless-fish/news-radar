from pathlib import Path

from newsradar.cli import main
from newsradar.config import ConfigError, load_config, parse_config

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_bundled_feeds_toml_is_valid():
    config = load_config(ROOT / "feeds.toml")
    enabled = [f for f in config.feeds if f.enabled]
    assert len(enabled) == 13
    assert {f.id for f in config.feeds if not f.ai_allowed} == {"yna", "hani"}
    assert config.feed("nocut").tz_policy == "utc_label_is_kst"
    assert config.feed("chosun").exclude_paths == ("/jp/",)


@pytest.mark.parametrize("data, message", [
    ({"feeds": [{"id": "A", "outlet": "x", "url": "https://x"}]}, "영문 소문자"),
    ({"feeds": [{"id": "a", "outlet": "x", "url": "https://x"}] * 2}, "중복"),
    ({"feeds": [{"id": "a", "outlet": "x", "url": "https://x", "tz_policy": "kst"}]}, "tz_policy"),
    ({"feeds": [{"id": "a", "outlet": "x", "url": "https://x", "typo": 1}]}, "알 수 없는 항목"),
    ({"settings": {"min_interval_s": 900, "max_interval_s": 600}}, "min_interval_s"),
    ({"feeds": [{"id": "a", "outlet": "x", "url": "https://x", "exclude_paths": ["jp"]}]}, "exclude_paths"),
])
def test_config_errors(data, message):
    with pytest.raises(ConfigError, match=message):
        parse_config(data)


def test_status_and_prune_on_empty_db(tmp_path, capsys):
    db = str(tmp_path / "n.db")
    config = str(ROOT / "feeds.toml")
    assert main(["--config", config, "--db", db, "status"]) == 0
    assert main(["--config", config, "--db", db, "prune", "--dry-run"]) == 0
    assert main(["--config", config, "--db", db, "recent"]) == 0
    out = capsys.readouterr().out
    assert "수집 상태" in out and "지울 예정" in out


def test_missing_config(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "nope.toml"), "status"]) == 2
