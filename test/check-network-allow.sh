#!/bin/sh
# The access manager is only as private as the proxy rule in front of it.
# Starts a second proxy with a restrictive BIDAS_ADMIN_ALLOW and checks that
# /admin/ is refused from outside it - assets and API included, and before
# the login form is ever served.
set -eu
cd "$(dirname "$0")/.."
. ./test/.env.test

NET="${COMPOSE_NET:-bidas-test_bidas}"
NAME=bidas-test-proxy-strict
trap 'docker rm -f "$NAME" >/dev/null 2>&1 || true' EXIT

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" --network "$NET" \
    -e BIDAS_PUBLIC_BUCKETS="" \
    -e BIDAS_ADMIN_PATH=/admin/ \
    -e BIDAS_ADMIN_ALLOW=10.0.0.0/8 \
    -e BIDAS_MANAGE=true \
    -e BIDAS_ADMIN_PATH="${BIDAS_ADMIN_PATH:-/admin}" \
    bidas-proxy:local >/dev/null
sleep 3

fails=0
probe() {   # probe <label> <path> <xff> <expected status>
    got=$(docker run --rm --network "$NET" curlimages/curl:latest \
            -s -o /dev/null -w '%{http_code}' \
            -H "X-Forwarded-For: $3" "http://$NAME$2" || true)
    if [ "$got" = "$4" ]; then
        printf '  \033[32m✓\033[0m %-34s %s -> %s\n' "$1" "$3" "$got"
    else
        printf '  \033[31m✗\033[0m %-34s %s -> %s (기대 %s)\n' "$1" "$3" "$got" "$4"
        fails=$((fails + 1))
    fi
}

MP="${BIDAS_ADMIN_PATH:-/admin}"
echo "허용 대역 밖에서는 /admin/ 에 닿을 수 없다  (allow 10.0.0.0/8)"
probe "로그인 화면"        "$MP/login"          "203.0.113.9" 403
probe "정적 파일"          "$MP/static/app.css" "203.0.113.9" 403
probe "사람 목록"          "$MP/people"         "203.0.113.9" 403
probe "폴더 목록 API"      "$MP/tree/user/x"    "203.0.113.9" 403
probe "허용 대역 안 로그인" "$MP/login"          "10.1.2.3"    200
probe "웹사이트는 그대로"   "/"                  "203.0.113.9" 200
probe "MinIO 콘솔은 밖에서도"  "/minio/login"       "203.0.113.9" 200

if [ "$fails" -ne 0 ]; then
    echo "  $fails 개 실패"
    exit 1
fi
echo "  전부 통과"
