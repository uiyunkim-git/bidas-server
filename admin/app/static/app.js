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
        while (n && (+n.dataset.depth > depth
                     || n.classList.contains("loading")
                     || n.classList.contains("note-row"))) {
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
                    var note = placeholder("하위 폴더가 없습니다");
                    note.className = "note-row";
                    note.dataset.depth = (+tr.dataset.depth || 0) + 1;
                    note.dataset.path = tr.dataset.path;
                    tr.after(note);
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

/* ── the file explorer ─────────────────────────────────────────────────
   Opening dialogs, and uploads that go straight from the browser to MinIO.
   The app only hands out a presigned URL; the bytes never pass through it,
   so a 50 GB file costs this process one small JSON response.            */
(function () {
    "use strict";

    var $ = function (sel, root) { return (root || document).querySelector(sel); };

    function open(id) {
        var d = document.getElementById(id);
        if (d && typeof d.showModal === "function") d.showModal();
        return d;
    }

    document.addEventListener("click", function (e) {
        var opener = e.target.closest("[data-open]");
        if (opener) { open(opener.dataset.open); return; }

        var closer = e.target.closest("[data-close]");
        if (closer) {
            var d = closer.closest("dialog");
            if (d) d.close();
            return;
        }

        /* rename and delete share one dialog each, filled in from the row */
        var ren = e.target.closest("[data-rename]");
        if (ren) {
            var dlg = open("renamer");
            if (!dlg) return;
            dlg.querySelector("[name=target]").value = ren.dataset.rename;
            dlg.querySelector("[name=kind]").value = ren.dataset.kind;
            var nm = dlg.querySelector("[name=name]");
            nm.value = ren.dataset.leaf;
            dlg.querySelector("[data-what]").textContent = ren.dataset.rename;
            dlg.querySelector("[data-folder-note]").hidden = ren.dataset.kind !== "folder";
            nm.focus();
            nm.select();
            return;
        }

        var del = e.target.closest("[data-delete]");
        if (del) {
            var dd = open("deleter");
            if (!dd) return;
            dd.querySelector("[name=target]").value = del.dataset.delete;
            dd.querySelector("[name=kind]").value = del.dataset.kind;
            dd.querySelector("[name=confirm]").value = "";
            dd.querySelector("[data-what]").textContent = del.dataset.delete;
            dd.querySelector("[data-leaf]").textContent = del.dataset.leaf;
            dd.querySelector("[data-folder-note]").hidden = del.dataset.kind !== "folder";
            armDelete(dd, del);
            dd.querySelector("[name=confirm]").focus();
        }
    });

    /* Deleting is final here -- versioning is off -- so the button stays out
       of reach until the name is typed back, and a folder says how much it is
       about to take with it before anyone can confirm. */
    function armDelete(dlg, trigger) {
        var want = trigger.dataset.leaf;
        var field = dlg.querySelector("[name=confirm]");
        var go = dlg.querySelector("button[type=submit]");
        var tally = dlg.querySelector("[data-tally]");

        function test() { go.disabled = field.value.trim() !== want; }
        field.oninput = test;
        test();

        tally.hidden = true;
        tally.textContent = "";
        if (trigger.dataset.kind !== "folder") return;

        tally.hidden = false;
        tally.textContent = "안에 무엇이 있는지 세는 중…";
        fetch(dlg.dataset.stat + "?prefix=" + encodeURIComponent(trigger.dataset.delete),
              {credentials: "same-origin"})
            .then(function (r) { return r.json(); })
            .then(function (j) {
                if (j.error) throw new Error(j.error);
                tally.innerHTML = "이 폴더에는 파일 <b>" + j.objects.toLocaleString() +
                    "개</b>, 모두 <b>" + human(j.bytes) + "</b> 들어 있습니다.";
            })
            .catch(function () {
                tally.textContent = "안에 무엇이 있는지 세지 못했습니다. 그래도 지우면 전부 사라집니다.";
            });
    }

    function human(n) {
        var u = ["B", "KiB", "MiB", "GiB", "TiB"], i = 0;
        while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
        return (i ? n.toFixed(1) : n) + " " + u[i];
    }

    /* ── uploads ──────────────────────────────────────────────────────── */

    var box = document.getElementById("upload");
    if (!box) return;
    var drop = document.getElementById("drop");
    var pick = document.getElementById("pick");
    var list = document.getElementById("uploads");
    var FIVE_GB = 5 * 1024 * 1024 * 1024;
    var outstanding = 0;

    function line(file) {
        var li = document.createElement("li");
        var nm = document.createElement("span");
        nm.className = "nm";
        nm.textContent = file.webkitRelativePath || file.name;
        var st = document.createElement("span");
        st.className = "st";
        st.textContent = human(file.size);
        var track = document.createElement("span");
        track.className = "track";
        var fill = document.createElement("span");
        track.appendChild(fill);
        li.append(nm, st, track);
        list.appendChild(li);
        return {li: li, st: st, fill: fill};
    }

    function send(file) {
        var ui = line(file);
        if (file.size > FIVE_GB) {
            ui.li.classList.add("fail");
            ui.st.className = "st fail";
            ui.st.textContent = "5 GB 초과 — rclone을 쓰세요";
            return;
        }
        outstanding++;
        var body = new FormData();
        body.append("csrf", box.dataset.csrf);
        body.append("prefix", box.dataset.prefix);
        body.append("name", file.webkitRelativePath || file.name);

        fetch(box.dataset.url, {method: "POST", body: body, credentials: "same-origin"})
            .then(function (r) { return r.json(); })
            .then(function (j) {
                if (!j.url) throw new Error(j.error || "주소를 받지 못했습니다");
                return new Promise(function (resolve, reject) {
                    var xhr = new XMLHttpRequest();
                    xhr.open("PUT", j.url, true);
                    xhr.upload.onprogress = function (ev) {
                        if (!ev.lengthComputable) return;
                        var pct = Math.round(ev.loaded / ev.total * 100);
                        ui.fill.style.width = pct + "%";
                        ui.st.textContent = pct + "%";
                    };
                    xhr.onload = function () {
                        if (xhr.status >= 200 && xhr.status < 300) resolve();
                        else reject(new Error("MinIO가 " + xhr.status + "로 거절했습니다"));
                    };
                    xhr.onerror = function () { reject(new Error("연결이 끊겼습니다")); };
                    xhr.send(file);
                });
            })
            .then(function () {
                ui.li.classList.add("done");
                ui.fill.style.width = "100%";
                ui.st.className = "st done";
                ui.st.textContent = "올렸습니다";
            })
            .catch(function (err) {
                ui.li.classList.add("fail");
                ui.st.className = "st fail";
                ui.st.textContent = err.message;
            })
            .finally(function () {
                if (--outstanding === 0) {
                    /* the listing is server-rendered, so it has to be re-asked
                       for before the new files appear */
                    setTimeout(function () { window.location.reload(); }, 900);
                }
            });
    }

    function take(files) {
        Array.prototype.forEach.call(files, send);
    }

    pick.addEventListener("change", function () { take(pick.files); pick.value = ""; });
    var dir = document.getElementById("pickdir");
    if (dir) {
        dir.addEventListener("change", function () { take(dir.files); dir.value = ""; });
    }
    ["dragenter", "dragover"].forEach(function (ev) {
        drop.addEventListener(ev, function (e) {
            e.preventDefault();
            drop.classList.add("over");
        });
    });
    ["dragleave", "drop"].forEach(function (ev) {
        drop.addEventListener(ev, function (e) {
            e.preventDefault();
            drop.classList.remove("over");
        });
    });
    drop.addEventListener("drop", function (e) {
        if (e.dataTransfer && e.dataTransfer.files) take(e.dataTransfer.files);
    });
})();

/* ══ toasts, theme, and the explorer's richer behaviour ═══════════════
   Everything below is an enhancement: without JavaScript the pages still
   list, navigate, upload by form, rename, delete and grant. What is added
   here is what a file manager needs to be pleasant rather than possible. */
(function () {
    "use strict";

    var $  = function (s, r) { return (r || document).querySelector(s); };
    var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };

    function human(n) {
        var u = ["B", "KiB", "MiB", "GiB", "TiB"], i = 0;
        while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
        return (i ? n.toFixed(1) : n) + " " + u[i];
    }

    /* ── toasts ───────────────────────────────────────────────────────── */

    var stack = $("#toasts"), tpl = $("#tpl-toast");

    function toast(text, kind) {
        if (!stack || !tpl) { return; }
        var node = tpl.content.firstElementChild.cloneNode(true);
        node.classList.add(kind || "");
        $(".msg", node).textContent = text;
        $(".x", node).onclick = function () { close(node); };
        stack.appendChild(node);
        var timer = setTimeout(function () { close(node); }, kind === "bad" ? 9000 : 5000);
        node.onmouseenter = function () { clearTimeout(timer); };
        return node;
    }
    function close(node) {
        node.classList.add("out");
        setTimeout(function () { node.remove(); }, 220);
    }
    window.bidasToast = toast;

    var flash = $("#flash");
    if (flash) { toast(flash.textContent.trim(), flash.dataset.kind); }

    /* ── theme ────────────────────────────────────────────────────────── */

    var themeBtn = $("#theme");
    if (themeBtn) {
        themeBtn.addEventListener("click", function () {
            var now = document.documentElement.getAttribute("data-theme") === "dark"
                ? "light" : "dark";
            document.documentElement.setAttribute("data-theme", now);
            try { localStorage.setItem("bidas.manage.theme", now); } catch (e) {}
        });
    }

    /* ── the explorer ─────────────────────────────────────────────────── */

    var ex = $("#explorer");
    if (!ex) return;

    /* press / to search, anywhere that is not already a field */
    document.addEventListener("keydown", function (e) {
        if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
        var t = e.target;
        if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
        var q = $("#q");
        if (!q) return;
        e.preventDefault();
        q.focus();
        q.select();
    });

    /* ── selection ────────────────────────────────────────────────────── */

    var boxes   = $$('#bulkform input[name=keys]');
    var all     = $("#pickall");
    var bar     = $("#pickedbar");
    var counter = $("#pickcount");

    function chosen() { return boxes.filter(function (b) { return b.checked; }); }

    function refresh() {
        var n = chosen().length;
        if (counter) counter.textContent = n;
        if (bar) bar.classList.toggle("on", n > 0);
        boxes.forEach(function (b) {
            var tr = b.closest("tr");
            if (tr) tr.classList.toggle("picked", b.checked);
        });
        if (all) {
            all.checked = n > 0 && n === boxes.length;
            all.indeterminate = n > 0 && n < boxes.length;
        }
    }

    boxes.forEach(function (b) { b.addEventListener("change", refresh); });
    if (all) {
        all.addEventListener("change", function () {
            boxes.forEach(function (b) { b.checked = all.checked; });
            refresh();
        });
    }
    var none = $("#pick-none");
    if (none) {
        none.addEventListener("click", function () {
            boxes.forEach(function (b) { b.checked = false; });
            refresh();
        });
    }

    function submitBulk(action, extra) {
        var form = $("#bulkform");
        form.querySelector("[name=action]").value = action;
        if (extra) {
            Object.keys(extra).forEach(function (k) {
                form.querySelector("[name=" + k + "]").value = extra[k];
            });
        }
        form.submit();
    }

    /* bulk delete: the count has to be typed, same contract as a single one */
    var delBtn = $("#pick-del");
    if (delBtn) {
        delBtn.addEventListener("click", function () {
            var picked = chosen();
            var dlg = $("#bulkdel");
            $$("[data-count]", dlg).forEach(function (el) { el.textContent = picked.length; });
            var list = $("[data-list]", dlg);
            list.innerHTML = "";
            picked.slice(0, 40).forEach(function (b) {
                var li = document.createElement("li");
                li.textContent = b.value;
                list.appendChild(li);
            });
            if (picked.length > 40) {
                var li = document.createElement("li");
                li.textContent = "… 그리고 " + (picked.length - 40) + "개 더";
                list.appendChild(li);
            }
            var field = $("#bulkconfirm"), go = $("#bulkdel-go");
            field.value = "";
            go.disabled = true;
            field.oninput = function () {
                go.disabled = field.value.trim() !== String(picked.length);
            };
            go.onclick = function () { submitBulk("delete", {confirm: field.value.trim()}); };
            dlg.showModal();
            field.focus();
        });
    }

    var moveBtn = $("#pick-move");
    if (moveBtn) {
        moveBtn.addEventListener("click", function () {
            var dlg = $("#mover");
            $$("[data-count]", dlg).forEach(function (el) { el.textContent = chosen().length; });
            var dest = $("#movedest");
            dest.value = ex.dataset.prefix || "";
            $("#move-go").onclick = function () { submitBulk("move", {target: dest.value.trim()}); };
            dlg.showModal();
            dest.focus();
        });
    }

    /* ── share links ──────────────────────────────────────────────────── */

    var sharer = $("#sharer");
    document.addEventListener("click", function (e) {
        var btn = e.target.closest("[data-share-key]");
        if (!btn || !sharer) return;
        var key = btn.dataset.shareKey;
        $("[data-what]", sharer).textContent = key;
        $("#sharelink").textContent = "만드는 중…";

        function ask(hours) {
            $$("[data-hours]", sharer).forEach(function (b) {
                b.classList.toggle("primary", b.dataset.hours === String(hours));
            });
            fetch(sharer.dataset.share + "?key=" + encodeURIComponent(key) + "&hours=" + hours,
                  {credentials: "same-origin"})
                .then(function (r) { return r.json(); })
                .then(function (j) {
                    if (!j.url) throw new Error(j.error || "만들지 못했습니다");
                    /* the server signs a path; the browser knows the scheme */
                    $("#sharelink").textContent = location.origin + j.url;
                })
                .catch(function (err) {
                    $("#sharelink").textContent = "—";
                    toast(err.message, "bad");
                });
        }
        $$("[data-hours]", sharer).forEach(function (b) {
            b.onclick = function () { ask(parseInt(b.dataset.hours, 10)); };
        });
        ask(24);
        sharer.showModal();
    });

    /* ── preview ──────────────────────────────────────────────────────── */

    var TEXTY = /^(text\/|application\/(json|xml|x-yaml|javascript|x-sh))/;
    var PREVIEW_CAP = 512 * 1024;
    var pv = $("#previewer");

    document.addEventListener("click", function (e) {
        var btn = e.target.closest("[data-preview-key]");
        if (!btn || !pv) return;
        var key = btn.dataset.previewKey;
        var leaf = key.replace(/\/$/, "").split("/").pop();

        $("[data-name]", pv).textContent = leaf;
        $("[data-what]", pv).textContent = key;
        $("[data-meta]", pv).textContent = "";
        $("[data-body]", pv).innerHTML = '<div class="preview-none">여는 중…</div>';
        $("[data-dl]", pv).href = pv.dataset.download + "?key=" + encodeURIComponent(key);
        $("#mccmd").textContent = "mc cp bidas/" + ex.dataset.bucket + "/" + key + " .";
        pv.showModal();

        fetch(pv.dataset.preview + "?key=" + encodeURIComponent(key), {credentials: "same-origin"})
            .then(function (r) { return r.json(); })
            .then(function (j) {
                if (j.error) throw new Error(j.error);
                var meta = $("[data-meta]", pv);
                meta.innerHTML = "";
                [["크기", human(j.size)], ["종류", j.type],
                 ["수정", (j.modified || "").replace("T", " ").slice(0, 16)],
                 ["ETag", (j.etag || "").slice(0, 12)]].forEach(function (pair) {
                    if (!pair[1]) return;
                    var s = document.createElement("span");
                    s.innerHTML = pair[0] + " <b></b>";
                    s.querySelector("b").textContent = pair[1];
                    meta.appendChild(s);
                });
                return show(j);
            })
            .catch(function (err) {
                $("[data-body]", pv).innerHTML =
                    '<div class="preview-none"></div>';
                $(".preview-none", pv).textContent = err.message;
            });
    });

    function show(j) {
        var body = $("[data-body]", pv);
        if (/^image\//.test(j.type)) {
            body.innerHTML = "";
            var img = new Image();
            img.alt = j.key;
            img.src = j.url;
            body.appendChild(img);
            return;
        }
        if (!TEXTY.test(j.type) || j.size > PREVIEW_CAP) {
            body.innerHTML = '<div class="preview-none"></div>';
            $(".preview-none", pv).textContent = j.size > PREVIEW_CAP
                ? "미리보기는 512 KB까지만 합니다 (" + human(j.size) + "). 내려받아서 보세요."
                : "이 형식은 화면에서 열지 않습니다 (" + j.type + "). 내려받아서 보세요.";
            return;
        }
        return fetch(j.url).then(function (r) { return r.text(); }).then(function (text) {
            body.innerHTML = "<pre></pre>";
            $("pre", body).textContent = text.slice(0, PREVIEW_CAP);
        });
    }

    /* ── bucket delete: the name has to match ─────────────────────────── */

    var bdel = $("#bucketdel");
    if (bdel) {
        var field = $("[name=confirm]", bdel), go = $("button[type=submit]", bdel);
        var gate = function () { go.disabled = field.value.trim() !== field.dataset.must; };
        field.addEventListener("input", gate);
        gate();
        bdel.addEventListener("close", gate);
        var tally = $("[data-tally]", bdel);
        bdel.addEventListener("click", function () {}, {once: true});
        document.addEventListener("click", function (e) {
            if (!e.target.closest('[data-open="bucketdel"]')) return;
            gate();
            tally.hidden = false;
            tally.textContent = "안에 무엇이 있는지 세는 중…";
            fetch(bdel.dataset.stat + "?prefix=", {credentials: "same-origin"})
                .then(function (r) { return r.json(); })
                .then(function (j) {
                    if (j.error) throw new Error(j.error);
                    tally.innerHTML = "이 버킷에는 파일 <b>" + j.objects.toLocaleString() +
                        "개</b>, 모두 <b>" + human(j.bytes) + "</b> 들어 있습니다.";
                    if (j.objects) { $("#emptyfirst").checked = true; }
                })
                .catch(function () {
                    tally.textContent = "안에 무엇이 있는지 세지 못했습니다.";
                });
        });
    }

    /* ── upload a whole folder, structure kept ────────────────────────── */

    var dirBtn = $("#pickdir-btn"), dirIn = $("#pickdir");
    if (dirBtn && dirIn) {
        dirBtn.addEventListener("click", function () { dirIn.click(); });
    }

    refresh();
})();
