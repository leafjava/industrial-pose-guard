"""Unit and integration tests for Industrial Pose Guard (pipeline_safety)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.pipeline_safety.config import load_config
from src.pipeline_safety.render import draw_scene
from src.pipeline_safety.rules import RuleEngine
from src.pipeline_safety.safety_web import register_safety
from src.pipeline_safety.types import Keypoint, ObjectDetection, PersonPose


FRAME_SIZE = (1000, 1000)


def make_pose(
    *,
    track_id: int = 1,
    cx: float = 410.0,
    top_y: float = 160.0,
    shoulder_y: float = 280.0,
    hip_y: float = 560.0,
    ankle_y: float = 880.0,
    shoulder_half: float = 70.0,
    left_wrist: tuple[float, float, float] = (320.0, 520.0, 0.9),
    right_wrist: tuple[float, float, float] = (500.0, 520.0, 0.9),
    nose: tuple[float, float, float] | None = None,
    left_ear: tuple[float, float, float] | None = None,
    right_ear: tuple[float, float, float] | None = None,
    left_ankle: tuple[float, float, float] | None = None,
    right_ankle: tuple[float, float, float] | None = None,
    shoulder_dx: float = 0.0,
    bbox: tuple[float, float, float, float] | None = None,
) -> PersonPose:
    ls_x = cx - shoulder_half + shoulder_dx
    rs_x = cx + shoulder_half + shoulder_dx
    lh_x = cx - 45.0
    rh_x = cx + 45.0
    nose_pt = nose or (cx + shoulder_dx, top_y + 45.0, 0.9)
    le_pt = left_ear or (cx - 28.0 + shoulder_dx, top_y + 45.0, 0.9)
    re_pt = right_ear or (cx + 28.0 + shoulder_dx, top_y + 45.0, 0.9)
    la_pt = left_ankle or (cx - 40.0, ankle_y, 0.9)
    ra_pt = right_ankle or (cx + 40.0, ankle_y, 0.9)
    box = bbox or (cx - 110.0, top_y, cx + 110.0, ankle_y + 20.0)
    keypoints = {
        "nose": Keypoint(*nose_pt),
        "left_ear": Keypoint(*le_pt),
        "right_ear": Keypoint(*re_pt),
        "left_shoulder": Keypoint(ls_x, shoulder_y, 0.9),
        "right_shoulder": Keypoint(rs_x, shoulder_y, 0.9),
        "left_elbow": Keypoint(ls_x - 10.0, (shoulder_y + left_wrist[1]) / 2.0, 0.9),
        "right_elbow": Keypoint(rs_x + 10.0, (shoulder_y + right_wrist[1]) / 2.0, 0.9),
        "left_wrist": Keypoint(*left_wrist),
        "right_wrist": Keypoint(*right_wrist),
        "left_hip": Keypoint(lh_x, hip_y, 0.9),
        "right_hip": Keypoint(rh_x, hip_y, 0.9),
        "left_knee": Keypoint(lh_x, (hip_y + ankle_y) / 2.0, 0.9),
        "right_knee": Keypoint(rh_x, (hip_y + ankle_y) / 2.0, 0.9),
        "left_ankle": Keypoint(*la_pt),
        "right_ankle": Keypoint(*ra_pt),
    }
    return PersonPose(track_id=track_id, bbox=box, confidence=0.92, keypoints=keypoints)


class PipelineSafetyRuleTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(ROOT / "config" / "safety" / "default.json")
        self.engine = RuleEngine(
            self.cfg["rules"],
            float(self.cfg["model"]["keypoint_confidence"]),
            float(self.cfg["alerts"]["default_cooldown_seconds"]),
        )

    def _rule_engine_only(self, rule_id: str, force_enable: bool = False) -> RuleEngine:
        specs = []
        for rule in self.cfg["rules"]:
            if rule["id"] == rule_id:
                spec = dict(rule)
                if force_enable:
                    spec["enabled"] = True
                specs.append(spec)
        self.assertEqual(len(specs), 1, f"rule {rule_id} not found")
        return RuleEngine(specs, 0.35, 8.0)

    def test_default_config_loads_zones_for_red_green_yellow(self):
        zones = self.engine.normalized_zones()
        roles = [z["role"] for z in zones]
        self.assertIn("work", roles)
        self.assertIn("danger", roles)
        self.assertEqual(roles.count("hands"), 2)

        overlays = self.engine.polygons(FRAME_SIZE)
        self.assertEqual(len(overlays), 4)
        frame = np.zeros((360, 640, 3), dtype=np.uint8)
        rendered = draw_scene(frame, [make_pose()], overlays, 0.35, alert_track_ids={1})
        self.assertEqual(rendered.shape, (360, 640, 3))

    def test_p0_existing_bend_does_not_collide_with_hands_stopped(self):
        # 躯干明显前倾（约 55°），双手不动
        pose = make_pose(
            shoulder_y=450.0,
            hip_y=560.0,
            shoulder_dx=160.0,
            left_wrist=(350.0, 560.0, 0.9),
            right_wrist=(480.0, 560.0, 0.9),
        )
        alerts = []
        for step in range(8):
            alerts.extend(self.engine.evaluate_scene([pose], FRAME_SIZE, now=step * 0.5))
        rule_ids = {a.rule_id for a in alerts}
        self.assertIn("excessive_bend", rule_ids)
        self.assertNotIn("hands_stopped_moving", rule_ids)

    def test_p0_and_p1_danger_zone_splits_hand_and_foot_messages(self):
        hand_engine = self._rule_engine_only("danger_zone_entry")
        hand_pose = make_pose(right_wrist=(820.0, 500.0, 0.9))
        alerts = []
        for t in (0.0, 0.25, 0.5):
            alerts.extend(hand_engine.evaluate_scene([hand_pose], FRAME_SIZE, now=t))
        self.assertEqual(len(alerts), 1)
        self.assertIn("手已进入危险区域", alerts[0].message)
        self.assertEqual(alerts[0].details.get("body_part"), "hand")

        foot_engine = self._rule_engine_only("danger_zone_entry")
        foot_pose = make_pose(right_ankle=(820.0, 820.0, 0.9))
        foot_alerts = []
        for t in (0.0, 0.25, 0.5):
            foot_alerts.extend(foot_engine.evaluate_scene([foot_pose], FRAME_SIZE, now=t))
        self.assertEqual(len(foot_alerts), 1)
        self.assertIn("脚已进入危险区域", foot_alerts[0].message)
        self.assertEqual(foot_alerts[0].details.get("body_part"), "foot")

    def test_p0_existing_fall_unconscious_drowsy_and_no_helmet(self):
        # Fall + Unconscious
        lying_pose = make_pose(
            cx=420.0,
            shoulder_y=600.0,
            hip_y=615.0,
            shoulder_dx=220.0,
            bbox=(200.0, 500.0, 720.0, 720.0),
        )
        fall_engine = self._rule_engine_only("fall_detected")
        fall_alerts = []
        for step in range(4):
            fall_alerts.extend(fall_engine.evaluate_scene([lying_pose], FRAME_SIZE, now=step * 0.4))
        self.assertTrue(any(a.rule_id == "fall_detected" and a.severity == "critical" for a in fall_alerts))

        unconscious_engine = self._rule_engine_only("possible_unconsciousness")
        unconscious_alerts = []
        for step in range(10):
            unconscious_alerts.extend(unconscious_engine.evaluate_scene([lying_pose], FRAME_SIZE, now=step * 0.5))
        self.assertTrue(
            any(a.rule_id == "possible_unconsciousness" and a.severity == "critical" for a in unconscious_alerts)
        )

        # Drowsy
        drowsy_engine = self._rule_engine_only("possible_drowsiness")
        drowsy_pose = make_pose(nose=(410.0, 290.0, 0.9))
        drowsy_alerts = []
        for step in range(28):
            drowsy_alerts.extend(drowsy_engine.evaluate_scene([drowsy_pose], FRAME_SIZE, now=step * 0.5))
        self.assertTrue(any(a.rule_id == "possible_drowsiness" for a in drowsy_alerts))

        # No helmet
        helmet_engine = self._rule_engine_only("missing_safety_helmet")
        pose = make_pose()
        objects = [ObjectDetection(label="head", bbox=(380.0, 170.0, 440.0, 230.0), confidence=0.88)]
        helmet_alerts = []
        for step in range(6):
            helmet_alerts.extend(helmet_engine.evaluate_scene([pose], FRAME_SIZE, now=step * 0.5, objects=objects))
        self.assertTrue(any(a.rule_id == "missing_safety_helmet" for a in helmet_alerts))

    def test_p0_hands_left_work_zone_triggers_without_station_leave_or_single_hand(self):
        # 人在绿框内（cx=410），双手抽到绿框外（x=120, x=680）
        pose = make_pose(
            cx=410.0,
            left_wrist=(120.0, 520.0, 0.9),
            right_wrist=(680.0, 520.0, 0.9),
        )
        alerts = []
        for step in range(6):
            alerts.extend(self.engine.evaluate_scene([pose], FRAME_SIZE, now=step * 0.5))
        rule_ids = {a.rule_id for a in alerts}
        self.assertIn("hands_left_work_zone", rule_ids)
        self.assertNotIn("person_left_station", rule_ids)
        self.assertNotIn("single_hand_off_station", rule_ids)
        self.assertNotIn("hands_stopped_moving", rule_ids)

    def test_p0_hands_stopped_triggers_after_3s_in_work_zone(self):
        # 人站直，双手停在两个黄框内不动 3 秒
        pose = make_pose(
            cx=410.0,
            left_wrist=(320.0, 540.0, 0.9),
            right_wrist=(500.0, 540.0, 0.9),
        )
        alerts = []
        for step in range(9):
            alerts.extend(self.engine.evaluate_scene([pose], FRAME_SIZE, now=step * 0.5))
        rule_ids = {a.rule_id for a in alerts}
        self.assertIn("hands_stopped_moving", rule_ids)
        self.assertNotIn("single_hand_off_station", rule_ids)
        self.assertNotIn("hands_left_work_zone", rule_ids)

    def test_p0_single_hand_off_station_triggers_when_one_hand_removed(self):
        # 先双手在黄框内 -> 不报警
        both_in = make_pose(
            left_wrist=(320.0, 540.0, 0.9),
            right_wrist=(500.0, 540.0, 0.9),
        )
        for step in range(4):
            # 稍微移动避免 hands_stopped
            dx = (step % 2) * 25.0
            p = make_pose(left_wrist=(310.0 + dx, 540.0, 0.9), right_wrist=(490.0 + dx, 540.0, 0.9))
            self.assertEqual(self.engine.evaluate_scene([p], FRAME_SIZE, now=step * 0.5), [])

        # 抽走右手，只剩左手在左黄框内，持续 1.5 秒
        alerts = []
        for step in range(4, 9):
            dx = (step % 2) * 25.0
            one_out = make_pose(left_wrist=(310.0 + dx, 540.0, 0.9), right_wrist=(660.0, 540.0, 0.9))
            alerts.extend(self.engine.evaluate_scene([one_out], FRAME_SIZE, now=step * 0.5))
        rule_ids = {a.rule_id for a in alerts}
        self.assertIn("single_hand_off_station", rule_ids)
        self.assertNotIn("hands_left_work_zone", rule_ids)

    def test_p0_person_left_station_walk_out_and_disappear_do_not_double_fire_hands_off(self):
        # 1. 先在工位出现
        in_pose = make_pose(cx=410.0)
        self.engine.evaluate_scene([in_pose], FRAME_SIZE, now=0.0)

        # 2. 整个人走出绿框（cx=100）持续 2.0 秒 -> 只报人员离开工位，不报双手离开作业区
        out_pose = make_pose(
            cx=100.0,
            left_wrist=(60.0, 540.0, 0.9),
            right_wrist=(140.0, 540.0, 0.9),
        )
        alerts = []
        for step in range(1, 6):
            alerts.extend(self.engine.evaluate_scene([out_pose], FRAME_SIZE, now=step * 0.5))
        rule_ids = {a.rule_id for a in alerts}
        self.assertIn("person_left_station", rule_ids)
        self.assertNotIn("hands_left_work_zone", rule_ids)

        # 3. 彻底走出画面（poses=[]）也能触发
        engine2 = self._rule_engine_only("person_left_station")
        engine2.evaluate_scene([in_pose], FRAME_SIZE, now=0.0)
        disappear_alerts = []
        for step in range(1, 6):
            disappear_alerts.extend(engine2.evaluate_scene([], FRAME_SIZE, now=step * 0.5))
        self.assertTrue(any(a.rule_id == "person_left_station" for a in disappear_alerts))

    def test_p0_hand_near_head_triggers_without_head_drop(self):
        # 右手贴近右耳（距离 << 0.38 * shoulder_width），头抬正不低头
        pose = make_pose(
            cx=410.0,
            right_ear=(438.0, 205.0, 0.9),
            right_wrist=(450.0, 215.0, 0.9),
            left_wrist=(320.0, 360.0, 0.9),
        )
        alerts = []
        for step in range(5):
            alerts.extend(self.engine.evaluate_scene([pose], FRAME_SIZE, now=step * 0.5))
        rule_ids = {a.rule_id for a in alerts}
        self.assertIn("hand_near_head", rule_ids)
        self.assertNotIn("possible_drowsiness", rule_ids)

    def test_p1_optional_rules_head_turn_hand_above_shoulder_single_foot_lift(self):
        # 扭头张望
        head_engine = self._rule_engine_only("head_turned_away", force_enable=True)
        turned = make_pose(cx=410.0, nose=(465.0, 205.0, 0.9))
        alerts = []
        for step in range(6):
            alerts.extend(head_engine.evaluate_scene([turned], FRAME_SIZE, now=step * 0.5))
        self.assertTrue(any(a.rule_id == "head_turned_away" for a in alerts))

        # 举手过肩
        raise_engine = self._rule_engine_only("hand_above_shoulder", force_enable=True)
        raised = make_pose(cx=410.0, shoulder_y=320.0, right_wrist=(500.0, 220.0, 0.9))
        alerts = []
        for step in range(5):
            alerts.extend(raise_engine.evaluate_scene([raised], FRAME_SIZE, now=step * 0.5))
        self.assertTrue(any(a.rule_id == "hand_above_shoulder" for a in alerts))

        # 单脚离地
        foot_engine = self._rule_engine_only("single_foot_off_ground", force_enable=True)
        lifted = make_pose(cx=410.0, left_ankle=(370.0, 880.0, 0.9), right_ankle=(450.0, 790.0, 0.9))
        alerts = []
        for step in range(5):
            alerts.extend(foot_engine.evaluate_scene([lifted], FRAME_SIZE, now=step * 0.5))
        self.assertTrue(any(a.rule_id == "single_foot_off_ground" for a in alerts))


class SafetyBlueprintBossUiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cfg = load_config(ROOT / "config" / "safety" / "default.json")
        cfg["alerts"]["database"] = os.path.join(self._tmp.name, "events.db")
        cfg["alerts"]["snapshot_directory"] = os.path.join(self._tmp.name, "snapshots")
        app = Flask(
            __name__,
            template_folder=str(ROOT / "templates"),
            static_folder=str(ROOT / "static"),
        )
        register_safety(app, cfg)
        self.client = app.test_client()

    def tearDown(self):
        self._tmp.cleanup()

    def test_monitor_and_home_pages_hide_algorithm_jargon_and_expose_zones(self):
        forbidden = ["YOLO", "ByteTrack", "duration_seconds", "cooldown_seconds", "抓偷懒", "hardhat_detection"]
        for path in ("/safety/", "/safety/monitor", "/safety/events"):
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, f"{path} failed")
            html = resp.data.decode("utf-8")
            for term in forbidden:
                self.assertNotIn(term, html, f"{path} should not expose {term}")

        monitor_html = self.client.get("/safety/monitor").data.decode("utf-8")
        self.assertIn("1号工位", monitor_html)
        self.assertIn("绿框：作业区", monitor_html)
        self.assertIn("黄框：双手操作位", monitor_html)
        self.assertIn("红框：危险区", monitor_html)
        self.assertIn("zoneOverlayCanvas", monitor_html)

    def test_api_config_returns_normalized_zones(self):
        resp = self.client.get("/safety/api/config")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        roles = [z["role"] for z in data.get("zones", [])]
        self.assertIn("work", roles)
        self.assertIn("danger", roles)
        self.assertEqual(roles.count("hands"), 2)


if __name__ == "__main__":
    unittest.main()
