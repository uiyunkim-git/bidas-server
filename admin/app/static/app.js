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
        nm.textContent = file.name;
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
        body.append("name", file.name);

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
