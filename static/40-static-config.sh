#!/bin/sh
# Generates /etc/nginx/conf.d/default.conf - the static half of the stack.
set -e

cat > /etc/nginx/snippets-inject.conf <<'EOF'
    sub_filter_types text/html;
    sub_filter_once  on;
    sub_filter '</body>' '<script src="/js/bidas-integration.js"></script></body>';
EOF
mkdir -p /etc/nginx/snippets
mv /etc/nginx/snippets-inject.conf /etc/nginx/snippets/inject.conf

cat > /etc/nginx/conf.d/default.conf <<'EOF'
server {
    listen 8080;
    server_name _;

    absolute_redirect off;
    server_tokens off;
    index index.html;
    access_log /var/log/nginx/access.log;

    # Files in /srv/overlay shadow the git checkout in /srv/web. The directory
    # index needs its own pair of locations: try_files cannot probe "/" against
    # two roots without risking an internal redirect loop.
    location = / {
        root /srv/overlay;
        include /etc/nginx/snippets/inject.conf;
        try_files /index.html @web_index;
    }

    location @web_index {
        root /srv/web;
        include /etc/nginx/snippets/inject.conf;
        try_files /index.html =404;
    }

    location / {
        root /srv/overlay;
        include /etc/nginx/snippets/inject.conf;
        try_files $uri @web;
    }

    location @web {
        root /srv/web;
        include /etc/nginx/snippets/inject.conf;
        try_files $uri $uri/index.html =404;
    }

    gzip on;
    gzip_types text/plain text/css text/javascript application/javascript application/json image/svg+xml;
    gzip_min_length 1024;
}
EOF

echo "[bidas-static] configuration generated"
