"""流水线高危作业的规则引擎。

每条规则都是一个 ``SafetyRule`` 子类：先判断「条件是否成立」，再由
``RuleEngine`` 统一处理持续时间、冷却和互斥，最后生成可审计的 ``Alert``。

新增场景不需要新模型，只需要 JSON 加一条 + 这里加一个类并注册进
``RULE_TYPES``。
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, Iterable, List, Optional, Set, Tuple

from .geometry import (
    angle_from_vertical,
    bbox_center,
    boxes_intersect,
    distance_to_polygon,
    midpoint,
    normalized_polygon,
    point_distance,
    point_in_bbox,
    point_in_polygon,
)
from .types import Alert, ObjectDetection, PersonPose
from .zones import ZoneRegistry


@dataclass
class Condition:
    active: bool
    details: Dict[str, object]


@dataclass
class TemporalState:
    active_since: Optional[float] = None
    last_seen: Optional[float] = None
    last_alert: Optional[float] = None


class SafetyRule:
    """规则基类。

    子类实现 ``condition``，返回条件是否成立和可审计的依据。
    可选能力：

    - ``exclusive_group``：同组规则互斥，条件成立时组内按顺序只保留第一条，
      避免「手离开作业区」和「单手脱离操作位」同时喊。
    - ``suppresses``：本规则条件成立时压制其它规则（按 rule type）。
    - ``message_for``：按判定依据动态生成播报话术。
    """

    exclusive_group: str = ""

    def __init__(
        self,
        spec: Dict[str, Any],
        keypoint_confidence: float,
        default_cooldown: float,
        zones: Optional[ZoneRegistry] = None,
    ):
        self.spec = spec
        self.id = str(spec["id"])
        self.type = str(spec["type"])
        self.name = str(spec.get("name", self.id))
        self.severity = str(spec.get("severity", "medium"))
        self.message = str(spec["message"])
        self.enabled = bool(spec.get("enabled", True))
        self.duration = float(spec.get("duration_seconds", 0.0))
        self.cooldown = float(spec.get("cooldown_seconds", default_cooldown))
        self.keypoint_confidence = keypoint_confidence
        self.zones = zones if zones is not None else ZoneRegistry()
        self.exclusive_group = str(spec.get("exclusive_group", "")) or type(self).exclusive_group
        self.suppresses = [str(value) for value in spec.get("suppresses", [])]

    # ───────────── 子类需要实现的部分 ─────────────

    def condition(
        self,
        pose: PersonPose,
        frame_size: Tuple[int, int],
        objects: Optional[List[ObjectDetection]] = None,
        now: Optional[float] = None,
    ) -> Condition:
        raise NotImplementedError

    def expire_tracks(self, active_track_ids: Set[int], now: Optional[float] = None) -> None:
        return None

    # ───────────── 可选能力 ─────────────

    def message_for(self, details: Dict[str, object]) -> str:
        return self.message

    def suppressed_types(self, details: Dict[str, object]) -> List[str]:
        return list(self.suppresses)

    # ───────────── 常用取点工具 ─────────────

    def _keypoint(self, pose: PersonPose, name: str) -> Optional[Tuple[float, float]]:
        point = pose.keypoints.get(name)
        if point is None or point.confidence < self.keypoint_confidence:
            return None
        return (point.x, point.y)

    def _shoulder_width(self, pose: PersonPose) -> Optional[float]:
        left = self._keypoint(pose, "left_shoulder")
        right = self._keypoint(pose, "right_shoulder")
        if left is None or right is None:
            return None
        return point_distance(left, right)

    def _torso_axis(self, pose: PersonPose) -> Optional[Tuple[Tuple[float, float], Tuple[float, float], float]]:
        left_shoulder = self._keypoint(pose, "left_shoulder")
        right_shoulder = self._keypoint(pose, "right_shoulder")
        left_hip = self._keypoint(pose, "left_hip")
        right_hip = self._keypoint(pose, "right_hip")
        if None in (left_shoulder, right_shoulder, left_hip, right_hip):
            return None
        shoulder = midpoint(pose.keypoints["left_shoulder"], pose.keypoints["right_shoulder"], self.keypoint_confidence)
        hip = midpoint(pose.keypoints["left_hip"], pose.keypoints["right_hip"], self.keypoint_confidence)
        if shoulder is None or hip is None:
            return None
        return shoulder, hip, angle_from_vertical(shoulder, hip)

    def _body_height(self, pose: PersonPose) -> float:
        return max(1.0, pose.bbox[3] - pose.bbox[1])

    def _presence_anchor(
        self,
        pose: PersonPose,
        frame_size: Tuple[int, int],
    ) -> Optional[Tuple[float, float]]:
        """取人员在工位中的代表位置：优先使用画面内的髋部中点，半身入镜时自动回退到肩部中点或鼻部。"""
        width, height = frame_size
        left_hip = self._keypoint(pose, "left_hip")
        right_hip = self._keypoint(pose, "right_hip")
        if left_hip is not None and right_hip is not None:
            hip_mid = ((left_hip[0] + right_hip[0]) / 2.0, (left_hip[1] + right_hip[1]) / 2.0)
            # 髋部如果贴在画面最底边（半身坐姿常见伪点），改用肩部中点避免误判离岗。
            if 0.0 <= hip_mid[0] <= width and 0.0 <= hip_mid[1] <= height * 0.96:
                return hip_mid
        left_sh = self._keypoint(pose, "left_shoulder")
        right_sh = self._keypoint(pose, "right_shoulder")
        if left_sh is not None and right_sh is not None:
            return ((left_sh[0] + right_sh[0]) / 2.0, (left_sh[1] + right_sh[1]) / 2.0)
        nose = self._keypoint(pose, "nose")
        if nose is not None:
            return nose
        return bbox_center(pose.bbox)

    def _person_at_station(self, pose: PersonPose, frame_size: Tuple[int, int]) -> Tuple[bool, float]:
        """人还在不在工位上。

        优先看画面内髋部中点，半身入镜时回退到肩部中点；落在绿色作业区里、
        或离作业区边界不到 ``presence_margin`` 都算还在。人已经走出工位时，
        手部的几条规则就不该再喊——那是「人员离开工位」该说的话。
        """
        work = self.zones.work
        if work is None:
            return True, 0.0
        width, height = frame_size
        polygon = work.scaled(width, height)
        anchor = self._presence_anchor(pose, frame_size)
        if anchor is None:
            return True, 0.0
        inside, distance = distance_to_polygon(anchor, polygon)
        margin = float(self.spec.get("presence_margin", 0.06)) * width
        return (inside or distance <= margin), distance


class BendRule(SafetyRule):
    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        points = pose.keypoints
        required = ("left_shoulder", "right_shoulder", "left_hip", "right_hip")
        if any(name not in points for name in required):
            return Condition(False, {"reason": "关键点缺失"})
        shoulder = midpoint(points["left_shoulder"], points["right_shoulder"], self.keypoint_confidence)
        hip = midpoint(points["left_hip"], points["right_hip"], self.keypoint_confidence)
        if shoulder is None or hip is None:
            return Condition(False, {"reason": "关键点置信度不足"})
        angle = angle_from_vertical(shoulder, hip)
        threshold = float(self.spec.get("threshold_degrees", 42.0))
        return Condition(angle >= threshold, {"torso_angle": round(angle, 1), "threshold": threshold})


class FallRule(SafetyRule):
    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        x1, y1, x2, y2 = pose.bbox
        width = max(1.0, x2 - x1)
        height = max(1.0, y2 - y1)
        aspect_ratio = width / height
        required = ("left_shoulder", "right_shoulder", "left_hip", "right_hip")
        points = pose.keypoints
        if any(name not in points for name in required):
            return Condition(False, {"reason": "关键点缺失"})
        shoulder = midpoint(points["left_shoulder"], points["right_shoulder"], self.keypoint_confidence)
        hip = midpoint(points["left_hip"], points["right_hip"], self.keypoint_confidence)
        if shoulder is None or hip is None:
            return Condition(False, {"reason": "关键点置信度不足"})
        angle = angle_from_vertical(shoulder, hip)
        angle_threshold = float(self.spec.get("torso_threshold_degrees", 62.0))
        ratio_threshold = float(self.spec.get("bbox_aspect_ratio", 1.15))
        active = angle >= angle_threshold and aspect_ratio >= ratio_threshold
        return Condition(
            active,
            {
                "torso_angle": round(angle, 1),
                "bbox_aspect_ratio": round(aspect_ratio, 2),
                "angle_threshold": angle_threshold,
                "ratio_threshold": ratio_threshold,
            },
        )


class DangerZoneRule(SafetyRule):
    """手或脚伸进危险区域。手和脚分开说话，避免评委只听到「危险区域」。"""

    HAND_KEYPOINTS = ("left_wrist", "right_wrist")
    FOOT_KEYPOINTS = ("left_ankle", "right_ankle")

    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        width, height = frame_size
        polygon = normalized_polygon(self.spec["polygon"], width, height)
        watched = self.spec.get("keypoints", ["left_wrist", "right_wrist"])
        entered: List[str] = []
        for name in watched:
            point = pose.keypoints.get(str(name))
            if point and point.confidence >= self.keypoint_confidence and point_in_polygon((point.x, point.y), polygon):
                entered.append(str(name))
        hand = [name for name in entered if name in self.HAND_KEYPOINTS]
        foot = [name for name in entered if name in self.FOOT_KEYPOINTS]
        part = "手" if hand and not foot else ("脚" if foot and not hand else "手脚")
        return Condition(
            bool(entered),
            {"entered_keypoints": entered, "part": part},
        )

    def message_for(self, details: Dict[str, object]) -> str:
        part = str(details.get("part", "手"))
        if part == "手脚":
            return "请注意，手脚已进入危险区域，请立即停止并撤离"
        if part == "脚":
            return "请注意，脚已进入危险区域，请立即停止并撤离"
        return "请注意，手已进入危险区域，请立即停止并撤离"

    def suppressed_types(self, details: Dict[str, object]) -> List[str]:
        """只有手伸进危险区时，才压制手部相关的其它规则。"""
        types = list(self.suppresses)
        if details.get("part") in ("手", "手脚"):
            types.extend(
                [
                    "hands_off_zone",
                    "hands_static",
                    "single_hand_off",
                    "hand_near_head",
                    "hand_raised",
                ]
            )
        return types


class NoHelmetRule(SafetyRule):
    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        if objects is None:
            return Condition(False, {"reason": "PPE 检测器未启用"})

        helmet_labels = {_label(value) for value in self.spec.get("helmet_classes", ["hardhat", "helmet"])}
        head_labels = {_label(value) for value in self.spec.get("head_classes", ["head"])}
        missing_labels = {
            _label(value) for value in self.spec.get("no_helmet_classes", ["no_helmet", "nohardhat"])
        }
        x1, y1, x2, y2 = pose.bbox
        upper_body = (x1, y1, x2, y1 + (y2 - y1) * 0.55)

        explicit_missing = [
            item
            for item in objects
            if item.label in missing_labels and point_in_bbox(bbox_center(item.bbox), upper_body)
        ]
        if explicit_missing:
            return Condition(
                True,
                {"method": "explicit_no_helmet", "confidence": round(max(i.confidence for i in explicit_missing), 3)},
            )

        heads = [
            item for item in objects if item.label in head_labels and point_in_bbox(bbox_center(item.bbox), upper_body)
        ]
        if not heads:
            return Condition(False, {"reason": "未可靠检测到头部"})

        reference = pose.keypoints.get("nose")
        target = (reference.x, reference.y) if reference and reference.confidence >= self.keypoint_confidence else (
            (x1 + x2) / 2.0,
            y1 + (y2 - y1) * 0.15,
        )
        head = min(heads, key=lambda item: math.hypot(bbox_center(item.bbox)[0] - target[0], bbox_center(item.bbox)[1] - target[1]))
        hx1, hy1, hx2, hy2 = head.bbox
        margin_x = (hx2 - hx1) * 0.35
        margin_y = (hy2 - hy1) * 0.35
        expanded_head = (hx1 - margin_x, hy1 - margin_y, hx2 + margin_x, hy2 + margin_y)
        helmets = [
            item for item in objects if item.label in helmet_labels and boxes_intersect(item.bbox, expanded_head)
        ]
        if helmets:
            return Condition(False, {"helmet_confidence": round(max(i.confidence for i in helmets), 3)})
        return Condition(True, {"method": "head_without_helmet", "head_confidence": round(head.confidence, 3)})


class _MotionRule(SafetyRule):
    def __init__(self, spec, keypoint_confidence, default_cooldown, zones=None):
        super().__init__(spec, keypoint_confidence, default_cooldown, zones)
        self._anchors: Dict[int, Tuple[float, float]] = {}

    def motion_ratio(self, pose: PersonPose, anchor: Tuple[float, float]) -> Optional[float]:
        previous = self._anchors.get(pose.track_id)
        self._anchors[pose.track_id] = anchor
        if previous is None:
            return None
        height = max(1.0, pose.bbox[3] - pose.bbox[1])
        return math.hypot(anchor[0] - previous[0], anchor[1] - previous[1]) / height

    def expire_tracks(self, active_track_ids: Set[int], now: Optional[float] = None) -> None:
        for track_id in list(self._anchors):
            if track_id not in active_track_ids:
                del self._anchors[track_id]


class DrowsyRule(_MotionRule):
    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        points = pose.keypoints
        required = ("nose", "left_shoulder", "right_shoulder", "left_hip", "right_hip")
        if any(name not in points for name in required):
            return Condition(False, {"reason": "关键点缺失"})
        nose = points["nose"]
        shoulder = midpoint(points["left_shoulder"], points["right_shoulder"], self.keypoint_confidence)
        hip = midpoint(points["left_hip"], points["right_hip"], self.keypoint_confidence)
        if nose.confidence < self.keypoint_confidence or shoulder is None or hip is None:
            return Condition(False, {"reason": "头部或躯干关键点置信度不足"})
        torso_length = max(1.0, math.hypot(shoulder[0] - hip[0], shoulder[1] - hip[1]))
        head_drop_ratio = (nose.y - shoulder[1]) / torso_length
        anchor = ((shoulder[0] + hip[0]) / 2.0, (shoulder[1] + hip[1]) / 2.0)
        motion = self.motion_ratio(pose, anchor)
        drop_threshold = float(self.spec.get("head_drop_ratio", -0.08))
        motion_threshold = float(self.spec.get("motion_threshold_ratio", 0.012))
        active = motion is not None and head_drop_ratio >= drop_threshold and motion <= motion_threshold
        return Condition(
            active,
            {
                "head_drop_ratio": round(head_drop_ratio, 3),
                "motion_ratio": None if motion is None else round(motion, 4),
                "drop_threshold": drop_threshold,
                "motion_threshold": motion_threshold,
            },
        )


class UnconsciousRule(_MotionRule):
    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        points = pose.keypoints
        required = ("left_shoulder", "right_shoulder", "left_hip", "right_hip")
        if any(name not in points for name in required):
            return Condition(False, {"reason": "关键点缺失"})
        shoulder = midpoint(points["left_shoulder"], points["right_shoulder"], self.keypoint_confidence)
        hip = midpoint(points["left_hip"], points["right_hip"], self.keypoint_confidence)
        if shoulder is None or hip is None:
            return Condition(False, {"reason": "关键点置信度不足"})
        torso_angle = angle_from_vertical(shoulder, hip)
        x1, y1, x2, y2 = pose.bbox
        aspect_ratio = max(1.0, x2 - x1) / max(1.0, y2 - y1)
        anchor = ((shoulder[0] + hip[0]) / 2.0, (shoulder[1] + hip[1]) / 2.0)
        motion = self.motion_ratio(pose, anchor)
        angle_threshold = float(self.spec.get("torso_threshold_degrees", 62.0))
        ratio_threshold = float(self.spec.get("bbox_aspect_ratio", 1.05))
        motion_threshold = float(self.spec.get("motion_threshold_ratio", 0.015))
        lying = torso_angle >= angle_threshold and aspect_ratio >= ratio_threshold
        active = motion is not None and lying and motion <= motion_threshold
        return Condition(
            active,
            {
                "torso_angle": round(torso_angle, 1),
                "bbox_aspect_ratio": round(aspect_ratio, 2),
                "motion_ratio": None if motion is None else round(motion, 4),
            },
        )


class HandsOffZoneRule(SafetyRule):
    """双手离开作业区。

    一只手算「还在工位」的条件是：落在绿色作业区里，或者没有超出自己肩宽的
    范围。后者很关键——作业区是按机位标定的固定框，工人站在框里偏左还是偏右
    都不该误报，只有手真的抽到身侧或背后才算离开。

    人已经走出工位时不算这条，交给「人员离开工位」去说。
    """

    exclusive_group = "hands"

    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        width, height = frame_size
        margin_px = float(self.spec.get("margin_ratio", 0.03)) * width
        presence_px = float(self.spec.get("presence_margin", 0.05)) * width

        wrists: Dict[str, Tuple[float, float]] = {}
        for name in ("left_wrist", "right_wrist"):
            point = self._keypoint(pose, name)
            if point is None:
                return Condition(False, {"reason": "腕部关键点置信度不足"})
            wrists[name] = point

        hip = self._keypoint(pose, "left_hip")
        other_hip = self._keypoint(pose, "right_hip")
        if hip is None or other_hip is None:
            return Condition(False, {"reason": "髋部关键点置信度不足"})
        hip_mid = ((hip[0] + other_hip[0]) / 2.0, (hip[1] + other_hip[1]) / 2.0)

        work = self.zones.work
        work_polygon = work.scaled(width, height) if work else None
        if work_polygon is not None:
            hip_inside, hip_distance = distance_to_polygon(hip_mid, work_polygon)
            presence_px = float(self.spec.get("presence_margin", 0.05)) * width
            if not hip_inside and hip_distance > presence_px:
                return Condition(
                    False,
                    {"reason": "人员已离开工位", "hip_distance": round(hip_distance, 1)},
                )
        else:
            hip_inside, hip_distance = True, 0.0

        shoulder_width = self._shoulder_width(pose)
        span: Optional[Tuple[float, float]] = None
        if shoulder_width and shoulder_width > 1.0:
            left_shoulder = self._keypoint(pose, "left_shoulder")
            right_shoulder = self._keypoint(pose, "right_shoulder")
            if left_shoulder and right_shoulder:
                pad = float(self.spec.get("span_ratio", 0.15)) * shoulder_width
                span = (min(left_shoulder[0], right_shoulder[0]) - pad, max(left_shoulder[0], right_shoulder[0]) + pad)

        at_station: List[str] = []
        away: Dict[str, Dict[str, object]] = {}
        for name, point in wrists.items():
            in_zone = False
            zone_distance = 0.0
            if work_polygon is not None:
                inside, zone_distance = distance_to_polygon(point, work_polygon)
                in_zone = inside or zone_distance <= margin_px
            in_span = span is not None and span[0] <= point[0] <= span[1]
            if in_zone or in_span:
                at_station.append(name)
            else:
                away[name] = {
                    "x": round(point[0], 1),
                    "zone_distance_px": round(zone_distance, 1),
                }

        active = len(at_station) == 0
        return Condition(
            active,
            {
                "hands_at_station": sorted(at_station),
                "hands_away": away,
                "margin_px": round(margin_px, 1),
                "shoulder_span": None if span is None else [round(span[0], 1), round(span[1], 1)],
                "person_in_station": bool(hip_inside or hip_distance <= presence_px),
            },
        )


class HandsStaticRule(SafetyRule):
    """双手停止动作。

    只看两只手腕在一段时间窗口内的位移；躯干要直立、头不能低，
    避免和弯腰、跌倒、疑似睡着叠在一起报警。
    """

    exclusive_group = "hands"

    def __init__(self, spec, keypoint_confidence, default_cooldown, zones=None):
        super().__init__(spec, keypoint_confidence, default_cooldown, zones)
        self._history: Dict[int, Deque[Tuple[float, Optional[Tuple[float, float]], Optional[Tuple[float, float]], float]]] = {}

    def expire_tracks(self, active_track_ids: Set[int], now: Optional[float] = None) -> None:
        for track_id in list(self._history):
            if track_id not in active_track_ids:
                del self._history[track_id]

    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        moment = now if now is not None else time.monotonic()
        at_station, _ = self._person_at_station(pose, frame_size)
        if not at_station:
            return Condition(False, {"reason": "人员已离开工位"})
        axis = self._torso_axis(pose)
        if axis is None:
            return Condition(False, {"reason": "躯干关键点置信度不足"})
        shoulder, hip, torso_angle = axis
        torso_max = float(self.spec.get("torso_angle_max_degrees", 30.0))
        if torso_angle >= torso_max:
            return Condition(False, {"reason": "躯干未直立", "torso_angle": round(torso_angle, 1)})

        nose = pose.keypoints.get("nose")
        if nose is None or nose.confidence < self.keypoint_confidence:
            return Condition(False, {"reason": "鼻部关键点置信度不足"})
        torso_length = max(1.0, math.hypot(shoulder[0] - hip[0], shoulder[1] - hip[1]))
        head_drop_ratio = (nose.y - shoulder[1]) / torso_length
        head_drop_max = float(self.spec.get("head_drop_max_ratio", -0.12))
        if head_drop_ratio >= head_drop_max:
            return Condition(False, {"reason": "头部已低下", "head_drop_ratio": round(head_drop_ratio, 3)})

        left = self._keypoint(pose, "left_wrist")
        right = self._keypoint(pose, "right_wrist")
        if left is None or right is None:
            return Condition(False, {"reason": "腕部关键点置信度不足"})

        height = self._body_height(pose)
        samples = self._history.setdefault(pose.track_id, deque(maxlen=90))
        samples.append((moment, left, right, height))

        window = float(self.spec.get("window_seconds", 0.6))
        threshold = float(self.spec.get("wrist_motion_threshold_ratio", 0.09))
        recent = [sample for sample in samples if sample[0] >= moment - window]
        if len(recent) < 2 or (moment - recent[0][0]) < window * 0.6:
            return Condition(False, {"reason": "采样窗口不足", "samples": len(recent)})

        left_travel = max(point_distance(a[1], b[1]) for a in recent for b in recent if a[1] and b[1])
        right_travel = max(point_distance(a[2], b[2]) for a in recent for b in recent if a[2] and b[2])
        left_ratio = left_travel / height
        right_ratio = right_travel / height
        active = left_ratio <= threshold and right_ratio <= threshold
        return Condition(
            active,
            {
                "left_wrist_travel_ratio": round(left_ratio, 4),
                "right_wrist_travel_ratio": round(right_ratio, 4),
                "threshold": threshold,
                "window_seconds": window,
                "torso_angle": round(torso_angle, 1),
                "head_drop_ratio": round(head_drop_ratio, 3),
            },
        )


class SingleHandOffRule(SafetyRule):
    """单手脱离操作位：身前两个黄框里凑不齐两只手。"""

    exclusive_group = "hands"

    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        zones = self.zones.two_hand
        if not zones:
            return Condition(False, {"reason": "未配置双手操作位"})
        width, height = frame_size
        polygons = [zone.scaled(width, height) for zone in zones]

        # 弯腰搬料时手本来就会离开操作位，那不是偷懒，是正常作业。
        axis = self._torso_axis(pose)
        if axis is not None:
            _, _, torso_angle = axis
            torso_max = float(self.spec.get("torso_angle_max_degrees", 35.0))
            if torso_angle >= torso_max:
                return Condition(False, {"reason": "躯干未直立", "torso_angle": round(torso_angle, 1)})

        wrists: Dict[str, Tuple[float, float]] = {}
        for name in ("left_wrist", "right_wrist"):
            point = self._keypoint(pose, name)
            if point is None:
                return Condition(False, {"reason": "腕部关键点置信度不足"})
            wrists[name] = point

        at_station, hip_distance = self._person_at_station(pose, frame_size)
        if not at_station:
            return Condition(False, {"reason": "人员已离开工位", "hip_distance": round(hip_distance, 1)})

        inside_names: List[str] = []
        margin_px = float(self.spec.get("zone_margin_ratio", 0.04)) * width
        for name, point in wrists.items():
            for polygon in polygons:
                inside, distance = distance_to_polygon(point, polygon)
                # 允许在操作位附近轻微活动，只有明显离开才算脱位。
                if inside or distance <= margin_px:
                    inside_names.append(name)
                    break

        active = len(inside_names) < len(wrists)
        return Condition(
            active,
            {
                "hands_in_zone": sorted(inside_names),
                "hands_total": len(wrists),
                "zone_count": len(polygons),
            },
        )


class HandNearHeadRule(SafetyRule):
    """手贴近头部：一只手贴到耳朵或脸侧。"""

    exclusive_group = "hands"

    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        width = self._shoulder_width(pose)
        if width is None or width < 1.0:
            return Condition(False, {"reason": "肩部关键点置信度不足"})
        threshold = float(self.spec.get("distance_ratio", 0.35)) * width

        pairs = (("left_wrist", ("left_ear",)), ("right_wrist", ("right_ear",)))
        hits: List[Dict[str, object]] = []
        for hand, ear_names in pairs:
            wrist = self._keypoint(pose, hand)
            if wrist is None:
                continue
            targets = [self._keypoint(pose, name) for name in ear_names]
            nose = self._keypoint(pose, "nose")
            if nose is not None:
                targets.append(nose)
            distances = [point_distance(wrist, target) for target in targets if target is not None]
            if not distances:
                continue
            best = min(distances)
            if best <= threshold:
                hits.append({"hand": hand, "distance_px": round(best, 1)})

        return Condition(
            bool(hits),
            {"hits": hits, "threshold_px": round(threshold, 1), "shoulder_width_px": round(width, 1)},
        )


class HandRaisedRule(SafetyRule):
    """举手伸入上方区域。"""

    exclusive_group = "hands"

    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        axis = self._torso_axis(pose)
        if axis is None:
            return Condition(False, {"reason": "躯干关键点置信度不足"})
        shoulder, hip, _ = axis
        torso_length = max(1.0, math.hypot(shoulder[0] - hip[0], shoulder[1] - hip[1]))
        margin = float(self.spec.get("raise_ratio", 0.02)) * torso_length
        raised: List[str] = []
        for name in ("left_wrist", "right_wrist"):
            point = self._keypoint(pose, name)
            if point is None:
                continue
            if point[1] < shoulder[1] - margin:
                raised.append(name)
        return Condition(
            bool(raised),
            {"raised_hands": raised, "shoulder_y": round(shoulder[1], 1)},
        )


class HeadTurnedRule(SafetyRule):
    """扭头张望：躯干没动，头转到一侧。"""

    exclusive_group = "head"

    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        at_station, _ = self._person_at_station(pose, frame_size)
        if not at_station:
            return Condition(False, {"reason": "人员已离开工位"})
        width = self._shoulder_width(pose)
        if width is None or width < 1.0:
            return Condition(False, {"reason": "肩部关键点置信度不足"})
        axis = self._torso_axis(pose)
        if axis is None:
            return Condition(False, {"reason": "躯干关键点置信度不足"})
        shoulder, _, torso_angle = axis
        torso_max = float(self.spec.get("torso_angle_max_degrees", 30.0))
        if torso_angle >= torso_max:
            return Condition(False, {"reason": "躯干未直立", "torso_angle": round(torso_angle, 1)})
        nose = self._keypoint(pose, "nose")
        if nose is None:
            return Condition(False, {"reason": "鼻部关键点置信度不足"})
        offset = abs(nose[0] - shoulder[0]) / width
        threshold = float(self.spec.get("offset_ratio", 0.45))
        direction = "左" if nose[0] < shoulder[0] else "右"
        return Condition(
            offset >= threshold,
            {"offset_ratio": round(offset, 3), "threshold": threshold, "direction": direction},
        )


class SingleFootRaisedRule(SafetyRule):
    """单脚离地。"""

    exclusive_group = "foot"

    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        left = self._keypoint(pose, "left_ankle")
        right = self._keypoint(pose, "right_ankle")
        if left is None or right is None:
            return Condition(False, {"reason": "踝部关键点置信度不足"})
        height = self._body_height(pose)
        difference = abs(left[1] - right[1])
        threshold = float(self.spec.get("height_ratio", 0.05)) * height
        raised = "左脚" if left[1] < right[1] else "右脚"
        return Condition(
            difference >= threshold,
            {"difference_px": round(difference, 1), "threshold_px": round(threshold, 1), "raised": raised},
        )


class PersonAbsenceRule(SafetyRule):
    """人员离开工位（工位级判定）。

    两种情况都算：工位上无人落在绿色作业区（人走出绿框，或整个人离开画面）。
    按工位整体判定而非按历史 track_id 各自计时，避免 ByteTrack 换 ID 时
    旧跟踪号在后台反复误报「人员已离开工位」；半身坐姿时自动回退到肩部中点。
    """

    exclusive_group = "presence"

    def __init__(self, spec, keypoint_confidence, default_cooldown, zones=None):
        super().__init__(spec, keypoint_confidence, default_cooldown, zones)
        self._ever_seen: bool = False
        self._absent_since: Optional[float] = None
        self._last_alert_at: Optional[float] = None
        self._last_track_id: int = 0

    def reset_state(self) -> None:
        self._ever_seen = False
        self._absent_since = None
        self._last_alert_at = None
        self._last_track_id = 0

    def condition(self, pose, frame_size, objects=None, now=None) -> Condition:
        return Condition(False, {"reason": "由人员缺席判定统一处理"})

    def expire_tracks(self, active_track_ids: Set[int], now: Optional[float] = None) -> None:
        return None

    def check_absence(
        self,
        poses: Iterable[PersonPose],
        active_ids: Set[int],
        now: float,
        frame_size: Tuple[int, int],
    ) -> List[Alert]:
        work = self.zones.work
        if work is None:
            return []
        width, height = frame_size
        polygon = work.scaled(width, height)
        margin_px = float(self.spec.get("presence_margin", 0.08)) * width
        pose_list = list(poses)

        # 只要当前画面里有任何人的锚点（髋部中点 / 半身时肩部中点）在绿框或容差内，工位就是有人在岗。
        for pose in pose_list:
            self._ever_seen = True
            self._last_track_id = pose.track_id
            anchors: List[Tuple[float, float]] = []
            primary = self._presence_anchor(pose, frame_size)
            if primary is not None:
                anchors.append(primary)
            left_sh = self._keypoint(pose, "left_shoulder")
            right_sh = self._keypoint(pose, "right_shoulder")
            if left_sh is not None and right_sh is not None:
                anchors.append(((left_sh[0] + right_sh[0]) / 2.0, (left_sh[1] + right_sh[1]) / 2.0))
            for pt in anchors:
                inside, distance = distance_to_polygon(pt, polygon)
                if inside or distance <= margin_px:
                    self._absent_since = None
                    return []

        # 画面里没人，且之前也从未检测到人：等待首次入岗，不空跑误报。
        if not pose_list and not self._ever_seen:
            return []

        if self._absent_since is None:
            self._absent_since = now
            return []

        duration = now - self._absent_since
        cooled = self._last_alert_at is None or (now - self._last_alert_at) >= self.cooldown
        if duration >= self.duration and cooled:
            self._last_alert_at = now
            self._absent_since = None
            details = {
                "absent_seconds": round(duration, 2),
                "presence_margin_px": round(margin_px, 1),
                "left_frame": len(pose_list) == 0,
            }
            return [
                Alert(
                    rule_id=self.id,
                    rule_type=self.type,
                    rule_name=self.name,
                    severity=self.severity,
                    track_id=self._last_track_id,
                    message=self.message_for(details),
                    details=details,
                )
            ]
        return []


def _label(value: object) -> str:
    return str(value).strip().lower().replace("-", "_").replace(" ", "_")


RULE_TYPES = {
    "bend": BendRule,
    "fall": FallRule,
    "danger_zone": DangerZoneRule,
    "no_helmet": NoHelmetRule,
    "drowsy": DrowsyRule,
    "unconscious": UnconsciousRule,
    "hands_off_zone": HandsOffZoneRule,
    "hands_static": HandsStaticRule,
    "single_hand_off": SingleHandOffRule,
    "hand_near_head": HandNearHeadRule,
    "hand_raised": HandRaisedRule,
    "head_turned": HeadTurnedRule,
    "single_foot_raised": SingleFootRaisedRule,
    "person_absence": PersonAbsenceRule,
}


class RuleEngine:
    def __init__(
        self,
        rules: Iterable[Dict[str, Any]],
        keypoint_confidence: float,
        default_cooldown: float,
        zones: Optional[ZoneRegistry] = None,
    ):
        self.zones = zones if zones is not None else ZoneRegistry()
        self.rules: List[SafetyRule] = [
            RULE_TYPES[str(spec["type"])](spec, keypoint_confidence, default_cooldown, self.zones)
            for spec in rules
            if str(spec.get("type", "")) in RULE_TYPES
        ]
        self._states: Dict[Tuple[int, str], TemporalState] = {}

    def set_rule_enabled(self, rule_id: str, enabled: bool) -> bool:
        """动态开启或关闭某条监测规则，同时重置该规则的计时状态避免残留误报。"""
        for rule in self.rules:
            if rule.id == rule_id:
                rule.enabled = bool(enabled)
                rule.spec["enabled"] = rule.enabled
                if not rule.enabled:
                    for key in [k for k in self._states if k[1] == rule_id]:
                        del self._states[key]
                    if isinstance(rule, PersonAbsenceRule):
                        rule.reset_state()
                return True
        return False

    def rules_state(self) -> List[Dict[str, Any]]:
        return [
            {
                "id": rule.id,
                "name": rule.name,
                "severity": rule.severity,
                "enabled": rule.enabled,
            }
            for rule in self.rules
        ]

    # ───────────── 判定 ─────────────

    def evaluate_frame(
        self,
        poses: Iterable[PersonPose],
        frame_size: Tuple[int, int],
        now: float,
        objects: Optional[List[ObjectDetection]] = None,
    ) -> List[Alert]:
        """一帧的整体判定：逐人规则 + 人员缺席规则。"""
        pose_list = list(poses)
        active_ids = {pose.track_id for pose in pose_list}
        alerts: List[Alert] = []
        for pose in pose_list:
            alerts.extend(self.evaluate(pose, frame_size, now, objects))
        for rule in self.rules:
            if not rule.enabled:
                continue
            if isinstance(rule, PersonAbsenceRule):
                alerts.extend(rule.check_absence(pose_list, active_ids, now, frame_size))
        return alerts

    def evaluate(
        self,
        pose: PersonPose,
        frame_size: Tuple[int, int],
        now: float,
        objects: Optional[List[ObjectDetection]] = None,
    ) -> List[Alert]:
        results: List[Tuple[SafetyRule, Condition]] = []
        for rule in self.rules:
            if not rule.enabled or isinstance(rule, PersonAbsenceRule):
                continue
            try:
                results.append((rule, rule.condition(pose, frame_size, objects, now)))
            except Exception as exc:  # noqa: BLE001 - 单条规则出错不能拖垮整帧
                results.append((rule, Condition(False, {"reason": f"规则计算异常：{exc!r}"})))

        # 互斥：同组内按顺序只保留第一个条件成立的规则。
        group_owner: Dict[str, SafetyRule] = {}
        for rule, result in results:
            group = rule.exclusive_group
            if not group or not result.active or group in group_owner:
                continue
            group_owner[group] = rule

        # 压制：某条规则条件成立时压制其它类型的规则。
        suppressed_types: Set[str] = set()
        for rule, result in results:
            if result.active:
                suppressed_types.update(rule.suppressed_types(result.details))

        alerts: List[Alert] = []
        for rule, result in results:
            key = (pose.track_id, rule.id)
            state = self._states.setdefault(key, TemporalState())

            group = rule.exclusive_group
            blocked = bool(group) and group in group_owner and group_owner[group] is not rule
            suppressed = rule.type in suppressed_types

            if not result.active or blocked or suppressed:
                state.active_since = None
                state.last_seen = now
                continue

            if state.active_since is None or (state.last_seen is not None and now - state.last_seen > 1.0):
                state.active_since = now
            state.last_seen = now
            active_duration = now - state.active_since
            cooled_down = state.last_alert is None or now - state.last_alert >= rule.cooldown
            if active_duration >= rule.duration and cooled_down:
                state.last_alert = now
                details = dict(result.details)
                details["active_duration"] = round(active_duration, 2)
                alerts.append(
                    Alert(
                        rule_id=rule.id,
                        rule_type=rule.type,
                        rule_name=rule.name,
                        severity=rule.severity,
                        track_id=pose.track_id,
                        message=rule.message_for(details),
                        details=details,
                    )
                )
        return alerts

    def expire_missing(self, active_track_ids: Set[int], now: float, max_age: float = 2.0) -> None:
        for rule in self.rules:
            rule.expire_tracks(active_track_ids, now)
        expired = [
            key
            for key, state in self._states.items()
            if key[0] not in active_track_ids and state.last_seen is not None and now - state.last_seen > max_age
        ]
        for key in expired:
            del self._states[key]

    def polygons(self, frame_size: Tuple[int, int]) -> List[List[Tuple[float, float]]]:
        """危险区多边形（画红框用）。"""
        width, height = frame_size
        return [
            normalized_polygon(rule.spec["polygon"], width, height)
            for rule in self.rules
            if isinstance(rule, DangerZoneRule)
        ]
