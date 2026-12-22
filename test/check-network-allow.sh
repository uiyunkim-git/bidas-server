#!/bin/sh
# The access manager is only as private as the proxy rule in front of it.
# Starts a second proxy with the shipped default BIDAS_ADMIN_ALLOW (building
# subnets, tailnet, loopback and Docker only, plus one BIDAS_ADMIN_IPS
# entry) and checks that /admin/ is
# refused from everywhere else - campus included, assets and API included,
# disguised paths included, and before the login form is ever served.
set -eu
cd "$(dirname "$0")/.."
. ./test/.env.test

NET="${COMPOSE_NET:-bidas-test_bidas}"
NAME=bidas-test-proxy-strict
trap 'docker rm -f "$NAME" >/dev/null 2>&1 || true' EXIT

docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" --network "$NET" \
    -e BIDAS_PUBLIC_BUCKETS="" \
    -e BIDAS_MANAGE=true \
    -e BIDAS_ADMIN_IPS="198.51.100.7" \
    -e BIDAS_ADMIN_PATH="${BIDAS_ADMIN_PATH:-/admin}" \
    bidas-proxy:local >/dev/null
sleep 3

fails=0
probe() {   # probe <label> <path> <xff> <expected status, or !status for "anything but">
    got=$(docker run --rm --network "$NET" curlimages/curl:latest \
            -s --path-as-is -o /dev/null -w '%{http_code}' \
            -H "X-Forwarded-For: $3" "http://$NAME$2" || true)
    case "$4" in
        !*) [ "$got" != "${4#!}" ] && [ "$got" != 000 ] && ok=1 || ok=0 ;;
        *)  [ "$got" = "$4" ] && ok=1 || ok=0 ;;
    esac
    if [ "$ok" = 1 ]; then
        printf '  \033[32m✓\033[0m %-34s %s -> %s\n' "$1" "$3" "$got"
    else
        printf '  \033[31m✗\033[0m %-34s %s -> %s (기대 %s)\n' "$1" "$3" "$got" "$4"
        fails=$((fails + 1))
    fi
}

MP="${BIDAS_ADMIN_PATH:-/admin}"
OUT=203.0.113.9      # the internet
CAMPUS=143.248.1.1   # KAIST, but outside the allowed building subnets
echo "관리자 대역 밖에서는 $MP/ 에 닿을 수 없다  (기본값: 건물 대역 3개·tailnet·내부 + 관리자 IP)"
probe "로그인 화면 (외부)"     "$MP/login"          "$OUT"    403
probe "정적 파일 (외부)"       "$MP/static/app.css" "$OUT"    403
probe "사람 목록 (외부)"       "$MP/people"         "$OUT"    403
probe "폴더 목록 API (외부)"   "$MP/tree/user/x"    "$OUT"    403
probe "교내 비관리 IP"         "$MP/login"          "$CAMPUS" 403
probe "교내 비관리 IP, 끝 /"   "$MP/"               "$CAMPUS" 403
probe "연구실 대역 (74)"       "$MP/login"          "143.248.74.61" 200
probe "건물 대역 (31, heart3)" "$MP/login"          "143.248.31.96" 200
probe "건물 대역 (30)"         "$MP/login"          "143.248.30.10" 200
probe "BIDAS_ADMIN_IPS 의 IP"  "$MP/login"          "198.51.100.7" 200
probe "그 옆 IP"               "$MP/login"          "198.51.100.8" 403
probe "tailnet"                "$MP/login"          "100.101.102.103" 200
echo "돌려 쓴 경로도 막힌다  (교내 비관리 IP)"
for p in "/$MP/login" "/.$MP/login" "$(echo "$MP" | tr a-z A-Z)/login" \
         "/%61${MP#/?}/login" "/%2561${MP#/?}/login" "$MP%2Flogin" "$MP;x/login" \
         "/x/..$MP/login" "/minio/..$MP/login" "$MP/./login" "$MP"; do
    probe "$p" "$p" "$CAMPUS" 403
done
echo "나머지는 그대로"
probe "웹사이트"               "/"                  "$OUT"    200
probe "MinIO 콘솔은 밖에서도"  "/minio/login"       "$OUT"    200
probe "콘솔 API의 admin 경로"  "/minio/api/v1/admin/info" "$OUT" '!403'

if [ "$fails" -ne 0 ]; then
    echo "  $fails 개 실패"
    exit 1
fi
echo "  전부 통과"
