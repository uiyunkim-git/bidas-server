#!/bin/sh
# Generates /etc/nginx/conf.d/default.conf - the static half of the stack.
set -e

#  Where the admin GUI answers; the proxy is told the same thing.
ADMIN_PATH="${BIDAS_ADMIN_PATH:-/admin}"
ADMIN_PATH="/$(echo "$ADMIN_PATH" | sed 's#^/*##; s#/*$##')"

cat > /etc/nginx/snippets-inject.conf <<EOF
    sub_filter_types text/html;
    sub_filter_once  on;
    sub_filter '</body>' '<script src="/js/bidas-integration.js"></script></body>';
    # The menu is copied into every page of the site, and most of those pages
    # live in the /srv/web checkout rather than here, so adding the link to
    # the one page we overlay put it on the home page and nowhere else.
    # Added to the response instead, after the last menu item, on every page.
    # The replacement closes the row it landed in and opens one of its own,
    # so the row the page itself closes afterwards closes ours: the markup
    # balances whether the menu is written on one line or five.
    sub_filter '<a href="about.html">About this Site</a></div>' '<a href="about.html">About this Site</a></div></div><div class="row"><div class="col"><a href="${ADMIN_PATH}/" title="For data managers, inside the KAIST network">Admin</a></div>';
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

    # /srv/web is a git checkout, so repository and build metadata sit beside
    # the site's own files. Do not serve them. (Nuclei scan 2026-09-17, C-2/H-1/M-1)
    # Dot-segments are matched at any depth, not just at the root: /analytics/
    # carries .gitconfig, .gitattributes and .htaccess of its own.
    # .well-known is exempt - ACME challenge path.
    location ~ (?:^|/)\.(?!well-known/) {
        return 404;
    }
    location ~* (?:^|/)(Dockerfile|docker-compose\.ya?ml)$ {
        return 404;
    }
    # Editor and script backups (*.bak-<timestamp> and friends) are working-tree
    # litter that no page links to.
    location ~* (\.(bak|bak-[0-9-]+|old|orig|rej|swp|swo|save|tmp)|~)$ {
        return 404;
    }

    # /srv/web/analytics/owa is a bundled, never-installed copy of Open Web
    # Analytics 1.7.7 (no owa-config.php, only the -dist template). nginx has no
    # PHP handler, so every .php under it is served as source text. No page on
    # the site references it and the edge proxy logged no human request for it -
    # only Oracle BI, VMware CVE and WordPress scanner probes. Serve none of it.
    location ~ ^/analytics(/|$) {
        return 404;
    }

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
