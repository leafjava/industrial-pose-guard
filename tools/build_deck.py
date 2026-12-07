"""把路演稿模板编译成单文件 HTML（图片内嵌 base64）。

模板：deck/roadshow.template.html
产物：deck/roadshow.html  ← 发给别人、传 GitHub、丢进 U 盘，用这一个文件就够了

用法：
    python tools/build_deck.py
图片来源：
    deck/assets/monitor.jpg   监测页截图
    deck/assets/events.jpg    事件中心截图
没有这两张图时会跳过内嵌（模板里的占位符会变成空 src，页面仍可打开）。
"""

from __future__ import annotations

import base64
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "deck" / "roadshow.template.html"
OUTPUT = ROOT / "deck" / "roadshow.html"
ASSETS = ROOT / "deck" / "assets"

SLOTS = {
    "__IMG_MONITOR__": ASSETS / "monitor.jpg",
    "__IMG_EVENTS__": ASSETS / "events.jpg",
}


def data_uri(path: Path) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode()


def main() -> int:
    html = TEMPLATE.read_text(encoding="utf-8")
    for placeholder, path in SLOTS.items():
        if path.is_file():
            html = html.replace(placeholder, data_uri(path))
        else:
            html = html.replace(placeholder, "")
            print(f"缺少 {path.name}，该图位留空")
    OUTPUT.write_text(html, encoding="utf-8")
    print(f"已生成 {OUTPUT.relative_to(ROOT)}  ({OUTPUT.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
