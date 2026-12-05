"""把监测页和事件中心渲染成图片，用来肉眼检查设计。

需要 playwright（pip install playwright && playwright install chromium）。
只用于设计自查，不属于运行时依赖。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flask import Flask

from src.pipeline_safety.config import load_config
from src.pipeline_safety.events import EventStore
from src.pipeline_safety.safety_web import register_safety
from src.pipeline_safety.types import Alert

OUT = Path(os.environ.get("IPG_SHOT_DIR", tempfile.gettempdir())) / "ipg-shots"
OUT.mkdir(parents=True, exist_ok=True)

CONFIG = load_config(ROOT / "config" / "safety" / "default.json")
_TMP = Path(tempfile.mkdtemp(prefix="ipg-shot-"))
CONFIG["alerts"]["database"] = str(_TMP / "events.db")
CONFIG["alerts"]["snapshot_directory"] = str(_TMP / "snapshots")

SEED = [
    ("excessive_bend", "bend", "过度弯腰", "high", "请注意，搬运姿势不规范，请屈膝并保持背部挺直",
     {"torso_angle": 58.6, "threshold": 42.0, "active_duration": 1.8}),
    ("danger_zone_entry", "danger_zone", "进入危险区域", "critical", "请注意，手已进入危险区域，请立即停止并撤离",
     {"entered_keypoints": ["left_wrist"], "part": "手", "active_duration": 0.4}),
    ("hands_off_work_zone", "hands_off_zone", "双手离开作业区", "high", "请注意，双手已离开作业区，请把手放回工位",
     {"hands_at_station": [], "active_duration": 2.1}),
    ("fall_detected", "fall", "疑似跌倒", "critical", "检测到人员疑似跌倒，请立即检查",
     {"torso_angle": 74.2, "bbox_aspect_ratio": 1.4, "active_duration": 0.9}),
    ("missing_safety_helmet", "no_helmet", "未佩戴安全头盔", "high", "请注意，请立即正确佩戴安全头盔",
     {"method": "head_without_helmet", "head_confidence": 0.82, "active_duration": 2.2}),
    ("single_hand_off_station", "single_hand_off", "单手脱离操作位", "high", "请注意，双手操作位缺少一只手，请双手回到操作位",
     {"hands_in_zone": ["left_wrist"], "active_duration": 1.6}),
]

# 用来演示骨架叠加的假人（关键点坐标按 1280×720 画面给）
FAKE_POSE = {
    "track_id": 1,
    "confidence": 0.94,
    "bbox": [400, 120, 620, 720],
    "keypoints": {
        "nose": {"x": 512, "y": 150, "c": 0.95},
        "left_ear": {"x": 480, "y": 162, "c": 0.9},
        "right_ear": {"x": 544, "y": 162, "c": 0.9},
        "left_shoulder": {"x": 435, "y": 250, "c": 0.95},
        "right_shoulder": {"x": 589, "y": 250, "c": 0.95},
        "left_elbow": {"x": 420, "y": 320, "c": 0.93},
        "right_elbow": {"x": 604, "y": 320, "c": 0.93},
        "left_wrist": {"x": 442, "y": 390, "c": 0.91},
        "right_wrist": {"x": 582, "y": 390, "c": 0.91},
        "left_hip": {"x": 461, "y": 480, "c": 0.95},
        "right_hip": {"x": 563, "y": 480, "c": 0.95},
        "left_knee": {"x": 461, "y": 610, "c": 0.94},
        "right_knee": {"x": 563, "y": 610, "c": 0.94},
        "left_ankle": {"x": 461, "y": 700, "c": 0.92},
        "right_ankle": {"x": 563, "y": 700, "c": 0.92},
    },
    "frame": {"width": 1280, "height": 720},
}


def seed():
    store = EventStore(CONFIG["alerts"]["database"])
    for index, (rule_id, rule_type, name, severity, message, details) in enumerate(SEED):
        event_id = store.add("1号工位", Alert(
            rule_id=rule_id, rule_type=rule_type, rule_name=name, severity=severity,
            track_id=index + 1, message=message, details=details,
        ), None)
        if index % 2 == 0:
            store.mark_voiced(event_id)


def main() -> int:
    seed()
    app = Flask(str(ROOT), template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    register_safety(app, CONFIG)
    threading.Thread(target=lambda: app.run(host="127.0.0.1", port=5199, debug=False), daemon=True).start()
    time.sleep(1.5)

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
        page.goto("http://127.0.0.1:5199/safety/monitor", wait_until="networkidle")
        page.wait_for_timeout(1200)

        # 1) 待命状态
        page.screenshot(path=str(OUT / "monitor.png"), full_page=True)
        print("monitor.png ok")

        # 2) 模拟「画面已接入 + 有人在作业 + 触发一条告警」
        script = """() => {
            const panel = document.getElementById('cameraPanel');
            panel.style.background = 'linear-gradient(160deg,#3a4354 0%,#222a37 55%,#171d27 100%)';
            document.getElementById('stageStandby').hidden = true;
            window.IPGMonitor.setPoses([__POSE__]);
            window.IPGMonitor.onNewAlert({
                id: 'demo-1', created_at: new Date().toISOString(),
                rule_id: 'danger_zone_entry', rule_name: '进入危险区域',
                severity: 'critical', message: '请注意，手已进入危险区域，请立即停止并撤离'
            });
        }""".replace("__POSE__", __import__("json").dumps(FAKE_POSE, ensure_ascii=False))
        page.evaluate(script)
        page.wait_for_timeout(700)
        page.screenshot(path=str(OUT / "monitor-alert.png"), full_page=True)
        print("monitor-alert.png ok")

        # 3) 事件中心
        page.goto("http://127.0.0.1:5199/safety/events", wait_until="networkidle")
        page.wait_for_timeout(1200)
        page.screenshot(path=str(OUT / "events.png"), full_page=True)
        print("events.png ok")

        rows = page.query_selector_all("tr.event-row")
        if rows:
            rows[1].click()
            page.wait_for_timeout(600)
            page.screenshot(path=str(OUT / "events-expanded.png"), full_page=True)
            print("events-expanded.png ok")

        page.goto("http://127.0.0.1:5199/safety/", wait_until="networkidle")
        page.wait_for_timeout(1000)
        page.screenshot(path=str(OUT / "home.png"), full_page=True)
        print("home.png ok")

        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
