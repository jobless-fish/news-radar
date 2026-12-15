#!/usr/bin/env bash
# news-radar 자동 반영 — news-radar-update.timer가 10분마다 root로 부른다.
# GitHub main에 새 커밋이 있으면 받아서 server-setup.sh --update로 다시 설치한다(빈 DB로 시험한 뒤에만 바꿔 낌).
# 실패하면 직전 커밋으로 되돌린다. 새 커밋이 없어도 Caddy import 한 줄이 빠졌으면 다시 붙인다
# (허브 설치 스크립트가 Caddyfile을 새로 쓰면 빠질 수 있다).
# 결과는 /var/lib/news-radar/update-status 에 한 줄로 남는다.
set -uo pipefail

SRC="${NR_SRC:-/opt/news-radar/src}"
STATUS="${NR_VAR:-/var/lib/news-radar}/update-status"

# 이 파일도 git이 바꿀 수 있으니, 사본으로 옮겨 실행한다
if [ -z "${NR_UPDATE_COPY:-}" ]; then
  copy=$(mktemp)
  cp "$0" "$copy"
  NR_UPDATE_COPY="$copy" NR_SRC="$SRC" exec bash "$copy" "$@"
fi
trap 'rm -f "$NR_UPDATE_COPY"' EXIT

note() { printf '%s %s\n' "$(date '+%F %T')" "$*" | tee "$STATUS"; }

if ! git -C "$SRC" fetch -q origin main 2>/dev/null; then
  note "가져오기 실패(인터넷·GitHub 확인), 지금 버전 $(git -C "$SRC" rev-parse --short HEAD) 그대로"
  exit 0
fi
old=$(git -C "$SRC" rev-parse HEAD)
new=$(git -C "$SRC" rev-parse origin/main)
if [ "$old" = "$new" ]; then
  bash "$SRC/deploy/server-setup.sh" --update >/dev/null 2>&1 || true   # 바뀐 것이 없으면 Caddy 줄만 확인한다
  exit 0
fi
git -C "$SRC" reset -q --hard "$new"
if out=$(bash "$SRC/deploy/server-setup.sh" --update 2>&1); then
  note "반영 ${old:0:7} → ${new:0:7}"
else
  git -C "$SRC" reset -q --hard "$old"
  bash "$SRC/deploy/server-setup.sh" --update >/dev/null 2>&1 || true
  note "반영 실패, ${old:0:7}로 되돌림: $(printf '%s' "$out" | tail -2 | tr '\n' ' ' | cut -c1-300)"
  exit 1
fi
