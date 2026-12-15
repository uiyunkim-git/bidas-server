"""Drive the real screens in a real browser and save what they look like.

Two widths: a laptop and a phone (iPhone 14 metrics). The phone pass is not
decoration -- the grid is a table, and a table is exactly the thing that stops
working on a narrow screen, so it is worth looking at rather than assuming.
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import re

import requests
from playwright.sync_api import sync_playwright

MANAGE = os.environ.get("MANAGE_URL", "http://proxy/manage")
USER = os.environ["MINIO_ROOT_USER"]
PASS = os.environ["MINIO_ROOT_PASSWORD"]
OUT = pathlib.Path("/out")

DEMO = "kim-researcher"
DEMO_PW = "example-password-123"
GROUP = "2026-depression-cohort"
NEURO = "neuropathology-consortium"
NEW = "new-collection"
ARRAY = "array-collection"


def field(bucket: str, prefix: str) -> str:
    raw = json.dumps([bucket, prefix], ensure_ascii=False).encode()
    return "g:" + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def csrf(s: requests.Session, url: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', s.get(url).text).group(1)


def seed() -> None:
    """A believable example, so the screenshots show something worth reading."""
    s = requests.Session()
    s.post(
        f"{MANAGE}/login",
        data={"access_key": USER, "secret_key": PASS},
        allow_redirects=False,
    )
    for name in (DEMO, "lee-analyst", "park-pipeline"):
        s.post(
            f"{MANAGE}/people/new",
            data={
                "csrf": csrf(s, f"{MANAGE}/people/new"),
                "kind": "user",
                "name": name,
                "password": DEMO_PW,
            },
        )
    s.post(
        f"{MANAGE}/people/new",
        data=[
            ("csrf", csrf(s, f"{MANAGE}/people/new?kind=group")),
            ("kind", "group"),
            ("name", GROUP),
            ("members", "lee-analyst"),
            ("members", DEMO),
        ],
    )
    s.post(
        f"{MANAGE}/people/group/{GROUP}/access",
        data=[
            ("csrf", csrf(s, f"{MANAGE}/people/group/{GROUP}")),
            (field("depression-collection", "Prefrontal_Cortex/"), "read"),
        ],
    )
    s.post(
        f"{MANAGE}/people/user/{DEMO}/access",
        data=[
            ("csrf", csrf(s, f"{MANAGE}/people/user/{DEMO}")),
            (field(NEURO, "Hippocampus/"), "read"),
            (field(NEURO, "Cerebellum/"), "read"),
            (field(NEW, "Prefrontal_Cortex/"), "write"),
            (field(ARRAY, ""), "read"),
        ],
    )


def main() -> None:
    seed()
    OUT.mkdir(parents=True, exist_ok=True)
    shots: list[str] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch()

        for tag, size, mobile in (
            # 1280 hid a real fault for a while: at 1920 a row's name and its
            # buttons ended up at opposite edges of the screen. Wide is not
            # the same as roomy, so it gets its own pass.
            ("wide", {"width": 1920, "height": 1080}, False),
            ("desktop", {"width": 1280, "height": 900}, False),
            ("phone", {"width": 390, "height": 844}, True),
        ):
            ctx = browser.new_context(
                viewport=size,
                device_scale_factor=2,
                is_mobile=mobile,
                has_touch=mobile,
                locale="ko-KR",
            )
            page = ctx.new_page()

            def shot(name: str, full: bool = True) -> None:
                path = OUT / f"{tag}-{name}.png"
                page.screenshot(path=str(path), full_page=full)
                shots.append(path.name)
                print(f"  {path.name}")

            print(f"{tag}:")
            page.goto(f"{MANAGE}/login", wait_until="networkidle")
            shot("1-login")
            page.goto(f"{MANAGE}/password", wait_until="networkidle")
            shot("1b-password")
            page.goto(f"{MANAGE}/login", wait_until="networkidle")

            page.fill('input[name="access_key"]', USER)
            page.fill('input[name="secret_key"]', PASS)
            page.click('button[type="submit"]')
            page.wait_for_url(re.compile(r"/people$"))
            page.wait_for_load_state("networkidle")
            shot("2-people")

            page.goto(f"{MANAGE}/people/user/{DEMO}", wait_until="networkidle")
            # Open any bucket the server did not already open for us: a row
            # holding a grant comes back expanded, and clicking it would shut it.
            for bucket in (NEURO, NEW, ARRAY):
                tw = page.locator(f'tr[data-path="{bucket}/"] .twisty')
                if tw.count() and tw.first.get_attribute("aria-expanded") == "false":
                    tw.first.click()
                    page.wait_for_timeout(800)
            # Viewport-sized: the save bar is sticky, and a full-page capture
            # would paint it across the middle of the table.
            shot("3-grid", full=False)

            # The confirmation that appears before anything is written. The
            # radio itself is visually hidden, so press its label.
            page.locator(
                'tr[data-path="%s/Hippocampus/"] .seg label' % NEURO
            ).nth(2).click()
            page.click('#grid button[type="submit"]')
            page.wait_for_selector("#confirm[open]", timeout=15000)
            page.wait_for_timeout(400)
            shot("4-preview", full=False)
            page.keyboard.press("Escape")

            page.goto(f"{MANAGE}/people/user/{DEMO}?tab=reach", wait_until="networkidle")
            shot("5-reach")

            page.goto(f"{MANAGE}/people/user/{DEMO}?tab=account", wait_until="networkidle")
            shot("6-account")

            page.goto(f"{MANAGE}/people/group/{GROUP}", wait_until="networkidle")
            shot("7-group")

            page.goto(f"{MANAGE}/files", wait_until="networkidle")
            shot("8-files")

            page.click("[data-open=newbucket]")
            page.wait_for_selector("#newbucket[open]", timeout=10000)
            page.wait_for_timeout(350)
            shot("8b-newbucket", full=False)
            page.keyboard.press("Escape")

            page.goto(f"{MANAGE}/files/{NEURO}", wait_until="networkidle")
            page.mouse.move(400, 300)
            shot("9-browse")

            page.click("[data-open=bucketcfg]")
            page.wait_for_selector("#bucketcfg[open]", timeout=10000)
            page.wait_for_timeout(350)
            shot("9b-bucketcfg", full=False)
            page.keyboard.press("Escape")

            page.goto(f"{MANAGE}/files/{NEURO}?prefix=Hippocampus/",
                      wait_until="networkidle")
            page.mouse.move(400, 260)
            shot("10-folder")

            page.click("[data-open=upload]")
            page.wait_for_selector("#upload[open]", timeout=10000)
            page.wait_for_timeout(350)
            shot("11-upload", full=False)
            page.keyboard.press("Escape")

            page.click("[data-delete]")
            page.wait_for_selector("#deleter[open]", timeout=10000)
            page.wait_for_timeout(350)
            shot("12-delete", full=False)
            page.keyboard.press("Escape")

            page.goto(f"{MANAGE}/files/{NEURO}/grant?prefix=Hippocampus/",
                      wait_until="networkidle")
            shot("13-grant")

            page.goto(f"{MANAGE}/settings?bucket={NEURO}", wait_until="networkidle")
            shot("14-settings")

            page.goto(f"{MANAGE}/people/user/{DEMO}?tab=policy", wait_until="networkidle")
            shot("15-policy")

            page.goto(f"{MANAGE}/files/{NEURO}/search?q=sample", wait_until="networkidle")
            shot("16-search")

            if not mobile:
                # the pick column is deliberately dropped on a phone, so
                # there is nothing to tick there
                page.goto(f"{MANAGE}/files/{NEURO}?prefix=Hippocampus/",
                          wait_until="networkidle")
                page.check("tbody input[name=keys] >> nth=0")
                page.check("tbody input[name=keys] >> nth=1")
                page.wait_for_timeout(250)
                shot("17-picked")
            page.goto(f"{MANAGE}/files/{NEURO}?prefix=Hippocampus/",
                      wait_until="networkidle")

            page.click("[data-preview-key] >> nth=0")
            page.wait_for_selector("#previewer[open]", timeout=10000)
            page.wait_for_timeout(350)
            page.wait_for_timeout(1200)
            shot("18-preview", full=False)
            page.keyboard.press("Escape")

            page.click("[data-share-key] >> nth=0")
            page.wait_for_selector("#sharer[open]", timeout=10000)
            page.wait_for_timeout(350)
            page.wait_for_timeout(900)
            shot("19-share", full=False)
            page.keyboard.press("Escape")

            # the same screens again, dark
            page.evaluate("localStorage.setItem('bidas.manage.theme', 'dark')")
            page.goto(f"{MANAGE}/files/{NEURO}?prefix=Hippocampus/",
                      wait_until="networkidle")
            shot("20-dark-folder")
            page.goto(f"{MANAGE}/people/user/{DEMO}", wait_until="networkidle")
            shot("21-dark-grid")
            page.evaluate("localStorage.removeItem('bidas.manage.theme')")

            ctx.close()
        browser.close()

    print(f"\n{len(shots)}장 저장: /out")


if __name__ == "__main__":
    main()
