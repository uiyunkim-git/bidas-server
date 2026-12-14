/* BIDAS 접근 관리 — progressive enhancement only.

   Every screen works with this file blocked; it just costs a full page load
   per folder opened, and the save goes straight through without the preview.

   Five behaviours:
     1. folder rows, fetched when a row is opened
     2. a save bar that appears only once something has actually changed
     3. the preview dialog before a save is committed
     4. mc / rclone switch on the "what they can reach" tab, remembered
     5. copy buttons                                                       */
(function () {
    "use strict";

    var $ = function (sel, root) { return (root || document).querySelector(sel); };

    /* ── 1. folder rows, loaded when opened ───────────────────────────── */

    function rowsUnder(tr) {
        var depth = +tr.dataset.depth, path = tr.dataset.path, out = [], n = tr.nextElementSibling;
        while (n && (+n.dataset.depth > depth || n.classList.contains("loading"))) {
            if (n.dataset.path && n.dataset.path.indexOf(path) !== 0) break;
            out.push(n);
            n = n.nextElementSibling;
        }
        return out;
    }

    function placeholder(text) {
        var tr = document.createElement("tr");
        tr.className = "loading";
        tr.innerHTML = '<td colspan="2"></td>';
        tr.firstChild.textContent = text;
        return tr;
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
        if (kids.length) {
            twisty.setAttribute("aria-expanded", "true");
            return;
        }
        var card = tr.closest(".card");
        if (card) card.classList.add("busy");
        var wait = placeholder("불러오는 중…");
        tr.after(wait);

        fetch(twisty.dataset.load, { credentials: "same-origin" })
            .then(function (r) {
                if (!r.ok) throw new Error(r.status);
                return r.text();
            })
            .then(function (html) {
                var t = document.createElement("tbody");
                t.innerHTML = html.trim();
                wait.remove();
                if (!t.firstElementChild) {
                    tr.after(placeholder("하위 폴더가 없습니다"));
                } else {
                    var frag = document.createDocumentFragment();
                    while (t.firstChild) frag.appendChild(t.firstChild);
                    tr.after(frag);
                }
                twisty.setAttribute("aria-expanded", "true");
                mark();
            })
            .catch(function () {
                wait.querySelector("td").textContent = "폴더를 불러오지 못했습니다. 다시 눌러 보세요.";
            })
            .finally(function () { if (card) card.classList.remove("busy"); });
    });

    /* ── 2. the save bar, and which rows changed ──────────────────────── */

    var grid = $("#grid");
    var bar = $("#savebar");
    var counter = $("#savecount");
    var initial = {};

    function state(input) { return input.name + "=" + input.value; }

    function snapshot() {
        if (!grid) return;
        Array.prototype.forEach.call(grid.querySelectorAll("input:checked"), function (el) {
            initial[el.name] = el.value;
        });
        Array.prototype.forEach.call(grid.querySelectorAll('input[type=checkbox]'), function (el) {
            initial[el.name] = el.checked ? el.value : "";
        });
    }

    /* A row the server has not sent yet cannot have changed, so rows loaded
       later simply join the baseline as they arrive. */
    function mark() {
        if (!grid) return;
        var changed = 0;
        Array.prototype.forEach.call(grid.querySelectorAll("tr[data-path]"), function (tr) {
            var picked = tr.querySelector("input:checked");
            if (!picked) { tr.classList.remove("changed"); return; }
            if (!(picked.name in initial)) {
                initial[picked.name] = picked.value;      // first sight: baseline
            }
            var dirty = initial[picked.name] !== picked.value;
            tr.classList.toggle("changed", dirty);
            if (dirty) changed++;
        });
        Array.prototype.forEach.call(grid.querySelectorAll('input[type=checkbox]'), function (el) {
            if (!(el.name in initial)) initial[el.name] = el.checked ? el.value : "";
            if (initial[el.name] !== (el.checked ? el.value : "")) changed++;
        });

        if (bar) {
            bar.classList.toggle("on", changed > 0);
            if (counter) {
                counter.innerHTML = "";
                if (changed) {
                    var b = document.createElement("b");
                    b.textContent = changed + "곳";
                    counter.appendChild(b);
                    counter.appendChild(document.createTextNode(" 바뀌었습니다"));
                } else {
                    counter.textContent = "바뀐 것이 없습니다";
                }
            }
        }
    }

    if (grid) {
        snapshot();
        grid.addEventListener("change", mark);
        mark();

        window.addEventListener("beforeunload", function (e) {
            if (bar && bar.classList.contains("on") && !grid.dataset.confirmed) {
                e.preventDefault();
                e.returnValue = "";
            }
        });
    }

    /* ── 3. show what a save would change, before it happens ──────────── */

    var dialog = $("#confirm");
    if (grid && dialog && typeof dialog.showModal === "function") {
        grid.addEventListener("submit", function (e) {
            if (grid.dataset.confirmed) return;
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
                    grid.dataset.confirmed = "1";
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

    /* ── 4. one client at a time ──────────────────────────────────────── */

    var STORE = "bidas.manage.tool";

    function showTool(tool) {
        Array.prototype.forEach.call(document.querySelectorAll("[data-tool]"), function (el) {
            el.hidden = el.dataset.tool !== tool;
        });
        Array.prototype.forEach.call(document.querySelectorAll("[data-tool-pick]"), function (b) {
            b.setAttribute("aria-pressed", String(b.dataset.toolPick === tool));
        });
        try { localStorage.setItem(STORE, tool); } catch (err) { /* private mode */ }
    }

    if (document.querySelector("[data-tool-pick]")) {
        var saved = "mc";
        try { saved = localStorage.getItem(STORE) || "mc"; } catch (err) { /* ignore */ }
        showTool(saved);
        document.addEventListener("click", function (e) {
            var pick = e.target.closest("[data-tool-pick]");
            if (pick) showTool(pick.dataset.toolPick);
        });
    }

    /* ── 5. copy buttons ──────────────────────────────────────────────── */

    document.addEventListener("click", function (e) {
        var btn = e.target.closest("[data-copy]");
        if (!btn) return;
        var code = btn.closest(".cmd").querySelector("code");
        var done = function () {
            btn.classList.add("done");
            btn.setAttribute("aria-label", "복사했습니다");
            setTimeout(function () {
                btn.classList.remove("done");
                btn.setAttribute("aria-label", "복사");
            }, 1300);
        };
        if (navigator.clipboard) {
            navigator.clipboard.writeText(code.textContent).then(done, function () {});
        } else {
            var r = document.createRange();
            r.selectNodeContents(code);
            var s = window.getSelection();
            s.removeAllRanges();
            s.addRange(r);
            try { document.execCommand("copy"); done(); } catch (err) { /* ignore */ }
        }
    });
})();
