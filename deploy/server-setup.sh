#!/usr/bin/env bash
# news-radar를 이미 Caddy가 도는 우분투 서버(예: 뷰엉이 허브 서버)에 얹는다. root로 실행한다.
#
#   sudo git clone https://github.com/jobless-fish/news-radar.git /opt/news-radar/src
#   sudo bash /opt/news-radar/src/deploy/server-setup.sh
#
# 하는 일 (여러 번 실행해도 안전하다):
#   1) 계정 newsradar(로그인 없음)와 폴더: /opt/news-radar(코드·파이썬, root), /var/lib/news-radar(DB·화면 파일),
#      /etc/news-radar(AI 키 ai.env, root만 읽음)
#   2) 전용 파이썬 3.12: uv로 따로 받는다. 서버 기본 파이썬(우분투 22.04 = 3.10)과 허브 파이썬은 건드리지 않는다.
#      새로 설치한 것은 빈 DB로 화면 만들기까지 시험한 뒤에만 바꿔 낀다.
#   3) systemd: news-radar(수집, 계속 돈다), news-radar-site.timer(화면 파일 1분마다),
#      news-radar-update.timer(GitHub main을 10분마다 받아 반영, 실패하면 되돌림)
#      CPU 50%·메모리 300MB 상한과 낮은 우선순위로 같은 서버의 허브를 방해하지 않게 한다.
#   4) Caddy: /etc/caddy/news-radar.caddy를 두고 Caddyfile 끝에 import 한 줄을 붙인다.
#      검사(caddy validate)를 통과할 때만 다시 읽고, 실패하면 원래대로 되돌린다. 허브 설정은 고치지 않는다.
#
# 옵션
#   --domain 주소   화면 주소 (기본: Caddyfile의 허브 주소 앞에 news.를 붙인 것)
#   --set-key       AI 키를 다시 넣는다 (입력은 화면에 보이지 않는다. 비워 두면 키를 지운다)
#   --no-autoupdate 자동 반영 타이머를 켜지 않는다
#   --update        자동 반영이 부른다: 묻지 않고, 바뀐 것만 다시 설치한다
#   --remove        서비스·Caddy 설정을 걷어 낸다 (DB와 코드는 남긴다). --purge를 더하면 모두 지운다
#
# 시험(tests/test_deploy.py): NR_* 환경 변수로 경로를 바꾸고 NR_TEST=1이면 계정·권한·파이썬·systemd·Caddy 검사는 건너뛴다.
set -uo pipefail

SRC="${NR_SRC:-$(cd "$(dirname "$0")/.." && pwd)}"
BASE="${NR_BASE:-/opt/news-radar}"
VAR="${NR_VAR:-/var/lib/news-radar}"
ETC="${NR_ETC:-/etc/news-radar}"
UNIT_DIR="${NR_UNIT_DIR:-/etc/systemd/system}"
CADDYFILE="${NR_CADDYFILE:-/etc/caddy/Caddyfile}"
SNIP="${NR_SNIPPET:-/etc/caddy/news-radar.caddy}"
TEST="${NR_TEST:-}"
NUSER=newsradar
PYVER=3.12
UV_PIN="uv==0.13.15"
PY="$BASE/venv/bin/python"
UNITS="news-radar.service news-radar-site.service news-radar-site.timer news-radar-update.service news-radar-update.timer"

MODE=setup DOMAIN="" SET_KEY="" AUTOUPDATE=on PURGE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --set-key) SET_KEY=1; shift ;;
    --no-autoupdate) AUTOUPDATE=off; shift ;;
    --update) MODE=update; shift ;;
    --remove) MODE=remove; shift ;;
    --purge) PURGE=1; shift ;;
    *) echo "모르는 옵션: $1" >&2; exit 2 ;;
  esac
done

say() { printf '%s\n' "$*"; }
die() { printf '실패: %s\n' "$*" >&2; exit 1; }
run_systemctl() { [ -n "$TEST" ] || systemctl "$@"; }
CODE_CHANGED=0 UNITS_CHANGED=0 CADDY_OK="" VENV_OK=""

check_root() {
  [ -n "$TEST" ] && return 0
  [ "$(id -u)" = 0 ] || die "root로 실행하세요: sudo bash $0"
  command -v git >/dev/null || die "git이 없습니다"
  command -v python3 >/dev/null || die "python3이 없습니다"
  [ -f "$SRC/feeds.toml" ] && [ -d "$SRC/newsradar" ] || die "$SRC에 news-radar 저장소가 없습니다"
}

