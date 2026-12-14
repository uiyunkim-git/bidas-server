#!/bin/sh
# Builds the client harness and runs every permission case against the test
# stack. Needs the stack up (docker-compose.test.yml) and test/seed.sh run.
set -eu
cd "$(dirname "$0")/.."
. ./test/.env.test

./test/check-network-allow.sh
echo

docker build -q -t bidas-test-harness:local ./test/harness >/dev/null
exec docker run --rm --network "${COMPOSE_NET:-bidas-test_bidas}" \
    -e MINIO_ROOT_USER="$MINIO_ROOT_USER" \
    -e MINIO_ROOT_PASSWORD="$MINIO_ROOT_PASSWORD" \
    -e MANAGE_URL="http://proxy${BIDAS_MANAGE_PATH:-/manage}" \
    -e S3_URL="http://minio:9000" \
    bidas-test-harness:local "$@"
