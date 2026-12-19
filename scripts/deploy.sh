#!/usr/bin/env bash
# VM에서 실행하는 재배포 스크립트.
#
#   bash scripts/deploy.sh [이전_커밋]
#
# 코드는 이미 받아 둔 상태(git pull / merge 뒤)에서 실행한다. 하는 일:
#   1) DB 사본을 만든다          — 새 버전이 스키마를 바꾸기 전에
#   2) 이미지를 빌드하고 앱을 다시 띄운다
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

# 지금 폴더의 코드로 앱을 다시 띄운다. 코드는 볼륨으로 마운트돼 있어서, 이미지가 그대로면
# (문서만 바뀐 커밋 등) compose 가 컨테이너를 그대로 둔다 → 항상 새로 만든다.
start() {
    docker compose build app \
        && docker compose up -d --force-recreate app \
        && docker compose up -d           # 나머지(Caddy)는 설정이 바뀐 경우에만 다시 뜬다
}

can_roll_back() { [ -n "$PREV" ] && [ "$(short "$PREV")" != "$TARGET" ]; }

TARGET="$(short HEAD)"
echo "== 배포 시작: $TARGET${PREV:+ (이전 $(short "$PREV"))}"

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
