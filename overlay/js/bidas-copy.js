/*
 * bidas-copy.js - "Copy" buttons on manual.html. Each .js-copy-btn copies the
 * .js-copy code block just before it. (A separate file because the site's
 * Content-Security-Policy does not allow inline scripts.)
 */
(function () {
    'use strict';
    function init() {
        var btns = document.querySelectorAll('.js-copy-btn');
        for (var i = 0; i < btns.length; i++) {
            btns[i].addEventListener('click', function (ev) {
                var btn = ev.currentTarget;
                var pre = btn.previousElementSibling;
                var code = pre && pre.querySelector('.js-copy');
                if (!code || !navigator.clipboard) { return; }
                navigator.clipboard.writeText(code.textContent).then(function () {
                    var old = btn.textContent;
                    btn.textContent = 'Copied';
                    setTimeout(function () { btn.textContent = old; }, 1500);
                });
            });
        }
    }
    if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', init); } else { init(); }
})();
