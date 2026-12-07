"""前端与接口的最小可运行验证：只用 Flask，不加载模型。"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flask import Flask

from src.pipeline_safety.config import load_config
from src.pipeline_safety.events import EventStore
from src.pipeline_safety.safety_web import register_safety

CONFIG = load_config(ROOT / "config" / "safety" / "default.json")
# 用临时库，别碰现场的事件库。
_TMP = Path(tempfile.mkdtemp(prefix="ipg-test-"))
CONFIG["alerts"]["database"] = str(_TMP / "events.db")
CONFIG["alerts"]["snapshot_directory"] = str(_TMP / "snapshots")

failures = []


def check(label, condition, extra=""):
    if condition:
        print(f"  ✓ {label}")
    else:
        failures.append(f"{label} {extra}")
        print(f"  ✗ {label} {extra}")


def main() -> int:
    app = Flask(str(ROOT), template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    register_safety(app, CONFIG)
    client = app.test_client()

    print("\n=== 页面 ===")
    monitor = client.get("/safety/monitor")
    check("监测页 200", monitor.status_code == 200, str(monitor.status_code))
    html = monitor.get_data(as_text=True)
    for needle in ["result-band", "cameraPreview", "zoneCanvas", "alertCount", "announce", "alertFeed"]:
        check(f"监测页含 {needle}", needle in html)
    for banned in ["活跃规则", "持续 ≥", "冷却 ", "duration_seconds", "cooldown_seconds", "耗时"]:
        check(f"监测页不含 {banned}", banned not in html)

    events = client.get("/safety/events")
    check("事件中心 200", events.status_code == 200, str(events.status_code))
    ehtml = events.get_data(as_text=True)
    for needle in ["eventsBody", "filterSeg", "totalCount", "topRisk"]:
        check(f"事件页含 {needle}", needle in ehtml)

    print("\n=== 接口 ===")
    config = client.get("/safety/api/config").get_json()
    zones = config.get("zones") or {}
    check("config 返回 zones", bool(zones))
    check("zones 有危险区", bool(zones.get("danger")))
    check("zones 有作业区", bool(zones.get("work")))
    check("zones 有双手操作位", len(zones.get("two_hand") or []) == 2)
    check("危险区坐标与规则一致",
          zones.get("danger", {}).get("polygon") == CONFIG["rules"][5]["polygon"],
          str(zones.get("danger")))

    speaker = client.get("/safety/api/speaker").get_json()
    check("speaker 接口有 state", speaker.get("state") in ("idle", "speaking", "disabled", "error"))

    listing = client.get("/safety/api/events?limit=5").get_json()
    check("events 接口返回数组", isinstance(listing, list))

    rules_resp = client.get("/safety/api/rules").get_json()
    check("rules 接口返回规则列表", len(rules_resp.get("rules") or []) >= 14)
    toggle_off = client.post("/safety/api/rules/missing_safety_helmet", json={"enabled": False}).get_json()
    check("单条规则关闭成功", toggle_off.get("ok") is True and toggle_off.get("enabled") is False)
    toggle_on = client.post("/safety/api/rules/missing_safety_helmet", json={"enabled": True}).get_json()
    check("单条规则重新开启成功", toggle_on.get("ok") is True and toggle_on.get("enabled") is True)

    print("\n=== 事件字段 ===")
    store = EventStore(CONFIG["alerts"]["database"])
    from src.pipeline_safety.types import Alert
    event_id = store.add("1号工位", Alert(
        rule_id="test_rule", rule_type="bend", rule_name="过度弯腰", severity="high",
        track_id=1, message="请注意，测试告警", details={"torso_angle": 58.6, "threshold": 42.0},
    ), None)
    store.mark_voiced(event_id)
    rows = store.list(limit=5)
    row = next(item for item in rows if item["id"] == event_id)
    check("事件有 voice_spoken_at", row.get("voice_spoken_at") is not None)
    check("事件有 details", row.get("details", {}).get("torso_angle") == 58.6)
    check("事件有 acknowledged", "acknowledged" in row)

    print("\n=== 帧接口（无模型时应优雅报错） ===")
    frame = client.post("/safety/api/frame", data={})
    # 没装 ultralytics 时引擎起不来：返回干净的 json 错误，不抛栈。
    check("缺 frame 返回 4xx/503", frame.status_code in (400, 503), str(frame.status_code))
    body = frame.get_json()
    check("错误响应是 json", body.get("status") == "error", str(body))
    check("错误响应带人话提示", bool(body.get("detail")), str(body))

    print("\n" + "=" * 60)
    if failures:
        print("失败：")
        for item in failures:
            print(f"  ✗ {item}")
        return 1
    print("全部通过 ✓")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
