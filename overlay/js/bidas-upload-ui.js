/*
 * bidas-upload-ui.js - wires the upload form on upload.html to BidasUpload.
 */
(function () {
    'use strict';

    var $ = function (id) { return document.getElementById(id); };
    if (!$('up-go')) { return; }   // not this page

    var cfg = { region: 'us-east-1', buckets: [] };
    var running = null;

    function fmt(n) {
        var u = ['B', 'KiB', 'MiB', 'GiB', 'TiB'], i = 0;
        while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
        return (i === 0 ? n : n.toFixed(1)) + ' ' + u[i];
    }

    function refreshButton() {
        var ready = $('up-access').value && $('up-secret').value &&
                    $('up-bucket').value && $('up-files').files.length &&
                    window.isSecureContext;
        $('up-go').disabled = !ready || !!running;
    }

    ['up-access', 'up-secret', 'up-prefix'].forEach(function (id) {
        $(id).addEventListener('input', refreshButton);
    });
    $('up-files').addEventListener('change', refreshButton);
    $('up-bucket').addEventListener('change', refreshButton);

    if (!window.isSecureContext) {
        var warn = document.querySelector('.js-upload-insecure');
        if (warn) { warn.style.display = ''; }
    }

    fetch('minio.json', { cache: 'no-store' })
        .then(function (r) { return r.json(); })
        .then(function (c) {
            cfg.region = c.region || 'us-east-1';
            (c.buckets || []).forEach(function (b) {
                var o = document.createElement('option');
                o.value = b.name; o.textContent = b.name;
                $('up-bucket').appendChild(o);
            });
            refreshButton();
        })
        .catch(function () { /* leave the select empty; the page still explains mc */ });

    function row(file) {
        var wrap = document.createElement('div');
        wrap.className = 'mb-2';
        wrap.innerHTML =
            '<div class="d-flex justify-content-between"><small class="text-truncate me-2"></small>' +
            '<small class="text-muted text-nowrap"></small></div>' +
            '<div class="progress" style="height:4px"><div class="progress-bar" style="width:0%"></div></div>';
        wrap.querySelector('small').textContent = file.name;
        $('up-list').appendChild(wrap);
        return {
            status: wrap.querySelectorAll('small')[1],
            bar: wrap.querySelector('.progress-bar')
        };
    }

    $('up-go').addEventListener('click', function () {
        var files = Array.prototype.slice.call($('up-files').files);
        if (!files.length) { return; }

        var prefix = $('up-prefix').value.replace(/^\/+/, '');
        if (prefix && !/\/$/.test(prefix)) { prefix += '/'; }

        var conf = {
            bucket: $('up-bucket').value,
            region: cfg.region,
            accessKey: $('up-access').value.trim(),
            secretKey: $('up-secret').value
        };

        $('up-list').innerHTML = '';
        var ui = files.map(row);
        var ctrl = new AbortController();
        running = ctrl;
        $('up-cancel').style.display = '';
        refreshButton();

        var done = 0, failed = 0, next = 0;
        var totalBytes = files.reduce(function (a, f) { return a + f.size; }, 0);
        var doneBytes = [];

        function summary() {
            var moved = doneBytes.reduce(function (a, b) { return a + (b || 0); }, 0);
            $('up-summary').textContent =
                done + '/' + files.length + ' done' +
                (failed ? ', ' + failed + ' failed' : '') +
                ' - ' + fmt(moved) + ' of ' + fmt(totalBytes);
        }

        function worker() {
            var i = next++;
            if (i >= files.length) { return Promise.resolve(); }
            var f = files[i], u = ui[i];
            u.status.textContent = 'uploading';
            return window.BidasUpload
                .uploadFile(conf, f, prefix + f.name, function (loaded) {
                    doneBytes[i] = loaded;
                    u.bar.style.width = (f.size ? (loaded / f.size * 100) : 100).toFixed(1) + '%';
                    summary();
                }, ctrl.signal)
                .then(function () {
                    done++;
                    u.status.textContent = fmt(f.size);
                    u.bar.classList.add('bg-success');
                })
                .catch(function (err) {
                    failed++;
                    u.status.textContent = 'failed';
                    u.status.title = String(err.message || err);
                    u.bar.classList.add('bg-danger');
                })
                .then(function () { summary(); return worker(); });
        }

        var workers = [];
        for (var w = 0; w < Math.min(window.BidasUpload.FILE_PARALLEL, files.length); w++) {
            workers.push(worker());
        }
        Promise.all(workers).then(function () {
            running = null;
            $('up-cancel').style.display = 'none';
            refreshButton();
            summary();
        });
    });

    $('up-cancel').addEventListener('click', function () {
        if (running) { running.abort(); }
    });
})();