# 허브 주소: Caddyfile의 첫 사이트 주소 (dash.·news.로 시작하는 것은 뺀다). 한 번 정하면 $ETC/domain에 남긴다
pick_domain() {
  if [ -z "$DOMAIN" ] && [ -f "$ETC/domain" ]; then DOMAIN=$(head -1 "$ETC/domain"); fi
  if [ -z "$DOMAIN" ] && [ -f "$CADDYFILE" ]; then
    local hub
    hub=$(sed -nE 's#^(https?://)?([a-z0-9][a-z0-9.-]*\.[a-z]{2,})(:[0-9]+)?[[:space:]]*\{[[:space:]]*$#\2#p' "$CADDYFILE" \
          | grep -vE '^(dash|news)\.' | head -1)
    [ -n "$hub" ] && DOMAIN="news.$hub"
  fi
  printf '%s' "$DOMAIN" | grep -qE '^[a-z0-9][a-z0-9.-]*\.[a-z]{2,}$' \
    || die "화면 주소를 정하지 못했습니다. --domain news.예시.duckdns.org 처럼 주세요"
  printf '%s\n' "$DOMAIN" > "$ETC/domain"
}

step_dirs() {
  if [ -z "$TEST" ] && ! id "$NUSER" >/dev/null 2>&1; then
    useradd --system --home-dir "$VAR" --no-create-home --shell /usr/sbin/nologin "$NUSER" || die "계정 $NUSER를 만들지 못했습니다"
  fi
  install -d -m 755 "$BASE" "$ETC" "$VAR" "$VAR/db" "$VAR/www"
  chmod 700 "$VAR/db"
  if [ -z "$TEST" ]; then
    chown root:root "$BASE" "$ETC"
    chown "$NUSER:$NUSER" "$VAR" "$VAR/db" "$VAR/www"
  fi
}

# AI 키: 처음 설치할 때(또는 --set-key) 묻는다. 화면에 보이지 않게 받고, 어디에도 출력하지 않는다
step_key() {
  [ "$MODE" = update ] && return 0
  if [ -f "$ETC/ai.env" ] && [ -z "$SET_KEY" ]; then return 0; fi
  if [ ! -t 0 ]; then
    [ -n "$SET_KEY" ] && die "--set-key는 터미널에서 실행하세요"
    return 0
  fi
  local key=""
  say "Anthropic API 키를 붙여 넣고 엔터 (화면에 보이지 않습니다. 비워 두면 AI 요약 없이 수집만 합니다):"
  IFS= read -rs key || key=""
  say ""
  if [ -z "$key" ]; then
    rm -f "$ETC/ai.env"; say "  AI 키 없음: 수집·이슈 판정만 합니다. 나중에 --set-key로 넣을 수 있습니다."
    return 0
  fi
  printf '%s' "$key" | grep -qE '^[A-Za-z0-9_-]{20,}$' || die "키 모양이 이상합니다(공백이나 따옴표가 섞였는지 확인)"
  (umask 077; printf 'ANTHROPIC_API_KEY=%s\n' "$key" > "$ETC/ai.env.new") && mv "$ETC/ai.env.new" "$ETC/ai.env"
  [ -n "$TEST" ] || chown root:root "$ETC/ai.env"
  chmod 600 "$ETC/ai.env"
  key=""
  say "  AI 키를 $ETC/ai.env 에 넣었습니다 (root만 읽음)."
}

