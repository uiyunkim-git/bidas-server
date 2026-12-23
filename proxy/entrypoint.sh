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

# The BIDAS access manager: the folder-permission screens that replace hand
# editing policy JSON in the generic console. Off unless BIDAS_MANAGE=true,
# because HAProxy resolves a backend's address when it parses the config and
# would refuse to start if the container were not there.
MANAGE="${BIDAS_MANAGE:-false}"
# The access manager IS the admin GUI: it answers at ADMIN_PATH. MinIO's
# own console keeps its fixed /minio/ and nothing else, which is also what
# MINIO_BROWSER_REDIRECT_URL says -- one console mount, one base href, so
# its own internal links resolve. With the manager off, ADMIN_PATH redirects
# there rather than proxying a second, differently-based copy of it.
MANAGE_PATH="$ADMIN_PATH"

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
# BIDAS_ADMIN_IPS: individual administrators' addresses, added on top of the
# networks above. The one line to edit when an administrator joins.
ADMIN_ALLOW=$(echo "${BIDAS_ADMIN_ALLOW:-143.248.30.0/24 143.248.31.0/24 143.248.74.0/24 100.64.0.0/10 127.0.0.0/8 172.16.0.0/12} ${BIDAS_ADMIN_IPS:-}" \
    | tr -s ' \t,' '\n' | sed '/^$/d')
for a in $ADMIN_ALLOW; do
    echo "$a" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}(/[0-9]{1,2})?$' || {
        echo "[bidas-proxy] BIDAS_ADMIN_ALLOW/BIDAS_ADMIN_IPS: '$a' is not an IPv4 address or CIDR" >&2
        exit 1
    }
done
ADMIN_ALLOW=$(echo $ADMIN_ALLOW)
echo "[bidas-proxy] /admin allowed from: $ADMIN_ALLOW"

# Hops whose X-Forwarded-For is believed: loopback and the Docker networks the
# edge proxy reaches us over. A client anywhere else that sends its own
# X-Forwarded-For is judged on src, so the header cannot be used to claim an
# allowed address.
TRUSTED_HOPS="${BIDAS_TRUSTED_HOPS:-127.0.0.0/8 172.16.0.0/12}"

# The admin path's last segment, lower-cased, for the bypass-proof match below.
ADMIN_SEG=$(echo "${ADMIN_PATH##*/}" | tr 'A-Z' 'a-z' | sed 's/[^a-z0-9_-]//g')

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

# Backend addresses come from Docker's DNS at run time, not only once at
# start. After a host reboot the containers come up in no particular order,
# and a recreated container (minio, manage) gets a new address; with this the
# proxy follows both instead of needing a restart.
resolvers docker
    nameserver dns 127.0.0.11:53
    resolve_retries 3
    timeout resolve 1s
    timeout retry   1s
    hold valid   10s
    hold other   10s
    hold refused 10s
    hold nx      10s
    hold timeout 10s

defaults
    mode http
    log global
    option httplog
    option http-keep-alive
    option forwardfor
    # NGS objects are large and slow; these are idle timeouts, so a transfer
    # that keeps moving never trips them.
    timeout connect 10s
    # A backend that does not resolve yet starts in maintenance and comes in
    # by itself once its container is up, instead of stopping the proxy.
    default-server init-addr last,libc,none resolvers docker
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
    # /minio/ is deliberately NOT in admin_area: it is MinIO's own console,
    # which every user (on campus or not) signs in to. a3c45ec restricted it
    # while it briefly served the admin console; that was undone.
    acl admin_has_xff req.hdr(X-Forwarded-For) -m found
    acl from_trusted_hop src ${TRUSTED_HOPS}
MANAGE_ACL_PLACEHOLDER
    # The client: the rightmost X-Forwarded-For when the request came through
    # a trusted hop (the edge proxy appends its own), src otherwise.
    http-request set-var(txn.client) src
    http-request set-var(txn.client) req.hdr_ip(X-Forwarded-For,-1) if from_trusted_hop admin_has_xff
    acl admin_ok var(txn.client) -m ip ${ADMIN_ALLOW}
    # The admin restriction is judged on a normalised path - %-decoded twice,
    # lower-cased - and on any segment named like the admin path, so
    # /ADMIN/, /%61dmin/, //admin, /./admin, /x/../admin and /admin;x are all
    # caught, not only the literal prefix that routes to the manager.
    http-request set-var(txn.npath) path,url_dec,url_dec,lower
    # (No backslashes: HAProxy's own parser would eat them, and neither the
    #  manager nor the web server treats "\\" as a path separator.)
    acl admin_any var(txn.npath) -m reg (^|[/;])${ADMIN_SEG}[.[:space:]]*([/;]|\$)
    acl path_dotdot var(txn.npath) -m reg (^|/)[.][.](/|\$)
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
    # HAProxy warns that denying on a literal path match can be dressed
    # around with //, /./, /../ or %-encoding. It cannot be here: the same
    # literal prefix both restricts AND routes. A path that slips past
    # admin_area also slips past is_admin_sub, so it never reaches the
    # manager - it lands on the website, which has nothing of the sort to
    # serve. no-warn records that this was checked, not overlooked.
    # (normalize-uri would be the general cure, but it is still an
    #  experimental directive and this proxy also carries the S3 API.)
    #
    # Signed S3 requests are left alone (they go to MinIO, never the manager,
    # and an object key may well contain an "admin" folder), and so is the
    # MinIO console, whose own API has /minio/api/v1/admin/... routes - unless
    # the path climbs out of /minio/ with "..".
    http-request deny deny_status 403 no-warn if admin_area !admin_ok
    http-request deny deny_status 403 if admin_any !admin_ok !is_s3_hdr !is_s3_qry !is_console_sub
    http-request deny deny_status 403 if admin_any !admin_ok !is_s3_hdr !is_s3_qry path_dotdot

    http-request redirect location /minio/ code 301 if is_console
    http-request redirect location ADMIN_PATH_PLACEHOLDER/ code 301 if is_admin
