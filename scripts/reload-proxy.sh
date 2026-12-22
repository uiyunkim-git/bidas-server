#!/bin/sh
# Apply a changed proxy setting from .env (BIDAS_ADMIN_IPS, BIDAS_ADMIN_ALLOW,
# throttles...) without dropping a connection.
#
# Renders the config the proxy image would generate from the current .env,
# shows how it differs from the running one, checks it, keeps a copy of the
# old config and .env under backups/, and reloads HAProxy in place (USR2 to
# its master process). Nothing changes if rendering or the check fails.
#
# The running container keeps its old environment until it is next
# recreated; it renders the same config then, from the same .env.
set -eu
cd "$(dirname "$0")/.."
# Another stack: set COMPOSE_PROJECT_NAME / COMPOSE_FILE / COMPOSE_ENV_FILES
# and BIDAS_PROXY_CONTAINER.
C="${BIDAS_PROXY_CONTAINER:-bidas-proxy}"
CFG=/usr/local/etc/haproxy/haproxy.cfg
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT

docker compose build -q proxy
# Run the image's own generator, but print the result instead of starting.
docker compose run --rm --no-deps -T --entrypoint sh proxy -c \
    'sed "s/^exec haproxy.*/exit 0/" /entrypoint.sh > /tmp/e.sh && sh /tmp/e.sh >&2 && cat '"$CFG" \
    > "$tmp/new.cfg" 2> "$tmp/render.log" || {
        cat "$tmp/render.log" >&2; echo "rendering failed; nothing changed" >&2; exit 1; }
grep '/admin allowed from' "$tmp/render.log" || true

docker exec "$C" cat "$CFG" > "$tmp/old.cfg"
if diff -u "$tmp/old.cfg" "$tmp/new.cfg"; then
    echo "running config is already up to date"; exit 0
fi

ts=$(date +%Y%m%d-%H%M%S); b="backups/proxy-$ts"
mkdir -p -m 700 "$b"
cp "$tmp/old.cfg" "$b/haproxy.cfg"; [ -f .env ] && cp .env "$b/env"; chmod 600 "$b"/*

docker cp "$tmp/new.cfg" "$C:/tmp/new.cfg"
docker exec "$C" haproxy -c -q -f /tmp/new.cfg
docker exec "$C" sh -c "cp /tmp/new.cfg $CFG && kill -USR2 1"
sleep 2
docker exec "$C" cmp -s /tmp/new.cfg "$CFG"
echo "reloaded; previous config and .env kept in $b"
