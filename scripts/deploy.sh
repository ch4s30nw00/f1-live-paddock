#!/usr/bin/env bash
# VM에서 실행하는 재배포 스크립트.
#
#   bash scripts/deploy.sh [이전_커밋]
#
# 코드는 이미 받아 둔 상태(git pull / merge 뒤)에서 실행한다. 하는 일:
#   0) 컨테이너의 사용자 번호를 폴더 주인과 맞춘다 (다를 때 한 번, .env 에 적는다)
#   1) DB 사본을 만든다          — 새 버전이 스키마를 바꾸기 전에
#   2) 이미지를 빌드하고 앱을 다시 띄운다 (Caddyfile 이 바뀐 배포면 Caddy 도)
#   3) 새 버전이 정말 떴는지 확인한다 — /api/health 가 지금 커밋을 답할 때까지 기다린다
#   4) 안 뜨면 [이전_커밋]으로 되돌리고 다시 띄운 뒤, 실패(종료 코드 1)로 끝낸다
#
# [이전_커밋]을 주지 않으면 되돌리지 않는다(수동으로 처음 띄울 때).
# 코드를 받는 일을 이 스크립트가 하지 않는 이유: 실행 중인 스크립트 파일이 git pull 로
# 바뀌면 bash 가 엉뚱한 줄부터 이어 읽는다.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

PREV="${1:-}"
WAIT_TRIES="${DEPLOY_WAIT_TRIES:-40}"     # 3초 × 40 = 최대 2분 (첫 시작은 외부 API를 불러 느리다)
WAIT_SLEEP="${DEPLOY_WAIT_SLEEP:-3}"

short() { git rev-parse "$1" | cut -c1-7; }

# 실행 중인 서버가 스스로 밝히는 커밋. 응답이 없거나 정상이 아니면 빈 문자열.
# (앱 포트는 밖으로 열려 있지 않아서 컨테이너 안에서 묻는다. 이미지에 curl 이 없어 파이썬을 쓴다)
running_commit() {
    docker compose exec -T app python -c '
import json, urllib.request
with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=4) as r:
    body = json.load(r)
print((body.get("commit") or "") if body.get("ok") else "")
' 2>/dev/null || true
}

wait_for() {
    local want="$1" got=""
    for _ in $(seq 1 "$WAIT_TRIES"); do
        got="$(running_commit)"
        if [ "$got" = "$want" ]; then return 0; fi
        sleep "$WAIT_SLEEP"
    done
    echo "!! 기다린 커밋 $want, 서버의 답: '${got:-응답 없음}'"
    return 1
}

# 이번 배포로 Caddyfile 이 바뀌는가. Caddy 는 뜰 때 한 번만 설정을 읽고, 파일 하나만 마운트돼 있어서
# git 이 그 파일을 새로 쓰면 떠 있는 컨테이너는 옛 파일을 계속 본다. compose 도 마운트한 파일의
# 내용은 보지 않는다(서비스 정의가 바뀔 때만 새로 만든다) → 바뀌었으면 직접 새로 만들어야 한다.
caddy_changed() { [ -n "$PREV" ] && ! git diff --quiet "$PREV" "$TARGET_SHA" -- Caddyfile; }

# 지금 폴더의 코드로 앱을 다시 띄운다. 코드는 볼륨으로 마운트돼 있어서, 이미지가 그대로면
# (문서만 바뀐 커밋 등) compose 가 컨테이너를 그대로 둔다 → 항상 새로 만든다.
start() {
    docker compose build app || return 1
    if caddy_changed; then
        # 읽지 못하는 설정으로 Caddy 를 다시 띄우면 사이트가 통째로 내려간다 → 띄우기 전에 검사한다
        local out
        if ! out="$(docker compose run --rm --no-deps -T caddy caddy validate --config /etc/caddy/Caddyfile 2>&1)"; then
            echo "!! Caddyfile 을 읽지 못합니다:"
            echo "$out" | tail -n 3
            return 1
        fi
    fi
    docker compose up -d --force-recreate app \
        && docker compose up -d \
        && { ! caddy_changed || docker compose up -d --no-deps --force-recreate caddy; }
}

# 컨테이너는 마운트한 이 폴더에 DB 를 쓴다 → 폴더 주인과 번호가 다르면 DB 를 열지 못해 뜨지 않는다.
# 기본값은 1000 인데 VM 에 따라 첫 사용자가 1001 인 곳이 있다. 실행할 때만 넘기지 않고 .env 에 적는 이유:
# 나중에 `docker compose up -d` 를 직접 쳐도 같은 번호로 떠야 한다. 이미 적힌 번호는 바꾸지 않는다.
match_owner() {
    local uid gid
    uid="$(stat -c %u .)"
    gid="$(stat -c %g .)"
    if [ "$uid" = 1000 ] || grep -qs '^APP_UID=[0-9]' .env; then return 0; fi
    if [ "$uid" = 0 ]; then
        echo "!! 이 폴더의 주인이 root 라서 앱이 DB 를 쓰지 못합니다. 먼저 sudo chown -R 사용자: . 로 바꿔 주세요"
        return 0
    fi
    if [ -f .env ]; then
        sed -i '/^APP_[UG]ID=[[:space:]]*$/d' .env
        if [ -n "$(tail -c 1 .env)" ]; then echo >> .env; fi      # 마지막 줄에 줄바꿈이 없으면 이어 붙지 않게
    fi
    printf 'APP_UID=%s\nAPP_GID=%s\n' "$uid" "$gid" >> .env
    echo "== 폴더 주인에 맞춰 .env 에 APP_UID=$uid, APP_GID=$gid 를 적었습니다"
}

can_roll_back() { [ -n "$PREV" ] && [ "$(short "$PREV")" != "$TARGET" ]; }

TARGET_SHA="$(git rev-parse HEAD)"
TARGET="$(short HEAD)"
echo "== 배포 시작: $TARGET${PREV:+ (이전 $(short "$PREV"))}"

match_owner

# 1) 배포 전 백업. 실패하면 배포하지 않는다 — 안전망 없이 스키마를 바꾸지 않는다.
#    이때 서버는 아직 이전 버전 그대로 돌고 있으므로 폴더의 코드만 되돌려 놓는다
#    (폴더가 통째로 마운트돼 있어, 그대로 두면 다음 재시작 때 새 코드가 올라온다).
if [ -f f1_database.db ]; then
    if ! { docker compose build app \
           && docker compose run --rm --no-deps -T app python backup_db.py --tag predeploy; }; then
        echo "!! 배포 전 백업에 실패해 배포를 멈춥니다 (서버는 이전 버전 그대로입니다)"
        if can_roll_back; then git reset --hard -q "$PREV"; fi
        exit 1
    fi
fi

# 2) + 3)
if start && wait_for "$TARGET"; then
    docker image prune -f >/dev/null || true
    echo "== 배포 완료: $TARGET"
    exit 0
fi

# 4) 새 버전이 뜨지 않았다
echo "!! 새 버전이 정상으로 뜨지 않았습니다. 최근 로그:"
docker compose logs --tail 60 app || true

if can_roll_back; then
    echo "== 이전 커밋 $(short "$PREV") 으로 되돌립니다"
    git reset --hard -q "$PREV"
    if start && wait_for "$(short "$PREV")"; then
        echo "== 되돌리기 완료: $(short "$PREV") 가 다시 떠 있습니다"
    else
        echo "!! 되돌린 버전도 뜨지 않았습니다 — 직접 확인이 필요합니다"
    fi
fi
exit 1
