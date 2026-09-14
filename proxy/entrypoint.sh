#!/bin/sh
# Renders /usr/local/etc/haproxy/haproxy.cfg and starts HAProxy.
set -e

HTTP_PORT="${PROXY_HTTP_PORT:-80}"
S3_PORT="${PROXY_S3_PORT:-9000}"
PUBLIC_BUCKETS="${BIDAS_PUBLIC_BUCKETS:-}"

# Where the admin GUI lives. Normalised to /path (no trailing slash) for the
# ACLs below; the container gets the trailing-slash form for its <base href>.
ADMIN_PATH="${BIDAS_ADMIN_PATH:-/admin/}"
ADMIN_PATH="/$(echo "$ADMIN_PATH" | sed 's#^/*##; s#/*$##')"

# Networks allowed to reach the admin GUI. Everything else gets 403.
#
# The check is on X-Forwarded-For, not on src: behind the reverse proxy every
# request arrives from that proxy's address, so src would let the whole
# internet through. Measured against this deployment, the upstream proxy
# replaces X-Forwarded-For with the address it saw rather than appending to a
# client-supplied one - a request carrying "X-Forwarded-For: 1.2.3.4" arrives
# here as the real client address - so the header cannot be forged from
# outside. The rightmost element is read, which stays correct if that proxy
# ever switches to appending.
#
# A request with no X-Forwarded-For at all never came through that proxy, so
# it is judged on src instead. Reaching the published port from the network
# keeps the real client address, so campus machines going straight to the NAS
# still get in; a request originating on the NAS itself arrives from the
# Docker gateway, which is not in the list, and is refused.
ADMIN_ALLOW="${BIDAS_ADMIN_ALLOW:-143.248.0.0/16}"

# "a b c" -> "a|b|c"
BUCKET_RE=$(echo "$PUBLIC_BUCKETS" | tr -s ' \t\n' '\n' | sed '/^$/d' | sed 's/\./\\./g' | paste -sd '|' -)

# Optional ceilings. HAProxy, unlike nginx, can limit an upload as well as a
# download - bwlim-in is applied to the request body.
LIMIT_RATE="${BIDAS_LIMIT_RATE:-}"
LIMIT_UP="${BIDAS_LIMIT_UPLOAD_RATE:-}"

to_bytes() {   # 60m -> 62914560, plain digits pass through
    case "$1" in
        *[kK]) echo $(( ${1%[kK]} * 1024 )) ;;
        *[mM]) echo $(( ${1%[mM]} * 1024 * 1024 )) ;;
        *[gG]) echo $(( ${1%[gG]} * 1024 * 1024 * 1024 )) ;;
        *) echo "$1" ;;
    esac
}

CFG=/usr/local/etc/haproxy/haproxy.cfg
mkdir -p /usr/local/etc/haproxy

cat > "$CFG" <<EOF
global
    log stdout format raw local0 info
    maxconn 4096
    # Never buffer a request body to disk; stream it straight through.
    tune.bufsize 32768

defaults
    mode http
    log global
    option httplog
    option http-keep-alive
    option forwardfor
    # NGS objects are large and slow; these are idle timeouts, so a transfer
    # that keeps moving never trips them.
    timeout connect 10s
    timeout client  1h
    timeout server  1h
    timeout tunnel  1h
    timeout http-request 60s
    timeout http-keep-alive 120s
EOF

# Filters and their rules belong to a frontend, not to defaults, so collect
# the lines here and emit them into each one.
FILTERS=""
RULES=""
if [ -n "$LIMIT_RATE" ]; then
    FILTERS="$FILTERS
    filter bwlim-out download default-limit $(to_bytes "$LIMIT_RATE") default-period 1s"
    RULES="$RULES
    http-response set-bandwidth-limit download"
    echo "[bidas-proxy] download limit: ${LIMIT_RATE}/s per stream"
fi
if [ -n "$LIMIT_UP" ]; then
    FILTERS="$FILTERS
    filter bwlim-in upload default-limit $(to_bytes "$LIMIT_UP") default-period 1s"
    RULES="$RULES
    http-request set-bandwidth-limit upload"
    echo "[bidas-proxy] upload limit: ${LIMIT_UP}/s per stream"
fi

cat >> "$CFG" <<EOF

