#!/bin/sh
# UI QA: interaction, overflow at five widths, accessible names, duplicate ids,
# WCAG AA contrast, console errors and dead links. Needs the test stack up.
set -eu
cd "$(dirname "$0")/.."
. ./test/.env.test
docker build -q -t bidas-test-qa:local ./test/qa >/dev/null
exec docker run --rm --network "${COMPOSE_NET:-bidas-test_bidas}" \
    -e MINIO_ROOT_USER="$MINIO_ROOT_USER" \
    -e MINIO_ROOT_PASSWORD="$MINIO_ROOT_PASSWORD" \
    -e MANAGE_URL="http://proxy${BIDAS_MANAGE_PATH:-/manage}" \
    bidas-test-qa:local "$@"
