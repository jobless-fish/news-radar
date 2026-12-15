"""상시 서버 설치 스크립트(deploy/server-setup.sh): 시험 모드로 틀 채우기, Caddy import, 되풀이, 걷어 내기.

NR_TEST=1이면 계정·권한·파이썬·systemd·Caddy 검사는 건너뛰고 파일만 만든다.
caddy나 systemd-analyze가 있으면 만든 설정을 실제로 검사한다.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "deploy" / "server-setup.sh"
UNITS = ["news-radar.service", "news-radar-site.service", "news-radar-site.timer",
         "news-radar-update.service", "news-radar-update.timer"]
HUB = "viewops-team.duckdns.org {\n    encode gzip\n    reverse_proxy 127.0.0.1:8765\n}\n"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash가 없음")


def setup(tmp_path, *args, caddyfile=True):
    if caddyfile and not (tmp_path / "Caddyfile").exists():
        (tmp_path / "Caddyfile").write_text(HUB)
    env = {**os.environ, "NR_TEST": "1", "NR_SRC": str(ROOT), "NR_BASE": str(tmp_path / "opt"),
           "NR_VAR": str(tmp_path / "var"), "NR_ETC": str(tmp_path / "etc"), "NR_UNIT_DIR": str(tmp_path / "units"),
           "NR_CADDYFILE": str(tmp_path / "Caddyfile"), "NR_SNIPPET": str(tmp_path / "news-radar.caddy")}
    return subprocess.run(["bash", str(SETUP), *args], env=env, capture_output=True, text=True, check=False,
                          stdin=subprocess.DEVNULL, timeout=60)


def test_setup_fills_templates_and_adds_one_import(tmp_path):
    r = setup(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "https://news.viewops-team.duckdns.org" in r.stdout and "AI 요약: 꺼짐" in r.stdout
    snippet = (tmp_path / "news-radar.caddy").read_text()
    assert "news.viewops-team.duckdns.org {" in snippet and f"root * {tmp_path}/var/www/site" in snippet
    assert "hide .*" in snippet
    # iframe은 포트폴리오 한 곳만: 와일드카드나 다른 출처가 끼면 안 된다
    assert re.findall(r"frame-ancestors ([^;\"]+)", snippet) == ["https://jobless-fish.github.io"]
    for name in UNITS:
        text = (tmp_path / "units" / name).read_text()
        assert not re.search(r"@[A-Z]+@", text), name  # 채우지 않은 자리가 없다
    collector = (tmp_path / "units" / "news-radar.service").read_text()
    assert f'--config "{ROOT}/feeds.toml" --db "{tmp_path}/var/db/news.db" run' in collector
    assert "$${ANTHROPIC_API_KEY:-}" in collector and "MemoryMax=300M" in collector
    site = (tmp_path / "units" / "news-radar-site.service").read_text()
    assert f'site --out "{tmp_path}/var/www/site" --swap --live --cadence 1' in site
    assert (tmp_path / "var" / "db").stat().st_mode & 0o777 == 0o700  # DB 폴더는 웹 서버가 못 읽는다
    assert (tmp_path / "etc" / "domain").read_text().strip() == "news.viewops-team.duckdns.org"

    # 다시 돌려도 import 줄은 하나, 허브 설정은 그대로
    before = (tmp_path / "Caddyfile").read_text()
    assert setup(tmp_path).returncode == 0
    caddyfile = (tmp_path / "Caddyfile").read_text()
    assert caddyfile == before and caddyfile.startswith(HUB)
    assert caddyfile.count(f"import {tmp_path}/news-radar.caddy") == 1

    if shutil.which("caddy"):
        env = {**os.environ, "XDG_DATA_HOME": str(tmp_path / "xdg"), "XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        v = subprocess.run(["caddy", "validate", "--adapter", "caddyfile", "--config", str(tmp_path / "Caddyfile")],
                           capture_output=True, text=True, env=env, timeout=60, check=False)
        assert v.returncode == 0, v.stderr[-500:]
    if shutil.which("systemd-analyze"):
        py = tmp_path / "opt" / "venv" / "bin" / "python"
        py.parent.mkdir(parents=True, exist_ok=True)
        py.symlink_to(shutil.which("python3"))
        v = subprocess.run(["systemd-analyze", "verify", *[str(tmp_path / "units" / u) for u in UNITS]],
                           capture_output=True, text=True, timeout=60, check=False,
                           env={**os.environ, "SYSTEMD_LOG_LEVEL": "warning"})
        assert v.returncode == 0 and not v.stderr.strip(), v.stderr


def test_domain_option_then_remove_and_purge(tmp_path):
    assert setup(tmp_path, "--domain", "news.example.com").returncode == 0
    assert "news.example.com {" in (tmp_path / "news-radar.caddy").read_text()
    assert setup(tmp_path).returncode == 0  # 한 번 정한 주소를 기억한다
    assert "news.example.com {" in (tmp_path / "news-radar.caddy").read_text()

    r = setup(tmp_path, "--remove")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "Caddyfile").read_text().strip() == HUB.strip()
    assert not (tmp_path / "news-radar.caddy").exists()
    assert not any((tmp_path / "units").iterdir())
    assert (tmp_path / "var" / "db").is_dir()  # DB는 남긴다
    assert setup(tmp_path, "--remove", "--purge").returncode == 0
    assert not (tmp_path / "var").exists() and not (tmp_path / "etc").exists()


def test_needs_domain_without_caddy(tmp_path):
    r = setup(tmp_path, caddyfile=False)
    assert r.returncode != 0 and "--domain" in r.stderr
    r = setup(tmp_path, "--domain", "news.example.com", caddyfile=False)
    assert r.returncode == 0 and "Caddy 없음" in r.stdout