MANAGE_REDIRECT_PLACEHOLDER
EOF

[ -n "$RULES" ] && echo "$RULES" >> "$CFG"

cat >> "$CFG" <<EOF

    use_backend s3      if is_s3_hdr
    use_backend s3      if is_s3_qry
EOF
[ -n "$BUCKET_RE" ] && echo '    use_backend s3      if is_anon_bucket' >> "$CFG"

cat >> "$CFG" <<EOF
    use_backend console if is_console_sub
MANAGE_ROUTE_PLACEHOLDER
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
    # MinIO's own console -- the one every user signs in to, built into the
    # MinIO server on :9001. (For a while this pointed at the standalone
    # admin console instead, on the mistaken belief that MinIO had stopped
    # shipping its own; it had only stripped the admin screens from it.)
    #
    # Stripped here rather than in the frontend: ACLs are evaluated where they
    # are used, so rewriting the path before use_backend would make the very
    # ACL that selects this backend stop matching. The console is a plain web
    # app, so dropping the prefix is safe - unlike the S3 API, whose path is
    # signed. MINIO_BROWSER_REDIRECT_URL makes it emit <base href="/minio/">
    # so its assets come back through this route.
    http-request set-path %[path,regsub(^/minio/?,/)]
    server console minio:9001 maxconn 512

backend static
    server web static:8080 maxconn 512

MANAGE_BACKEND_PLACEHOLDER
EOF

# The access manager's lines go in only when it is switched on; otherwise the
# placeholders are removed, leaving the config exactly as it was before.
# Asking for the route is not enough: HAProxy resolves a backend address when
# it parses its config, so a route to a container that was never started would
# stop the whole proxy - and with it the website and the S3 API. Check first
# and say so loudly rather than refusing to boot.
# At boot every container starts at once, so give the manager up to 90 s to
# appear before deciding it is not there. (2026-12-23: after a host reboot the
# proxy won this race, checked once, and served /admin/ as a redirect.)
if [ "$MANAGE" = "true" ]; then
    i=0
    until getent hosts manage >/dev/null 2>&1 || [ $i -ge 45 ]; do
        [ $i -eq 0 ] && echo "[bidas-proxy] waiting for the 'manage' container..."
        i=$((i + 1)); sleep 2
    done
fi
if [ "$MANAGE" = "true" ] && ! getent hosts manage >/dev/null 2>&1; then
    echo "[bidas-proxy] WARNING: BIDAS_MANAGE=true but the 'manage' container"
    echo "[bidas-proxy]          is not reachable - is COMPOSE_PROFILES=manage set?"
    echo "[bidas-proxy]          Carrying on without ${MANAGE_PATH}/."
    MANAGE=unreachable
fi

if [ "$MANAGE" = "true" ]; then
    MANAGE_ACL=""
    MANAGE_REDIRECT=""
    MANAGE_ROUTE="    use_backend manage  if is_admin_sub"
    MANAGE_BACKEND="
backend manage
    # Stripped here for the same reason as the console and admin backends: an
    # ACL is evaluated where it is used, so rewriting the path any earlier
    # would stop the ACL that selects this backend from matching. The app is
    # told its public prefix through ADMIN_BASE_PATH, so the links it writes
    # keep the prefix even though its own routes sit at the root.
    http-request set-path %[path,regsub(^${MANAGE_PATH}/?,/)]
    server manage manage:9500 maxconn 64"
    echo "[bidas-proxy] access manager at ${MANAGE_PATH}/"
else
    # No manager: send ADMIN_PATH to the console rather than serving a
    # second copy of it that is based at the wrong prefix.
    MANAGE_ACL=""
    MANAGE_REDIRECT="    http-request redirect location /minio/ code 302 if is_admin_sub"
    MANAGE_ROUTE=""; MANAGE_BACKEND=""
    echo "[bidas-proxy] access manager disabled; ${ADMIN_PATH}/ redirects to /minio/"
fi

# awk, not sed: these values are multi-line, which sed cannot substitute.
for ph in MANAGE_ACL MANAGE_REDIRECT MANAGE_ROUTE MANAGE_BACKEND; do
    eval "value=\$$ph"
    awk -v ph="${ph}_PLACEHOLDER" -v val="$value" '
        $0 == ph { if (val != "") print val; next }
        { print }
    ' "$CFG" > "$CFG.tmp" && mv "$CFG.tmp" "$CFG"
done

sed -i "s#ADMIN_PATH_PLACEHOLDER#${ADMIN_PATH}#g" "$CFG"

echo "[bidas-proxy] admin GUI at ${ADMIN_PATH}/ · MinIO console at /minio/"
echo "[bidas-proxy] configuration generated"
echo "[bidas-proxy] listening on ${HTTP_PORT} (site + console) and ${S3_PORT} (s3 api)"

haproxy -c -f "$CFG" >/dev/null
exec haproxy -W -db -f "$CFG"
