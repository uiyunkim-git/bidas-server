#!/bin/sh
# Install the MinIO client as ./scripts/mc.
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

case "$(uname -m)" in
    x86_64|amd64)  ARCH=amd64 ;;
    aarch64|arm64) ARCH=arm64 ;;
    *) echo "install-mc: unsupported architecture $(uname -m)" >&2; exit 1 ;;
esac

URL="https://dl.min.io/client/mc/release/linux-${ARCH}/mc"
TMP=scripts/mc.download

echo "install-mc: fetching $URL"
curl -fsSL --retry 3 -o "$TMP" "$URL"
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
        echo "install-mc: that download is not the MinIO client: $VER" >&2
        exit 1
        ;;
esac

mv -f "$TMP" scripts/mc
echo "install-mc: installed scripts/mc - $(scripts/mc --version | head -1)"
echo "install-mc: use it through ./scripts/mc.sh <args>"