# 전용 파이썬: 지금 커밋으로 아직 설치하지 않았을 때만 새로 만든다. 빈 DB로 화면 만들기까지 해 보고 바꿔 낀다
step_venv() {
  local commit pins
  commit=$(git -C "$SRC" rev-parse HEAD 2>/dev/null || echo unknown)
  pins="$commit|$PYVER|$UV_PIN"
  if [ -x "$PY" ] && [ "$(cat "$BASE/venv/.pins" 2>/dev/null)" = "$pins" ]; then VENV_OK=ok; return 0; fi
  if [ -n "$TEST" ]; then VENV_OK=skip; return 0; fi
  local uv="$BASE/uvtool/bin/uv"
  if ! "$uv" --version 2>/dev/null | grep -qF "${UV_PIN#uv==}"; then
    rm -rf "$BASE/uvtool"
    if ! python3 -m venv "$BASE/uvtool" >/dev/null 2>&1; then
      rm -rf "$BASE/uvtool"
      if ! { apt-get install -y python3-venv && python3 -m venv "$BASE/uvtool"; } >/dev/null 2>&1; then
        VENV_OK="uv를 설치할 가상 환경을 만들지 못함(python3-venv)"; return 1
      fi
    fi
    "$BASE/uvtool/bin/pip" install -q --disable-pip-version-check "$UV_PIN" >/dev/null 2>&1 \
      || { VENV_OK="uv를 설치하지 못함(인터넷 확인)"; return 1; }
  fi
  export UV_PYTHON_INSTALL_DIR="$BASE/python" UV_CACHE_DIR="$BASE/.uvcache" UV_NO_PROGRESS=1
  local smoke
  smoke=$(mktemp -d)
  rm -rf "$BASE/venv.new"
  if ! { "$uv" venv -q --relocatable --python "$PYVER" --python-preference only-managed "$BASE/venv.new" \
         && "$uv" pip install -q --compile-bytecode --python "$BASE/venv.new/bin/python" "${SRC}[ai]" \
         && "$BASE/venv.new/bin/python" -m newsradar --config "$SRC/feeds.toml" --db "$smoke/smoke.db" \
              site --out "$smoke/site" --swap --live --cadence 1; } >"$smoke/log" 2>&1; then
    VENV_OK="파이썬 $PYVER·패키지 설치나 시험에 실패: $(tail -3 "$smoke/log" | tr '\n' ' ' | cut -c1-300)"
    rm -rf "$BASE/venv.new" "$BASE/.uvcache" "$smoke"
    return 1
  fi
  rm -rf "$smoke"
  printf '%s' "$pins" > "$BASE/venv.new/.pins"
  rm -rf "$BASE/venv.old"
  [ -d "$BASE/venv" ] && mv "$BASE/venv" "$BASE/venv.old"
  mv "$BASE/venv.new" "$BASE/venv"
  rm -rf "$BASE/venv.old" "$BASE/.uvcache"
  chown -R root:root "$BASE/venv" "$BASE/python" "$BASE/uvtool"
  chmod -R go-w,a+rX "$BASE/venv" "$BASE/python"
  VENV_OK=ok; CODE_CHANGED=1
}

render() {  # 틀 파일의 @...@를 채운다
  sed -e "s|@SRC@|$SRC|g" -e "s|@VAR@|$VAR|g" -e "s|@ETC@|$ETC|g" -e "s|@PY@|$PY|g" -e "s|@DOMAIN@|$DOMAIN|g" "$1"
}

step_units() {
  local u tmp
  install -d "$UNIT_DIR"
  for u in $UNITS; do
    tmp=$(mktemp)
    render "$SRC/deploy/server/$u" > "$tmp"
    if ! cmp -s "$tmp" "$UNIT_DIR/$u"; then
      install -m 644 "$tmp" "$UNIT_DIR/$u"; UNITS_CHANGED=1
    fi
    rm -f "$tmp"
  done
  [ "$UNITS_CHANGED" = 1 ] && run_systemctl daemon-reload
  run_systemctl enable --now news-radar.service news-radar-site.timer >/dev/null 2>&1 \
    || die "서비스를 켜지 못했습니다: journalctl -u news-radar 확인"
  if [ "$AUTOUPDATE" = on ]; then
    run_systemctl enable --now news-radar-update.timer >/dev/null 2>&1 || say "  자동 반영 타이머를 켜지 못했습니다"
  elif [ "$MODE" = setup ]; then
    run_systemctl disable --now news-radar-update.timer >/dev/null 2>&1 || true
  fi
  # 코드나 서비스 정의가 바뀌었으면 수집기를 다시 띄운다(진행 중인 한 바퀴는 마치고 끝난다)
  if [ "$CODE_CHANGED" = 1 ] || [ "$UNITS_CHANGED" = 1 ]; then run_systemctl restart news-radar.service; fi
  run_systemctl start --no-block news-radar-site.service  # 첫 화면을 바로 만든다
}

