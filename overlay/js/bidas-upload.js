/*
 * bidas-upload.js - browser uploads straight to the S3 API.
 *
 * MinIO's own console upload does not work on this deployment: it answers 200
 * and stores a zero-byte object, at every size, with the proxy bypassed
 * entirely. github.com/minio/console is gone and the server is archived at
 * RELEASE.2025-09-07, so there is no fix to wait for. This replaces it.
 *
 * The S3 API is served from this same origin (nginx/HAProxy routes on the
 * presence of a SigV4 signature), so there is no CORS to arrange and every
 * response header - ETag included - is readable. Requests are signed here in
 * the browser with WebCrypto, which needs a secure context: HTTPS, or
 * localhost. x-amz-content-sha256 is UNSIGNED-PAYLOAD, so a 200 GB file never
 * has to be hashed before it can start moving.
 */
(function () {
    'use strict';

    var PART_SIZE      = 64 * 1024 * 1024;  // 64 MiB, well over the 5 MiB floor
    var SINGLE_MAX     = 64 * 1024 * 1024;  // above this, go multipart
    var PART_PARALLEL  = 3;                 // parts in flight per file
    var FILE_PARALLEL  = 2;                 // files in flight
    var UNSIGNED       = 'UNSIGNED-PAYLOAD';

    var enc = new TextEncoder();

    function hex(buf) {
        var b = new Uint8Array(buf), s = '';
        for (var i = 0; i < b.length; i++) { s += b[i].toString(16).padStart(2, '0'); }
        return s;
    }

    function sha256Hex(str) {
        return crypto.subtle.digest('SHA-256', enc.encode(str)).then(hex);
    }

    function hmac(keyBytes, msg) {
        return crypto.subtle
            .importKey('raw', keyBytes, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
            .then(function (k) { return crypto.subtle.sign('HMAC', k, enc.encode(msg)); });
    }

    // Each path segment is encoded, but the separators are not: S3 signs the
    // path as it appears on the wire, and a re-encoded "/" invalidates it.
    function encodePath(key) {
        return key.split('/').map(encodeURIComponent).join('/');
    }

    function amzDate() {
        return new Date().toISOString().replace(/[:-]|\.\d{3}/g, '');
    }

    /* Signs one request and returns the headers to send with it. */
    function sign(opts) {
        var amz    = amzDate();
        var day    = amz.slice(0, 8);
        var scope  = day + '/' + opts.region + '/s3/aws4_request';
        var payload = opts.payloadHash || UNSIGNED;
        var host   = window.location.host;

        // Query parameters are signed sorted by name, each side encoded.
        var query = Object.keys(opts.query || {}).sort().map(function (k) {
            return encodeURIComponent(k) + '=' + encodeURIComponent(opts.query[k]);
        }).join('&');

        var canonical = [
            opts.method,
            opts.path,
            query,
            'host:' + host,
            'x-amz-content-sha256:' + payload,
            'x-amz-date:' + amz,
            '',
            'host;x-amz-content-sha256;x-amz-date',
            payload
        ].join('\n');

        return sha256Hex(canonical).then(function (canonHash) {
            var toSign = ['AWS4-HMAC-SHA256', amz, scope, canonHash].join('\n');
            return hmac(enc.encode('AWS4' + opts.secretKey), day)
                .then(function (k) { return hmac(k, opts.region); })
                .then(function (k) { return hmac(k, 's3'); })
                .then(function (k) { return hmac(k, 'aws4_request'); })
                .then(function (k) { return hmac(k, toSign); })
                .then(function (sig) {
                    return {
                        'x-amz-date': amz,
                        'x-amz-content-sha256': payload,
                        'Authorization': 'AWS4-HMAC-SHA256 Credential=' +
                            opts.accessKey + '/' + scope +
                            ', SignedHeaders=host;x-amz-content-sha256;x-amz-date' +
                            ', Signature=' + hex(sig)
                    };
                });
        });
    }

    /* XHR rather than fetch: only XHR reports upload progress. */
    function send(opts) {
        return sign(opts).then(function (headers) {
            return new Promise(function (resolve, reject) {
                var query = Object.keys(opts.query || {}).sort().map(function (k) {
                    return encodeURIComponent(k) + '=' + encodeURIComponent(opts.query[k]);
                }).join('&');
                var url = opts.path + (query ? '?' + query : '');

                var xhr = new XMLHttpRequest();
                xhr.open(opts.method, url, true);
                Object.keys(headers).forEach(function (h) {
                    xhr.setRequestHeader(h, headers[h]);
                });
                if (opts.onProgress && xhr.upload) {
                    xhr.upload.onprogress = function (e) {
                        if (e.lengthComputable) { opts.onProgress(e.loaded); }
                    };
                }
                xhr.onload = function () {
                    if (xhr.status >= 200 && xhr.status < 300) {
                        resolve({ status: xhr.status, body: xhr.responseText, xhr: xhr });
                    } else {
                        reject(new Error(opts.method + ' ' + url + ' -> ' + xhr.status + ' ' +
                            (xhr.responseText || '').slice(0, 300)));
                    }
                };
                xhr.onerror = function () { reject(new Error('network error on ' + url)); };
                xhr.onabort  = function () { reject(new Error('aborted')); };
                if (opts.signal) {
                    opts.signal.addEventListener('abort', function () { xhr.abort(); });
                }
                xhr.send(opts.body === undefined ? null : opts.body);
            });
        });
    }

    function xmlText(doc, tag) {
        var el = doc.getElementsByTagName(tag)[0];
        return el ? el.textContent : null;
    }

    /* ── one file, single PUT ─────────────────────────────────────────── */
    function putSingle(cfg, file, key, report, signal) {
        return send({
            method: 'PUT', path: '/' + cfg.bucket + '/' + encodePath(key),
            region: cfg.region, accessKey: cfg.accessKey, secretKey: cfg.secretKey,
            body: file, signal: signal,
            onProgress: function (loaded) { report(loaded); }
        }).then(function () { report(file.size); });
    }

    /* ── one file, multipart ──────────────────────────────────────────── */
    function putMultipart(cfg, file, key, report, signal) {
        var path = '/' + cfg.bucket + '/' + encodePath(key);
        var base = {
            region: cfg.region, accessKey: cfg.accessKey,
            secretKey: cfg.secretKey, signal: signal
        };
        var uploadId, parts = [], sent = [];

        function opts(o) { return Object.assign({}, base, o); }

        return send(opts({ method: 'POST', path: path, query: { uploads: '' } }))
            .then(function (res) {
                var doc = new DOMParser().parseFromString(res.body, 'text/xml');
                uploadId = xmlText(doc, 'UploadId');
                if (!uploadId) { throw new Error('no UploadId in CreateMultipartUpload reply'); }

                var total = Math.ceil(file.size / PART_SIZE);
                var next = 0;

                function worker() {
                    var n = next++;
                    if (n >= total) { return Promise.resolve(); }
                    var start = n * PART_SIZE;
                    var blob = file.slice(start, Math.min(start + PART_SIZE, file.size));
                    sent[n] = 0;
                    return send(opts({
                        method: 'PUT', path: path, body: blob,
                        query: { partNumber: String(n + 1), uploadId: uploadId },
                        onProgress: function (loaded) {
                            sent[n] = loaded;
                            report(sent.reduce(function (a, b) { return a + (b || 0); }, 0));
                        }
                    })).then(function (res2) {
                        var etag = res2.xhr.getResponseHeader('ETag');
                        if (!etag) { throw new Error('part ' + (n + 1) + ' returned no ETag'); }
                        parts[n] = { n: n + 1, etag: etag };
                        sent[n] = blob.size;
                        report(sent.reduce(function (a, b) { return a + (b || 0); }, 0));
                        return worker();
                    });
                }

                var workers = [];
                for (var w = 0; w < Math.min(PART_PARALLEL, total); w++) { workers.push(worker()); }
                return Promise.all(workers);
            })
            .then(function () {
                var xml = '<CompleteMultipartUpload>' + parts.map(function (p) {
                    return '<Part><PartNumber>' + p.n + '</PartNumber><ETag>' + p.etag + '</ETag></Part>';
                }).join('') + '</CompleteMultipartUpload>';
                return sha256Hex(xml).then(function (h) {
                    return send(opts({
                        method: 'POST', path: path, query: { uploadId: uploadId },
                        body: xml, payloadHash: h
                    }));
                });
            })
            .then(function (res) {
                // S3 can report failure inside a 200 body on this call.
                if (/<Error>/.test(res.body)) { throw new Error(res.body.slice(0, 300)); }
                report(file.size);
            })
            .catch(function (err) {
                if (uploadId) {
                    send(opts({ method: 'DELETE', path: path, query: { uploadId: uploadId } }))
                        .catch(function () { /* best effort */ });
                }
                throw err;
            });
    }

    function uploadFile(cfg, file, key, report, signal) {
        return file.size > SINGLE_MAX
            ? putMultipart(cfg, file, key, report, signal)
            : putSingle(cfg, file, key, report, signal);
    }

    window.BidasUpload = {
        PART_SIZE: PART_SIZE,
        SINGLE_MAX: SINGLE_MAX,
        FILE_PARALLEL: FILE_PARALLEL,
        uploadFile: uploadFile,
        encodePath: encodePath
    };
})();
