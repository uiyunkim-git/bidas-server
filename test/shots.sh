#!/bin/sh
# Screenshots of the real screens, desktop and phone, into test/out/shots/.
set -eu
cd "$(dirname "$0")/.."
. ./test/.env.test
mkdir -p test/out/shots
docker build -q -t bidas-test-shots:local ./test/shots >/dev/null
exec docker run --rm --network "${COMPOSE_NET:-bidas-test_bidas}" \
    -e MINIO_ROOT_USER="$MINIO_ROOT_USER" \
    -e MINIO_ROOT_PASSWORD="$MINIO_ROOT_PASSWORD" \
    -e MANAGE_URL="http://proxy${BIDAS_MANAGE_PATH:-/manage}" \
    -v "${BIDAS_HOST_ROOT:-$PWD}/test/out/shots:/out" \
    bidas-test-shots:local "$@"
