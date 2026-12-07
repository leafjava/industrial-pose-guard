"""把路演稿每一页渲染成图片，用来肉眼检查排版。

需要 playwright（pip install playwright && playwright install chromium）。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("IPG_DECK_SHOTS", tempfile.gettempdir())) / "ipg-deck"
OUT.mkdir(parents=True, exist_ok=True)
DECK = ROOT / "deck" / "roadshow.html"


def main() -> int:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 900}, device_scale_factor=1)
        page.goto(DECK.as_uri(), wait_until="load")
        page.wait_for_timeout(1200)
        total = page.evaluate("document.querySelectorAll('#frame > .slide').length")
        for n in range(total):
            page.evaluate(f"""() => {{
                document.querySelectorAll('#frame > .slide').forEach((s,k)=>s.classList.toggle('is-active',k==={n}));
                const st=document.getElementById('stage');
            }}""")
            page.wait_for_timeout(950)
            page.screenshot(path=str(OUT / f"slide-{n + 1:02d}.png"))
            print(f"slide-{n + 1:02d}.png ok")
        browser.close()
    print("output:", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
