/* No framework. Three behaviours, each one a progressive enhancement:
   the page works without this file, just with full reloads. */
(function () {
    "use strict";

    /* ── folder rows, loaded when opened ───────────────────────────── */
    function rowsUnder(tr) {
        var depth = +tr.dataset.depth, path = tr.dataset.path, out = [], n = tr.nextElementSibling;
        while (n && (+n.dataset.depth > depth || n.classList.contains("empty"))) {
            if (n.dataset.path && n.dataset.path.indexOf(path) !== 0) break;
            out.push(n);
            n = n.nextElementSibling;
        }
        return out;
    }

    document.addEventListener("click", function (e) {
        var twisty = e.target.closest(".twisty");
        if (!twisty) return;
        e.preventDefault();
        var tr = twisty.closest("tr");
        var open = twisty.getAttribute("aria-expanded") === "true";
        var kids = rowsUnder(tr);

        if (open) {
            kids.forEach(function (k) { k.remove(); });
            twisty.setAttribute("aria-expanded", "false");
            return;
        }
        if (kids.length) {                       // rendered by the server already
            twisty.setAttribute("aria-expanded", "true");
            return;
        }
        var card = tr.closest(".card");
        if (card) card.classList.add("htmx-request");
        fetch(twisty.dataset.load, { credentials: "same-origin" })
            .then(function (r) { return r.text(); })
            .then(function (html) {
                var t = document.createElement("tbody");
                t.innerHTML = html.trim();
                var frag = document.createDocumentFragment();
                while (t.firstChild) frag.appendChild(t.firstChild);
                tr.after(frag);
                twisty.setAttribute("aria-expanded", "true");
            })
            .catch(function () {
                var warn = document.createElement("tr");
                warn.innerHTML = '<td colspan="2" class="bad">폴더를 불러오지 못했습니다.</td>';
                tr.after(warn);
            })
            .finally(function () { if (card) card.classList.remove("htmx-request"); });
    });

    /* ── show what a save would change, before it happens ──────────── */
    var grid = document.getElementById("grid");
    var dialog = document.getElementById("confirm");
    if (grid && dialog && typeof dialog.showModal === "function") {
        grid.addEventListener("submit", function (e) {
            if (grid.dataset.confirmed) return;        // second pass: let it go
            e.preventDefault();
            fetch(grid.dataset.preview, {
                method: "POST",
                body: new FormData(grid),
                credentials: "same-origin"
            })
                .then(function (r) { return r.text(); })
                .then(function (html) {
                    dialog.innerHTML = html;
                    dialog.showModal();
                })
                .catch(function () {
                    grid.dataset.confirmed = "1";      // preview failed: save anyway
                    grid.submit();
                });
        });
        dialog.addEventListener("click", function (e) {
            if (!e.target.closest("[data-confirm]")) return;
            grid.dataset.confirmed = "1";
            dialog.close();
            grid.submit();
        });
    }

    /* ── copy buttons ──────────────────────────────────────────────── */
    document.addEventListener("click", function (e) {
        var btn = e.target.closest("[data-copy]");
        if (!btn) return;
        var code = btn.closest(".copy").querySelector("code");
        var done = function () {
            var was = btn.textContent;
            btn.textContent = "복사했습니다";
            setTimeout(function () { btn.textContent = was; }, 1200);
        };
        if (navigator.clipboard) {
            navigator.clipboard.writeText(code.textContent).then(done, function () {});
        } else {
            var r = document.createRange();
            r.selectNodeContents(code);
            var s = window.getSelection();
            s.removeAllRanges();
            s.addRange(r);
            try { document.execCommand("copy"); done(); } catch (err) {}
        }
    });
})();
