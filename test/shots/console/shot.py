import os, json
from playwright.sync_api import sync_playwright
USER, PASS = os.environ["MINIO_ROOT_USER"], os.environ["MINIO_ROOT_PASSWORD"]
URL = os.environ.get("CONSOLE_URL", "http://proxy/minio/")
with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox"])
    pg = b.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
    pg.goto(URL, wait_until="networkidle", timeout=60000)
    try:
        pg.fill('input[name="accessKey"], #accessKey', USER)
        pg.fill('input[name="secretKey"], #secretKey', PASS)
        pg.keyboard.press("Enter"); pg.wait_for_timeout(4000)
    except Exception as e: print("login:", e)
    for sel in ['button:has-text("Acknowledge")', 'button:has-text("Accept")']:
        try: pg.click(sel, timeout=2000); pg.wait_for_timeout(800)
        except Exception: pass
    pg.screenshot(path="/out/console-1-landing.png")
    for name, frag in [("buckets","buckets"),("users","identity/users"),("policies","access/policies")]:
        try:
            pg.goto(URL.rstrip("/")+"/"+frag, wait_until="networkidle", timeout=30000)
            pg.wait_for_timeout(1800); pg.screenshot(path=f"/out/console-2-{name}.png")
        except Exception as e: print(name, e)
    info = pg.evaluate("""() => {
      const m = el => { if(!el) return null; const s=getComputedStyle(el);
        return {bg:s.backgroundColor,fg:s.color,font:s.fontFamily,size:s.fontSize,
                weight:s.fontWeight,rad:s.borderRadius,pad:s.padding,bd:s.border,
                w:el.getBoundingClientRect().width,h:el.getBoundingClientRect().height}; };
      const txt = t => [...document.querySelectorAll('button,a')].find(e=>e.textContent.trim()===t);
      const nav = [...document.querySelectorAll('div,nav,aside')]
        .find(e=>getComputedStyle(e).backgroundColor==='rgb(6, 39, 78)' && e.getBoundingClientRect().height>500);
      const navlink = nav && nav.querySelector('a');
      return {body:m(document.body), nav:m(nav), navlink:m(navlink),
              h1:m(document.querySelector('h1,h2,[class*=title]')),
              primary:m(txt('Upload')||document.querySelector('button')),
              table:m(document.querySelector('table, [role=table]')),
              th:m(document.querySelector('th,[role=columnheader]')),
              card:m(document.querySelector('[class*=Paper],[class*=card],[class*=box]'))};
    }""")
    print(json.dumps(info, indent=1, ensure_ascii=False))
    b.close()
