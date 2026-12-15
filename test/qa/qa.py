"""UI QA for the access manager.

Screenshots show what a page looks like once. This checks the things a picture
cannot: that the controls actually do what they claim, that nothing overflows
at four widths, that every control can be named by a screen reader, that the
text meets WCAG AA contrast, and that no page logs an error or asks for a URL
that answers 404.

Exits non-zero on the first category that fails, with the detail printed.
"""
import json
import os
import re
import sys

from playwright.sync_api import sync_playwright

USER = os.environ["MINIO_ROOT_USER"]
PASS = os.environ["MINIO_ROOT_PASSWORD"]
BASE = os.environ["MANAGE_URL"].rstrip("/")

G, R, Y, O = "\033[32m", "\033[31m", "\033[33m", "\033[0m"
checks = 0
fails: list[str] = []


def ok(label, detail=""):
    global checks
    checks += 1
    print(f"  {G}✓{O} {label}" + (f"  {detail}" if detail else ""))


def bad(label, detail=""):
    global checks
    checks += 1
    fails.append(f"{label}: {detail}" if detail else label)
    print(f"  {R}✗{O} {label}" + (f"  {detail}" if detail else ""))


def head(title):
    print(f"\n{title}")


# ── contrast, computed the way WCAG defines it ───────────────────────────
CONTRAST_JS = """
(sel) => {
  const lum = c => {
    const [r,g,b] = c.match(/[\\d.]+/g).slice(0,3).map(Number).map(v => {
      v /= 255; return v <= 0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055, 2.4);
    });
    return 0.2126*r + 0.7152*g + 0.0722*b;
  };
  const parse = c => {
    const n = (c.match(/[\\d.]+/g) || []).map(Number);
    return n.length >= 4 ? n : [n[0], n[1], n[2], 1];
  };
  // Walk to the root collecting every painted layer, then composite from the
  // bottom up: a translucent highlight over navy is not white.
  const bgOf = el => {
    const stack = [];
    for (let n = el; n; n = n.parentElement) {
      const c = getComputedStyle(n).backgroundColor;
      if (!c || /transparent/.test(c)) continue;
      const [r, g, b, a] = parse(c);
      if (a > 0) stack.push([r, g, b, a]);
      if (a === 1) break;
    }
    let out = [255, 255, 255];
    for (let i = stack.length - 1; i >= 0; i--) {
      const [r, g, b, a] = stack[i];
      out = [r * a + out[0] * (1 - a), g * a + out[1] * (1 - a), b * a + out[2] * (1 - a)];
    }
    return `rgb(${out[0]}, ${out[1]}, ${out[2]})`;
  };
  const out = [];
  document.querySelectorAll(sel).forEach(el => {
    const t = (el.textContent || '').trim();
    if (!t || el.offsetParent === null && getComputedStyle(el).position !== 'fixed') return;
    const s = getComputedStyle(el);
    const a = lum(s.color), b = lum(bgOf(el));
    const ratio = (Math.max(a,b) + 0.05) / (Math.min(a,b) + 0.05);
    const px = parseFloat(s.fontSize);
    const large = px >= 24 || (px >= 18.66 && parseInt(s.fontWeight) >= 700);
    out.push({text: t.slice(0, 28), ratio: +ratio.toFixed(2),
              need: large ? 3 : 4.5, size: px, weight: s.fontWeight,
              cls: el.className.toString().slice(0, 30)});
  });
  return out;
}
"""