# ══ Front door: website + MinIO console + the whole S3 API ══════════════
frontend front
    bind :${HTTP_PORT}
    option httplog${FILTERS}

    # Every S3 call carries a SigV4 signature, in the Authorization header or
    # as X-Amz-Signature in the query string. Nothing a browser sends to this
    # site ever does. That one bit shares a single origin between the website,
    # the console and the S3 API without rewriting any path - which matters,
    # because SigV4 signs the path and any prefix stripped invalidates it.
    acl is_s3_hdr req.hdr(Authorization) -m beg AWS4-HMAC-SHA256
    acl is_s3_qry urlp(X-Amz-Signature) -m found
    acl is_console path /minio
    acl is_console_sub path_beg /minio/
    acl is_admin path ${ADMIN_PATH}
    acl is_admin_sub path_beg ${ADMIN_PATH}/
    acl admin_area path ${ADMIN_PATH}
    acl admin_area path_beg ${ADMIN_PATH}/
    acl admin_has_xff req.hdr(X-Forwarded-For) -m found
    acl admin_xff_ok  req.hdr_ip(X-Forwarded-For,-1) ${ADMIN_ALLOW}
    acl admin_src_ok  src ${ADMIN_ALLOW}
    capture request header X-Forwarded-For len 60
EOF

if [ -n "$BUCKET_RE" ]; then
    printf '    acl is_anon_bucket path_reg ^/(%s)(/|$)\n' "$BUCKET_RE" >> "$CFG"
    echo "[bidas-proxy] anonymous bucket routes: $BUCKET_RE"
else
    echo "[bidas-proxy] no anonymous buckets; all object access must be signed"
fi

cat >> "$CFG" <<'EOF'

    # Refused before the redirect, so a blocked client cannot even learn that
    # the trailing-slash form exists.
    http-request deny deny_status 403 if admin_area admin_has_xff !admin_xff_ok
    http-request deny deny_status 403 if admin_area !admin_has_xff !admin_src_ok

    http-request redirect location /minio/ code 301 if is_console
    http-request redirect location ADMIN_PATH_PLACEHOLDER/ code 301 if is_admin
EOF

[ -n "$RULES" ] && echo "$RULES" >> "$CFG"

cat >> "$CFG" <<EOF

    use_backend s3      if is_s3_hdr
    use_backend s3      if is_s3_qry
EOF
[ -n "$BUCKET_RE" ] && echo '    use_backend s3      if is_anon_bucket' >> "$CFG"

cat >> "$CFG" <<EOF
    use_backend console if is_console_sub
    use_backend admin   if is_admin_sub
    default_backend static

# ══ Plain S3 API root - a signature-detection-free fallback ═════════════
frontend s3_direct
    bind :${S3_PORT}${FILTERS}
EOF
[ -n "$RULES" ] && echo "$RULES" >> "$CFG"

cat >> "$CFG" <<'EOF'
    default_backend s3

backend s3
    # SigV4 signs the Host header and the path - both must reach MinIO
    # byte-for-byte, so nothing here may rewrite either.
    server minio minio:9000 maxconn 2048

backend console
    # Stripped here rather than in the frontend: ACLs are evaluated where they
    # are used, so rewriting the path before use_backend would make the very
    # ACL that selects this backend stop matching.
    #
    # The console is a plain web app, so dropping the prefix is safe - unlike
    # the S3 API, whose path is signed. MINIO_BROWSER_REDIRECT_URL makes it
    # emit <base href="/minio/"> so its assets come back through this route.
    http-request set-path %[path,regsub(^/minio/?,/)]
    server console minio:9001 maxconn 512

backend admin
    # Same reason as the console backend: stripped here, not in the frontend,
    # so the ACL that selects this backend still matches when it is evaluated.
    # CONSOLE_SUBPATH only changes the SPA's <base href>; the server itself
    # still answers at the root, so the prefix has to come off here.
    http-request set-path %[path,regsub(^ADMIN_PATH_PLACEHOLDER/?,/)]
    server console console:9090 maxconn 512

backend static
    server web static:8080 maxconn 512
EOF

sed -i "s#ADMIN_PATH_PLACEHOLDER#${ADMIN_PATH}#g" "$CFG"

echo "[bidas-proxy] admin GUI at ${ADMIN_PATH}/"
echo "[bidas-proxy] configuration generated"
echo "[bidas-proxy] listening on ${HTTP_PORT} (site + console) and ${S3_PORT} (s3 api)"

haproxy -c -f "$CFG" >/dev/null
exec haproxy -W -db -f "$CFG"
