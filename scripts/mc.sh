#!/bin/sh
# Run `mc` against this deployment as the root/admin account.
#
#   ./scripts/mc.sh ls bidas
#   ./scripts/mc.sh admin user list bidas
#   ./scripts/mc.sh mirror /volume1/data/fastq/ bidas/array-collection/rna-seq/
#
# Uses ./scripts/mc if present (install it with ./scripts/install-mc.sh),
# otherwise falls back to running mc inside the stack's own image.
#
# Note it never calls a `mc` from PATH: on most distributions - this NAS
# included - that name belongs to GNU Midnight Commander, a file manager
# with nothing to do with object storage. MinIO's own .deb/.rpm packages
# name their binary `mcli` for the same reason.
set -eu
cd "$(dirname "$0")/.."
# shellcheck disable=SC1091
. ./.env

if [ -x ./scripts/mc ]; then
    # Guard against Midnight Commander having been put here by mistake:
    # launching it would swallow the terminal instead of failing.
    if ! ./scripts/mc --version 2>&1 | head -1 | grep -q ' version RELEASE\.'; then
        echo "mc.sh: ./scripts/mc is not the MinIO client:" >&2
        ./scripts/mc --version 2>&1 | head -1 | sed 's/^/  /' >&2
        echo "mc.sh: re-install it with ./scripts/install-mc.sh" >&2
        exit 1
    fi

    MC_CONFIG_DIR="$PWD/scripts/.mc"
    export MC_CONFIG_DIR
    ./scripts/mc alias set bidas "http://localhost:${BIDAS_S3_PORT}" \
        "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
    exec ./scripts/mc "$@"
fi

exec docker run --rm -i \
    --network "${COMPOSE_PROJECT_NAME:-bidas}_bidas" \
    --entrypoint /bin/sh \
    -v "$PWD/seed:/seed" \
    "${MINIO_IMAGE:-minio/minio:latest}" \
    -c "mc alias set bidas http://minio:9000 '$MINIO_ROOT_USER' '$MINIO_ROOT_PASSWORD' >/dev/null && mc $*"