def main() -> int:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1280, "height": 900})
        page = ctx.new_page()

        errors: list[str] = []
        requests_failed: list[str] = []
        page.on("console", lambda m: errors.append(f"{m.type}: {m.text}")
                if m.type in ("error",) else None)
        page.on("requestfailed",
                lambda r: requests_failed.append(f"{r.url} {r.failure}"))
        page.on("response", lambda r: requests_failed.append(
            f"{r.status} {r.url}") if r.status >= 400 else None)

        # ── sign in ──────────────────────────────────────────────────────
        head("로그인")
        page.goto(f"{BASE}/login", wait_until="networkidle")
        page.fill("input[name=access_key]", USER)
        page.fill("input[name=secret_key]", PASS)
        page.click("button[type=submit]")
        page.wait_for_load_state("networkidle")
        if "/people" in page.url:
            ok("관리자 계정으로 들어간다")
        else:
            bad("로그인이 사람 목록으로 이어지지 않는다", page.url)
            return report()

        subject = f"{BASE}/people/user/kim-researcher"

        # ── 1. the save bar only exists when something changed ───────────
        head("저장 바는 바뀐 것이 있을 때만 나온다")
        page.goto(f"{subject}?tab=access", wait_until="networkidle")
        visible = page.eval_on_selector("#savebar", "e => e.classList.contains('on')")
        bad("처음에는 저장 바가 숨어 있다", "열자마자 보인다") if visible else \
            ok("처음에는 저장 바가 숨어 있다")

        # flip one row, the bar should appear and count exactly one
        page.eval_on_selector_all(
            ".grid tr:not(.bucket-row) .seg input[value=write]",
            "els => els.length && els[0].click()")
        page.wait_for_timeout(250)
        state = page.evaluate("""() => ({
            on: document.querySelector('#savebar').classList.contains('on'),
            text: document.querySelector('#savecount').textContent.trim(),
            marked: document.querySelectorAll('.grid tr.changed').length })""")
        if state["on"] and state["marked"] == 1 and "1곳" in state["text"]:
            ok("한 곳 바꾸면 ‘1곳 바뀌었습니다’", state["text"])
        else:
            bad("저장 바의 변경 개수가 틀리다", json.dumps(state, ensure_ascii=False))

        # put it back: the bar must retract, nothing left marked
        page.eval_on_selector_all(
            ".grid tr.changed .seg input[value=none], .grid tr.changed .seg input[value=read]",
            "els => els.length && els[0].click()")
        page.wait_for_timeout(250)
        back = page.evaluate("""() => ({
            on: document.querySelector('#savebar').classList.contains('on'),
            marked: document.querySelectorAll('.grid tr.changed').length })""")
        if not back["on"] and back["marked"] == 0:
            ok("되돌리면 저장 바가 다시 숨는다")
        else:
            bad("되돌려도 저장 바가 남는다", json.dumps(back))

        # ── 2. what came from above is a note, not a choice ──────────────
        #  The complaint this replaces: 읽기 / 쓰기 / 상속 읽기 sat in one
        #  control looking like three of a kind. So: the inherited level must
        #  live OUTSIDE the control, must name the folder it came from, and
        #  the control must hold only choices that can really be made.
        head("위에서 내려온 권한은 선택지가 아니라 설명이다")
        inh = page.evaluate("""() => {
            const notes = [...document.querySelectorAll('.grid .from-above')];
            const segs  = [...document.querySelectorAll('.grid .seg')];
            const labels = segs.flatMap(s => [...s.querySelectorAll('label')]
                                               .map(l => l.textContent.trim()));
            return {
                notes: notes.length,
                insideControl: notes.filter(n => n.closest('.seg')).length,
                named: notes.filter(n => n.querySelector('.src')
                                      && n.querySelector('.src').textContent.trim()).length,
                sample: notes.length ? notes[0].textContent.replace(/\\s+/g, ' ').trim() : '',
                inheritLabels: labels.filter(t => t.includes('상속')).length,
                oldWords: labels.filter(t => t === '읽기' || t === '쓰기').length,
                withNone: segs.filter(s => s.closest('tr')
                                        && s.closest('tr').querySelector('.from-above')
                                        && s.querySelector('input[value=none] + label')
                                        && s.querySelector('input[value=none] + label')
                                             .textContent.trim() === '없음').length,
            };
        }""")
        if not inh["notes"]:
            bad("상속 행이 하나도 없어 확인하지 못했다")
        else:
            if not inh["insideControl"]:
                ok("내려온 권한이 선택 컨트롤 밖에 있다", f"{inh['notes']}줄 · {inh['sample']}")
            else:
                bad("내려온 권한이 아직 컨트롤 안에 있다", json.dumps(inh))

            if inh["named"] == inh["notes"]:
                ok("내려온 권한이 어느 폴더에서 왔는지 말한다", inh["sample"])
            else:
                bad("출처 폴더가 적혀 있지 않다", json.dumps(inh))

            if not inh["withNone"]:
                ok("상속 행에는 ‘없음’이 없다", f"상속 행 {inh['notes']}개")
            else:
                bad("상속 행이 ‘없음’을 제안한다", json.dumps(inh))

        if not inh["inheritLabels"] and not inh["oldWords"]:
            ok("컨트롤에 ‘상속 읽기’·‘읽기’·‘쓰기’가 없다")
        else:
            bad("옛 라벨이 남아 있다", json.dumps(inh))

        legend = page.evaluate("""() => {
            const l = document.querySelector('.grid-legend');
            return l ? l.textContent.replace(/\\s+/g, ' ').trim() : ''; }""")
        if "내려받기" in legend and "올리기까지" in legend and "↳" in legend:
            ok("두 낱말과 ↳ 가 무엇인지 표 위에 적혀 있다", legend[:70])
        else:
            bad("권한 낱말 설명이 없다", legend[:90])

        # ── 3. folders load on demand, and an empty one says so ──────────
        head("폴더는 눌렀을 때 불러온다")
        before = page.eval_on_selector_all(".grid tr", "e => e.length")
        page.eval_on_selector_all(
            ".grid tr:not(.bucket-row) .twisty[aria-expanded=false]",
            "els => els.length && els[0].click()")
        page.wait_for_timeout(1200)
        after = page.eval_on_selector_all(".grid tr", "e => e.length")
        placeholder = page.eval_on_selector_all(
            ".grid tr.loading", "e => e.map(x => x.textContent.trim())")
        if after > before or placeholder:
            ok("폴더를 펼치면 행이 늘거나 ‘없음’을 알려 준다",
               f"{before} → {after} {placeholder}")
        else:
            bad("폴더를 펼쳐도 아무 반응이 없다", f"{before} → {after}")

        # ── 4. the preview dialog ────────────────────────────────────────
        head("저장 전 미리보기")
        page.goto(f"{subject}?tab=access", wait_until="networkidle")
        page.eval_on_selector_all(
            ".grid tr:not(.bucket-row) .seg input[value=write]",
            "els => els.length && els[0].click()")
        page.wait_for_timeout(200)
        page.click("#savebar button[type=submit]")
        page.wait_for_timeout(1500)
        dlg = page.evaluate("""() => {
            const d = document.querySelector('#confirm');
            return {open: d.open, rows: d.querySelectorAll('.diff-row').length,
                    text: (d.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 90)};
        }""")
        if dlg["open"] and dlg["rows"] >= 1:
            ok("미리보기가 바뀌는 줄을 보여 준다", dlg["text"])
        else:
            bad("미리보기가 열리지 않거나 비어 있다", json.dumps(dlg, ensure_ascii=False))
        page.keyboard.press("Escape")

        # ── 5. one client, and it is rclone ──────────────────────────────
        #  mc is not installable any more (dl.min.io answers 410 Gone), so no
        #  screen may hand out an mc command. The whole tab is read, not just
        #  the command boxes: the notes around them used to name mc too.
        head("클라이언트 — rclone 하나로만 안내한다")
        page.goto(f"{subject}?tab=reach", wait_until="networkidle")
        cmds = page.evaluate(
            "() => [...document.querySelectorAll('#reach code')].map(e => e.textContent.trim())")
        tabtext = page.inner_text("main")
        stray = [c for c in cmds if c.split(" ")[0] in ("mc", "mcli")]
        if cmds and not stray:
            ok(f"명령 {len(cmds)}개가 모두 rclone", " / ".join(c[:40] for c in cmds[:3]))
        else:
            bad("mc 명령이 아직 남아 있다", json.dumps(stray, ensure_ascii=False))

        if "mc " not in tabtext and "alias set" not in tabtext:
            ok("설명 문구에도 mc가 없다")
        else:
            bad("설명 문구가 mc를 언급한다",
                next((l for l in tabtext.splitlines() if "mc " in l or "alias set" in l), ""))

        if page.query_selector("[data-tool-pick]") is None:
            ok("클라이언트 고르는 전환 버튼이 사라졌다")
        else:
            bad("클라이언트 전환 버튼이 남아 있다")

        reg = next((c for c in cmds if c.startswith("rclone config create")), "")
        if "provider Minio" in reg and "endpoint " in reg:
            ok("등록 명령이 provider와 endpoint를 모두 담는다", reg[:70])
        else:
            bad("등록 명령이 올바르지 않다", reg[:90])

        # ── 5b. the file explorer's destructive paths ───────────────────
        head("파일 관리 — 지우기는 이름을 다 칠 때까지 잠겨 있다")
        page.goto(f"{BASE}/files/neuropathology-consortium?prefix=Hippocampus/",
                  wait_until="networkidle")

        page.click("[data-delete][data-kind=folder]")
        page.wait_for_selector("#deleter[open]", timeout=10000)
        go = page.locator("#deleter button[type=submit]")
        ok("확인 전에는 지우기 버튼이 잠겨 있다") if go.is_disabled() else \
            bad("확인 문구 없이도 지우기를 누를 수 있다", "버튼이 활성 상태")

        leaf = page.eval_on_selector("#deleter [data-leaf]", "e => e.textContent")
        page.fill("#deleter [name=confirm]", "틀린이름")
        ok("이름이 다르면 계속 잠겨 있다") if go.is_disabled() else \
            bad("이름이 달라도 버튼이 열린다", "버튼이 활성 상태")

        page.fill("#deleter [name=confirm]", leaf)
        ok("이름을 맞게 치면 열린다") if not go.is_disabled() else \
            bad("맞게 쳤는데도 잠겨 있다", "버튼이 비활성 상태")

        page.wait_for_function(
            "() => /파일 .*개/.test(document.querySelector('#deleter [data-tally]').textContent)",
            timeout=15000)
        tally = page.eval_on_selector("#deleter [data-tally]", "e => e.textContent")
        ok(f"지우기 전에 사라질 양을 알려 준다  [90m{tally.strip()}[0m") if "개" in tally else \
            bad("폴더 안에 무엇이 있는지 말해 주지 않는다", tally)
        page.keyboard.press("Escape")

        head("파일 관리 — 올리기는 브라우저가 MinIO로 바로 보낸다")
        page.click("[data-open=upload]")
        page.wait_for_selector("#upload[open]", timeout=10000)
        ok("파일을 끌어다 놓는 자리가 있다") if page.locator("#drop").is_visible() else \
            bad("업로드 영역이 보이지 않는다", "")
        page.keyboard.press("Escape")

        # ── the self-service password page, outside the admin chrome ─────
        head("내 비밀번호 바꾸기 — 관리자가 아닌 사람의 쪽")
        pw_url = f"{BASE}/password"
        page.goto(f"{BASE}/login", wait_until="networkidle")
        anon = browser.new_context(viewport={"width": 1280, "height": 900})
        ap = anon.new_page()
        ap.goto(f"{BASE}/login", wait_until="networkidle")
        link = ap.locator("a[href$='/password']")
        if link.count() == 1:
            link.click()
            ap.wait_for_load_state("networkidle")
            ok("로그인 화면에서 한 번에 간다") if ap.url.endswith("/password") else \
                bad("로그인 화면의 링크", ap.url)
        else:
            bad("로그인 화면에 비밀번호 바꾸기 링크가 없다", str(link.count()))
        labels = ap.eval_on_selector_all(
            "form input", "els => els.map(e => e.closest('label') ? 1 : 0)")
        ok("칸 네 개 모두 이름이 붙어 있다") if labels == [1, 1, 1, 1] else \
            bad("이름 없는 칸", str(labels))
        auto = ap.eval_on_selector_all(
            "form input", "els => els.map(e => e.autocomplete)")
        if auto == ["username", "current-password", "new-password", "new-password"]:
            ok("비밀번호 관리자가 알아보게 autocomplete가 맞다")
        else:
            bad("autocomplete", str(auto))
        ap.fill("input[name=user]", "kim-researcher")
        ap.fill("input[name=current_password]", "definitely-wrong-1")
        ap.fill("input[name=new_password]", "another-password-1")
        ap.fill("input[name=new_password2]", "another-password-1")
        ap.click("button[type=submit]")
        ap.wait_for_load_state("networkidle")
        err = ap.locator(".flash.bad[role=alert]")
        kept = ap.input_value("input[name=user]")
        if err.count() == 1 and kept == "kim-researcher":
            ok("틀리면 알려 주고, 이름은 다시 치지 않아도 된다", err.inner_text().strip()[:40])
        else:
            bad("틀렸을 때", f"alert {err.count()} · 이름 {kept!r}")
        spills = []
        widths_pw = [1920, 1280, 620, 390]
        for w in widths_pw:
            ap.set_viewport_size({"width": w, "height": 900})
            ap.goto(pw_url, wait_until="networkidle")
            over = ap.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
            if over > 1:
                spills.append(f"{w}px +{over}")
        ok(f"가로 넘침 없음 ({', '.join(map(str, widths_pw))})") if not spills else \
            bad("가로 넘침", "; ".join(spills))
        low = [c for c in ap.evaluate(CONTRAST_JS, ".login-foot, .field span, .btn, .flash, "
                                      ".brand .name, .pw-rule, .pw-next, .pw-notes li")
               if c["ratio"] < c["need"]]
        ok("글자 대비 — WCAG AA") if not low else bad("글자 대비", "; ".join(
            f"{c['text']!r} {c['ratio']}:1" for c in low[:3]))
        anon.close()

        # ── 6. every page: overflow, names, ids, contrast ────────────────
        pages = {
            "사람 목록": f"{BASE}/people",
            "그룹 목록": f"{BASE}/people?tab=groups",
            "폴더 권한": f"{subject}?tab=access",
            "볼 수 있는 것": f"{subject}?tab=reach",
            "계정": f"{subject}?tab=account",
            "정책 원문": f"{subject}?tab=policy",
            "버킷 목록": f"{BASE}/files",
            "폴더 탐색": f"{BASE}/files/neuropathology-consortium",
            "폴더 안": f"{BASE}/files/neuropathology-consortium?prefix=Hippocampus/",
            "폴더 권한 주기": f"{BASE}/files/neuropathology-consortium/grant?prefix=Hippocampus/",
            "설정": f"{BASE}/settings",
            "파일 찾기": f"{BASE}/files/neuropathology-consortium/search?q=sample",
            "새로 만들기": f"{BASE}/people/new?kind=user",
        }
        widths = [1920, 1440, 1280, 900, 620, 390]

        head("가로 넘침 — 어느 폭에서도 옆으로 밀리지 않는다")
        for name, url in pages.items():
            spills = []
            for w in widths:
                page.set_viewport_size({"width": w, "height": 900})
                page.goto(url, wait_until="networkidle")
                over = page.evaluate(
                    "() => document.documentElement.scrollWidth - window.innerWidth")
                if over > 1:
                    culprit = page.evaluate("""() => {
                        const w = window.innerWidth;
                        const el = [...document.querySelectorAll('*')]
                            .find(e => e.getBoundingClientRect().right > w + 1);
                        return el ? el.tagName + '.' + el.className.toString().slice(0,30) : '?';
                    }""")
                    spills.append(f"{w}px +{over} ({culprit})")
            ok(f"{name}") if not spills else bad(f"{name}", "; ".join(spills))
        head("넓은 화면 — 한 줄의 양 끝이 화면 양 끝으로 벌어지지 않는다")
        # Rows whose name sat at x=70 and whose buttons sat at x=1940 were
        # unreadable as rows. The content column is capped; measure it.
        page.set_viewport_size({"width": 1920, "height": 1080})
        for name, url in pages.items():
            page.goto(url, wait_until="networkidle")
            w = page.evaluate("""() => {
                const el = document.querySelector('.wrap');
                if (!el) return null;
                const cs = getComputedStyle(el);
                return el.clientWidth
                     - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
            }""")
            if w is None:
                bad(f"{name}", ".wrap 를 찾지 못했습니다")
            elif w > 1260:
                bad(f"{name}", f"본문 폭 {w:.0f}px — 1240px 를 넘습니다")
            else:
                ok(f"{name}  본문 {w:.0f}px")
        page.set_viewport_size({"width": 1280, "height": 900})

        head("폴더 트리 — 비어 있는 폴더를 여닫아도 줄이 쌓이지 않는다")
        # The "no subfolders" row used to be invisible to the collapse code,
        # so every open left another copy behind.
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(f"{subject}?tab=access", wait_until="networkidle")
        leaf = None
        for _ in range(6):
            twisties = page.locator('tr:not(.note-row) .twisty[aria-expanded="false"]')
            if twisties.count() == 0:
                break
            #  A locator re-resolves on every use, and the twisty we just
            #  clicked no longer matches the selector, so the next click
            #  would land on a different row. Freeze the element.
            t = twisties.first.element_handle()
            t.click()
            page.wait_for_timeout(500)
            if page.locator("tr.note-row").count() > 0:
                leaf = t
                break
        if leaf is None:
            bad("빈 폴더 찾기", "하위 폴더 없는 폴더를 찾지 못했습니다")
        else:
            first = page.locator("tr.note-row").count()
            leaf.click(); page.wait_for_timeout(400)
            closed = page.locator("tr.note-row").count()
            leaf.click(); page.wait_for_timeout(600)
            again = page.locator("tr.note-row").count()
            if first == 1 and closed == 0 and again == 1:
                ok("열기 1줄 · 접기 0줄 · 다시 열기 1줄")
            else:
                bad("여닫기", f"열기 {first}줄, 접기 {closed}줄, 다시 열기 {again}줄")
            box = page.locator("tr.note-row td").first.bounding_box()
            wrap = page.locator(".wrap").first.bounding_box()
            if box and wrap and box["x"] < wrap["x"] + wrap["width"] / 2:
                ok("안내 문구가 폴더 쪽에 붙어 있다")
            else:
                bad("안내 문구 위치", "표 오른쪽 끝에 떨어져 있습니다")

        head("모든 조작 요소에 이름이 있다")
        for name, url in pages.items():
            page.goto(url, wait_until="networkidle")
            unnamed = page.evaluate("""() => {
                const named = el => {
                    if (el.getAttribute('aria-label')) return true;
                    if (el.getAttribute('aria-labelledby')) return true;
                    if (el.title) return true;
                    if ((el.textContent || '').trim()) return true;
                    if (el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`)) return true;
                    if (el.closest('label')) return true;
                    return false;
                };
                return [...document.querySelectorAll('button, a[href], input, select')]
                    .filter(e => e.type !== 'hidden' && e.offsetParent !== null && !named(e))
                    .map(e => e.tagName + '.' + e.className.toString().slice(0, 24));
            }""")
            ok(f"{name}") if not unnamed else bad(f"{name}", ", ".join(unnamed[:5]))

        head("id 중복 없음 — 라벨이 엉뚱한 칸을 가리키지 않는다")
        for name, url in pages.items():
            page.goto(url, wait_until="networkidle")
            dupes = page.evaluate("""() => {
                const seen = {}, dup = [];
                document.querySelectorAll('[id]').forEach(e => {
                    if (seen[e.id]) dup.push(e.id); else seen[e.id] = 1;
                });
                return [...new Set(dup)];
            }""")
            ok(f"{name}") if not dupes else bad(f"{name}", ", ".join(dupes[:5]))

        # Both themes, because a palette that only passes in one is a palette
        # half the people reading this screen will struggle with.
        sel = ("h1, h2, th, td, .lede, .hint, .muted, .pill, .btn, .tabs a, "
               ".side nav a, .cmd code, .note, .seg label, .crumb, .who, "
               ".card > header, .cmd-label, .empty, .brand .name, .brand .tag, "
               ".chip, .toolbar, .picked-bar, .kbd, .bucket-card .nm, "
               ".bucket-card .stat, .switchbox, .preview-meta, .tally, .linklike")
        for theme in ("light", "dark"):
            head(f"글자 대비 — WCAG AA ({'밝게' if theme == 'light' else '어둡게'})")
            page.goto(f"{BASE}/people", wait_until="networkidle")
            page.evaluate("t => localStorage.setItem('bidas.manage.theme', t)", theme)
            for name, url in pages.items():
                page.goto(url, wait_until="networkidle")
                got = page.eval_on_selector(
                    ":root", "e => e.getAttribute('data-theme')")
                if got != theme:
                    bad(f"{name}", f"테마가 {got} 로 적용됨")
                    continue
                low = [c for c in page.evaluate(CONTRAST_JS, sel) if c["ratio"] < c["need"]]
                if not low:
                    ok(f"{name}")
                else:
                    worst = sorted(low, key=lambda c: c["ratio"])[:3]
                    bad(f"{name}", "; ".join(
                        f"{c['text']!r} {c['ratio']}:1 (필요 {c['need']})" for c in worst))
        page.goto(f"{BASE}/people", wait_until="networkidle")
        page.evaluate("localStorage.removeItem('bidas.manage.theme')")

        head("브라우저 콘솔과 네트워크")
        hard = [e for e in errors if "favicon" not in e]
        ok("콘솔 오류 없음") if not hard else bad("콘솔 오류", "; ".join(hard[:3]))
        broken = [r for r in requests_failed if "favicon" not in r]
        ok("실패한 요청 없음") if not broken else bad("요청 실패", "; ".join(broken[:3]))

        head("내부 링크가 모두 살아 있다")
        page.goto(f"{BASE}/people", wait_until="networkidle")
        links = set()
        for name, url in pages.items():
            page.goto(url, wait_until="networkidle")
            links |= set(page.eval_on_selector_all(
                "a[href]",
                "els => els.map(e => e.getAttribute('href'))"))
        origin = re.match(r"(https?://[^/]+)", BASE).group(1)
        internal = sorted(h for h in links if h and h.startswith("/")
                          and not h.startswith("/minio"))
        dead = []
        for href in internal:
            r = ctx.request.get(origin + href)
            if r.status >= 400:
                dead.append(f"{href} → {r.status}")
        ok(f"내부 링크 {len(internal)}개", "모두 200") if not dead else \
            bad("끊긴 링크", "; ".join(dead[:5]))

        browser.close()
    return report()


def report() -> int:
    print("\n" + "─" * 60)
    if fails:
        print(f"{R}{len(fails)}개 실패{O} / 검사 {checks}개")
        for f in fails:
            print(f"  · {f}")
        return 1
    print(f"{G}전부 통과{O} — 검사 {checks}개")
    return 0


if __name__ == "__main__":
    sys.exit(main())