# Caddy: 조각 파일을 두고 import 한 줄을 붙인다. 검사를 통과할 때만 다시 읽고, 실패하면 되돌린다
step_caddy() {
  if [ ! -f "$CADDYFILE" ] || { [ -z "$TEST" ] && ! command -v caddy >/dev/null 2>&1; }; then
    CADDY_OK="Caddy 없음: 화면 파일은 $VAR/www/site 에 만들어집니다"; return 0
  fi
  local tmp bak_cf="" bak_snip="" changed=0 line="import $SNIP"
  tmp=$(mktemp)
  render "$SRC/deploy/server/caddy-news-radar.caddy" > "$tmp"
  if ! cmp -s "$tmp" "$SNIP"; then
    if [ -f "$SNIP" ]; then bak_snip=$(mktemp); cp "$SNIP" "$bak_snip"; fi
    install -m 644 "$tmp" "$SNIP"; changed=1
  fi
  rm -f "$tmp"
  if ! grep -qxF "$line" "$CADDYFILE"; then
    bak_cf=$(mktemp); cp "$CADDYFILE" "$bak_cf"
    printf '\n%s\n' "$line" >> "$CADDYFILE"; changed=1
  fi
  if [ "$changed" = 0 ]; then CADDY_OK=ok; rm -f "$bak_cf" "$bak_snip"; return 0; fi
  local out=""
  if [ -n "$TEST" ] || out=$(caddy validate --config "$CADDYFILE" --adapter caddyfile 2>&1); then
    if [ -z "$TEST" ] && ! systemctl reload caddy; then
      CADDY_OK="Caddy 다시 읽기 실패: journalctl -u caddy 확인"
    else
      CADDY_OK=ok
    fi
  else
    if [ -n "$bak_cf" ]; then cp "$bak_cf" "$CADDYFILE"; fi
    if [ -n "$bak_snip" ]; then cp "$bak_snip" "$SNIP"; else rm -f "$SNIP"; fi
    CADDY_OK="설정 검사 실패로 되돌림(허브는 그대로): $(printf '%s' "$out" | grep -iE 'error' | tail -1 | cut -c1-200)"
  fi
  rm -f "$bak_cf" "$bak_snip"
}

do_remove() {
  local u
  for u in $UNITS; do run_systemctl disable --now "$u" >/dev/null 2>&1 || true; rm -f "$UNIT_DIR/$u"; done
  run_systemctl daemon-reload
  if [ -f "$CADDYFILE" ] && grep -qxF "import $SNIP" "$CADDYFILE"; then
    local bak; bak=$(mktemp); cp "$CADDYFILE" "$bak"
    grep -vxF "import $SNIP" "$bak" > "$CADDYFILE"
    if [ -z "$TEST" ]; then
      if caddy validate --config "$CADDYFILE" --adapter caddyfile >/dev/null 2>&1; then systemctl reload caddy || true
      else cp "$bak" "$CADDYFILE"; say "Caddy 검사에 실패해 Caddyfile은 그대로 두었습니다"; fi
    fi
    rm -f "$bak"
  fi
  rm -f "$SNIP"
  rm -rf "$BASE/venv" "$BASE/venv.new" "$BASE/python" "$BASE/uvtool" "$BASE/.uvcache"
  if [ -n "$PURGE" ]; then
    rm -rf "$VAR" "$ETC"
    [ -z "$TEST" ] && { userdel "$NUSER" >/dev/null 2>&1 || true; }
    say "news-radar를 지웠습니다 (DB·AI 키 포함). 코드 폴더 $SRC 는 직접 지우세요."
  else
    say "news-radar 서비스와 Caddy 설정을 걷어 냈습니다. DB($VAR)와 AI 키($ETC)는 남겼습니다(--purge로 모두 지움)."
  fi
}

main() {
  check_root
  if [ "$MODE" = remove ]; then do_remove; return 0; fi
  install -d -m 755 "$ETC"
  pick_domain
  step_dirs
  step_key
  if ! step_venv; then
    [ -x "$PY" ] || die "$VENV_OK"
    say "  새 버전 설치는 실패해 지금 버전을 그대로 씁니다: $VENV_OK"
    [ "$MODE" = update ] && return 1
  fi
  step_units
  step_caddy
  say ""
  say "news-radar: https://$DOMAIN"
  say "  수집기: ${TEST:+(시험) }systemctl status news-radar   기록: journalctl -u news-radar -f"
  say "  화면 파일: $VAR/www/site (1분마다)   AI 요약: $([ -f "$ETC/ai.env" ] && echo '켜짐(15분마다)' || echo '꺼짐 (--set-key로 켬)')"
  say "  자동 반영: $AUTOUPDATE   Caddy: $CADDY_OK   파이썬: $VENV_OK"
}

main
