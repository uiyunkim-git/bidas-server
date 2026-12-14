#!/bin/sh
# Install the MinIO client as ./scripts/mc.
#
# This is the ADMIN client: `mc admin user`, `mc admin policy`,
# `mc admin accesskey`, `mc anonymous`. Those have no S3 equivalent and no
# rclone equivalent. Moving data is rclone's job, which is what every screen
# and every page of the site tells people to use.
#
# The binary comes out of the MinIO server image rather than dl.min.io, which
# has answered 410 Gone for the client since at least 2026-12-14. Docker is
# therefore required here.
#
# Kept separate from the host's own `mc`, which on most distributions is GNU
# Midnight Commander - a file manager that shares the name and nothing else.
# This stack never calls a PATH `mc` for that reason; scripts/mc.sh uses the
# binary this script installs, or falls back to the one inside the MinIO image.
#
#   ./scripts/install-mc.sh          # install, or replace an existing copy
#
set -eu
cd "$(dirname "$0")/.."

IMAGE="${MINIO_IMAGE:-minio/minio:latest}"
TMP=scripts/mc.download

if ! command -v docker >/dev/null 2>&1; then
    echo "install-mc: docker is required - the client is extracted from $IMAGE" >&2
    exit 1
fi

echo "install-mc: taking /usr/bin/mc out of $IMAGE"
docker run --rm --entrypoint cat "$IMAGE" /usr/bin/mc > "$TMP"
chmod +x "$TMP"

# Confirm we got MinIO's client and not something else wearing the name.
# mc reports its own argv[0], so the leading word here is the temp filename
# rather than "mc" - match on the " version RELEASE." only MinIO's client
# prints, which is what also tells Midnight Commander apart from it.
VER="$("$TMP" --version 2>&1 | head -1 || true)"
case "$VER" in
    *" version RELEASE."*) ;;
    *)
        rm -f "$TMP"
        echo "install-mc: that is not the MinIO client: $VER" >&2
        exit 1
        ;;
esac

mv -f "$TMP" scripts/mc
echo "install-mc: installed scripts/mc - $(scripts/mc --version | head -1)"
echo "install-mc: use it through ./scripts/mc.sh <args>"
echo "install-mc: for moving data, use rclone - see README.md"
