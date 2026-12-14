/*
 * bidas-manual.js — fills in the parts of manual.html (downloading) and
 * upload.html (depositing) that depend on how this deployment is actually
 * configured: the endpoint, the region, the bucket table and the console
 * link. The commands themselves are written out on the pages, in rclone,
 * which is the one client BIDAS documents.
 *
 * Placeholders are plain class names: every element with class
 * "js-s3-endpoint" gets the endpoint, and so on. A page uses the ones it
 * needs and ignores the rest.
 */
(function () {
    'use strict';

    function setAll(selector, value) {
        var nodes = document.querySelectorAll(selector);
        for (var i = 0; i < nodes.length; i++) { nodes[i].textContent = value; }
    }

    function render(cfg) {
        var base = (cfg.publicUrl || window.location.origin).replace(/\/$/, '');
        var s3 = cfg.s3Port ? base + ':' + cfg.s3Port : base;
        var region = cfg.region || 'us-east-1';
        var buckets = cfg.buckets || [];

        setAll('.js-s3-endpoint', base);
        setAll('.js-s3-endpoint-alt', s3);
        setAll('.js-region', region);
        setAll('.js-region-plain', region);

        var rows = document.querySelector('.js-bucket-rows');
        if (rows) {
            rows.innerHTML = '';
            buckets.forEach(function (b) {
                var tr = document.createElement('tr');

                var name = document.createElement('td');
                var code = document.createElement('code');
                code.textContent = b.name;
                name.appendChild(code);

                var access = document.createElement('td');
                var badge = document.createElement('span');
                badge.className = 'badge badge-' + (b.public ? 'warning' : 'secondary');
                badge.textContent = b.public ? 'anonymous' : 'private';
                access.appendChild(badge);
                access.appendChild(document.createTextNode(
                    b.public ? '  open to anyone' : '  sign-in required'));

                tr.appendChild(name);
                tr.appendChild(access);
                rows.appendChild(tr);
            });
        }

        var links = document.querySelectorAll('.js-console-link');
        for (var i = 0; i < links.length; i++) {
            links[i].href = cfg.consolePath || '/minio/';
        }
    }

    function init() {
        fetch('minio.json', { cache: 'no-store' })
            .then(function (res) { return res.ok ? res.json() : Promise.reject(new Error('HTTP ' + res.status)); })
            .then(render)
            .catch(function () {
                // The bootstrap container has not written minio.json yet; fall back
                // to the current origin so the page is still usable.
                render({ publicUrl: window.location.origin, buckets: [] });
            });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
