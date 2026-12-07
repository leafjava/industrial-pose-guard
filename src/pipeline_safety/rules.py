from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .geometry import (
    angle_from_vertical,
    bbox_center,
    boxes_intersect,
    midpoint,
    normalized_polygon,
    point_in_bbox,
    point_in_polygon,
)
from .types import Alert, ObjectDetection, PersonPose, ZoneOverlay


@dataclass
class Condition:
    active: bool
    details: Dict[str, object]
    message: Optional[str] = None


@dataclass
class TemporalState:
    active_since: Optional[float] = None
    last_seen: Optional[float] = None
    last_alert: Optional[float] = None


def _torso_angle(pose: PersonPose, keypoint_confidence: float) -> Optional[float]:
    points = pose.keypoints
    required = ("left_shoulder", "right_shoulder", "left_hip", "right_hip")
    if any(name not in points for name in required):
        return None
    shoulder = midpoint(points["left_shoulder"], points["right_shoulder"], keypoint_confidence)
    hip = midpoint(points["left_hip"], points["right_hip"], keypoint_confidence)
    if shoulder is None or hip is None:
        return None
    return angle_from_vertical(shoulder, hip)


def _shoulder_width(pose: PersonPose, keypoint_confidence: float) -> Optional[float]:
    left = pose.keypoints.get("left_shoulder")
    right = pose.keypoints.get("right_shoulder")
    if not left or not right:
        return None
    if left.confidence < keypoint_confidence or right.confidence < keypoint_confidence:
        return None
    width = math.hypot(left.x - right.x, left.y - right.y)
    return width if width > 1.0 else None


def _person_anchor(pose: PersonPose, keypoint_confidence: float) -> Tuple[float, float]:
    points = pose.keypoints
    if "left_hip" in points and "right_hip" in points:
        hip = midpoint(points["left_hip"], points["right_hip"], keypoint_confidence)
        if hip is not None:
            return hip
    if "left_shoulder" in points and "right_shoulder" in points:
        shoulder = midpoint(points["left_shoulder"], points["right_shoulder"], keypoint_confidence)
        if shoulder is not None:
            return shoulder
    return bbox_center(pose.bbox)


class SafetyRule:
    is_station_rule: bool = False

    def __init__(self, spec: Dict[str, Any], keypoint_confidence: float, default_cooldown: float):
        self.spec = spec
        self.id = str(spec["id"])
        self.type = str(spec["type"])
        self.name = str(spec.get("name", self.id))
        self.severity = str(spec.get("severity", "medium"))
        self.message = str(spec["message"])
        self.duration = float(spec.get("duration_seconds", 0.0))
        self.cooldown = float(spec.get("cooldown_seconds", default_cooldown))
        self.keypoint_confidence = keypoint_confidence

    def condition(
        self,
        pose: PersonPose,
        frame_size: Tuple[int, int],
        objects: Optional[List[ObjectDetection]] = None,
    ) -> Condition:
        raise NotImplementedError

    def condition_scene(
        self,
        poses: List[PersonPose],
        frame_size: Tuple[int, int],
        objects: Optional[List[ObjectDetection]] = None,
    ) -> Condition:
        raise NotImplementedError

    def expire_tracks(self, active_track_ids: Set[int]) -> None:
        return None


class BendRule(SafetyRule):
    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        angle = _torso_angle(pose, self.keypoint_confidence)
        if angle is None:
            return Condition(False, {"reason": "关键点缺失或置信度不足"})
        threshold = float(self.spec.get("threshold_degrees", 42.0))
        return Condition(angle >= threshold, {"torso_angle": round(angle, 1), "threshold": threshold})


class FallRule(SafetyRule):
    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        x1, y1, x2, y2 = pose.bbox
        width = max(1.0, x2 - x1)
        height = max(1.0, y2 - y1)
        aspect_ratio = width / height
        angle = _torso_angle(pose, self.keypoint_confidence)
        if angle is None:
            return Condition(False, {"reason": "关键点缺失或置信度不足"})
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
    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        width, height = frame_size
        polygon = normalized_polygon(self.spec["polygon"], width, height)
        watched = self.spec.get("keypoints", ["left_wrist", "right_wrist", "left_ankle", "right_ankle"])
        entered: List[str] = []
        for name in watched:
            point = pose.keypoints.get(str(name))
            if point and point.confidence >= self.keypoint_confidence and point_in_polygon((point.x, point.y), polygon):
                entered.append(str(name))
        if not entered:
            return Condition(False, {"entered_keypoints": []})

        hands_entered = [name for name in entered if "wrist" in name]
        feet_entered = [name for name in entered if "ankle" in name]
        if hands_entered and not feet_entered:
            body_part = "hand"
            message = str(self.spec.get("hand_message", self.message))
        elif feet_entered and not hands_entered:
            body_part = "foot"
            message = str(self.spec.get("foot_message", self.message))
        else:
            body_part = "hand_and_foot" if (hands_entered and feet_entered) else "body"
            message = self.message

        return Condition(
            True,
            {"entered_keypoints": entered, "body_part": body_part},
            message=message,
        )


class NoHelmetRule(SafetyRule):
    def condition(
        self,
        pose: PersonPose,
        frame_size: Tuple[int, int],
        objects: Optional[List[ObjectDetection]] = None,
    ) -> Condition:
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
    def __init__(self, spec: Dict[str, Any], keypoint_confidence: float, default_cooldown: float):
        super().__init__(spec, keypoint_confidence, default_cooldown)
        self._anchors: Dict[int, Tuple[float, float]] = {}

    def motion_ratio(self, pose: PersonPose, anchor: Tuple[float, float]) -> Optional[float]:
        previous = self._anchors.get(pose.track_id)
        self._anchors[pose.track_id] = anchor
        if previous is None:
            return None
        height = max(1.0, pose.bbox[3] - pose.bbox[1])
        return math.hypot(anchor[0] - previous[0], anchor[1] - previous[1]) / height

    def expire_tracks(self, active_track_ids: Set[int]) -> None:
        for track_id in list(self._anchors):
            if track_id not in active_track_ids:
                del self._anchors[track_id]


class DrowsyRule(_MotionRule):
    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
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
    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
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
    """P0: 左右手腕都在绿色作业区外，且人员仍在工位框内。"""

    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        width, height = frame_size
        work_poly = normalized_polygon(self.spec["polygon"], width, height)
        station_spec = self.spec.get("station_polygon") or self.spec["polygon"]
        station_poly = normalized_polygon(station_spec, width, height)

        anchor = _person_anchor(pose, self.keypoint_confidence)
        if not point_in_polygon(anchor, station_poly):
            return Condition(False, {"reason": "人员已不在工位内"})

        max_torso_angle = float(self.spec.get("max_torso_angle", 40.0))
        torso_angle = _torso_angle(pose, self.keypoint_confidence)
        if torso_angle is not None and torso_angle >= max_torso_angle:
            return Condition(False, {"torso_angle": round(torso_angle, 1), "reason": "躯干倾角过大"})

        left_shoulder = pose.keypoints.get("left_shoulder")
        right_shoulder = pose.keypoints.get("right_shoulder")
        has_upper_body = any(
            pt is not None and pt.confidence >= self.keypoint_confidence
            for pt in (left_shoulder, right_shoulder)
        )
        if not has_upper_body:
            return Condition(False, {"reason": "上肢关键点不足"})

        left_wrist = pose.keypoints.get("left_wrist")
        right_wrist = pose.keypoints.get("right_wrist")
        left_in = bool(
            left_wrist
            and left_wrist.confidence >= self.keypoint_confidence
            and point_in_polygon((left_wrist.x, left_wrist.y), work_poly)
        )
        right_in = bool(
            right_wrist
            and right_wrist.confidence >= self.keypoint_confidence
            and point_in_polygon((right_wrist.x, right_wrist.y), work_poly)
        )
        active = not left_in and not right_in
        visible_wrists = sum(
            1
            for pt in (left_wrist, right_wrist)
            if pt is not None and pt.confidence >= self.keypoint_confidence
        )
        return Condition(
            active,
            {
                "left_wrist_in_zone": left_in,
                "right_wrist_in_zone": right_in,
                "visible_wrists": visible_wrists,
            },
        )


class HandsStoppedRule(SafetyRule):
    """P0: 站直且双手在作业区停住，只看两只手腕的位移，避免与弯腰、倒地叠报。"""

    def __init__(self, spec: Dict[str, Any], keypoint_confidence: float, default_cooldown: float):
        super().__init__(spec, keypoint_confidence, default_cooldown)
        self._wrist_anchors: Dict[int, Tuple[Tuple[float, float], Tuple[float, float]]] = {}

    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        max_torso_angle = float(self.spec.get("max_torso_angle", 30.0))
        torso_angle = _torso_angle(pose, self.keypoint_confidence)
        if torso_angle is not None and torso_angle >= max_torso_angle:
            self._wrist_anchors.pop(pose.track_id, None)
            return Condition(False, {"torso_angle": round(torso_angle, 1), "reason": "躯干未保持直立"})

        left_wrist = pose.keypoints.get("left_wrist")
        right_wrist = pose.keypoints.get("right_wrist")
        if (
            not left_wrist
            or not right_wrist
            or left_wrist.confidence < self.keypoint_confidence
            or right_wrist.confidence < self.keypoint_confidence
        ):
            self._wrist_anchors.pop(pose.track_id, None)
            return Condition(False, {"reason": "双手关键点不可见"})

        if "work_polygon" in self.spec:
            width, height = frame_size
            work_poly = normalized_polygon(self.spec["work_polygon"], width, height)
            in_work = point_in_polygon((left_wrist.x, left_wrist.y), work_poly) or point_in_polygon(
                (right_wrist.x, right_wrist.y), work_poly
            )
            if not in_work:
                self._wrist_anchors.pop(pose.track_id, None)
                return Condition(False, {"reason": "双手未在作业区内"})

        current = ((left_wrist.x, left_wrist.y), (right_wrist.x, right_wrist.y))
        previous = self._wrist_anchors.get(pose.track_id)
        self._wrist_anchors[pose.track_id] = current
        if previous is None:
            return Condition(False, {"reason": "初始化手部位置"})

        height_scale = max(1.0, pose.bbox[3] - pose.bbox[1])
        left_motion = math.hypot(current[0][0] - previous[0][0], current[0][1] - previous[0][1]) / height_scale
        right_motion = math.hypot(current[1][0] - previous[1][0], current[1][1] - previous[1][1]) / height_scale
        motion_threshold = float(self.spec.get("motion_threshold_ratio", 0.015))
        active = left_motion <= motion_threshold and right_motion <= motion_threshold
        details: Dict[str, object] = {
            "left_wrist_motion": round(left_motion, 4),
            "right_wrist_motion": round(right_motion, 4),
            "motion_threshold": motion_threshold,
        }
        if torso_angle is not None:
            details["torso_angle"] = round(torso_angle, 1)
        return Condition(active, details)

    def expire_tracks(self, active_track_ids: Set[int]) -> None:
        for track_id in list(self._wrist_anchors):
            if track_id not in active_track_ids:
                del self._wrist_anchors[track_id]


class SingleHandOffRule(SafetyRule):
    """P0: 两个黄色双手操作位中，仅有一只手在框内、缺少另一只手。"""

    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        width, height = frame_size
        if "station_polygon" in self.spec:
            station_poly = normalized_polygon(self.spec["station_polygon"], width, height)
            if not point_in_polygon(_person_anchor(pose, self.keypoint_confidence), station_poly):
                return Condition(False, {"reason": "人员已不在工位内"})

        max_torso_angle = float(self.spec.get("max_torso_angle", 40.0))
        torso_angle = _torso_angle(pose, self.keypoint_confidence)
        if torso_angle is not None and torso_angle >= max_torso_angle:
            return Condition(False, {"torso_angle": round(torso_angle, 1), "reason": "躯干倾角过大"})

        boxes = [normalized_polygon(poly, width, height) for poly in self.spec["polygons"]]
        wrists = [
            pt
            for name in ("left_wrist", "right_wrist")
            if (pt := pose.keypoints.get(name)) is not None and pt.confidence >= self.keypoint_confidence
        ]
        occupied_indices: List[int] = []
        for idx, box in enumerate(boxes):
            if any(point_in_polygon((pt.x, pt.y), box) for pt in wrists):
                occupied_indices.append(idx)

        occupied = len(occupied_indices)
        # 恰好 1 个操作位有手、另 1 个空缺才触发单手脱离；0 个有手交由「双手离开作业区」处理
        active = occupied == 1
        return Condition(
            active,
            {
                "occupied_boxes": occupied,
                "required_boxes": len(boxes),
                "occupied_indices": occupied_indices,
            },
        )


class PersonLeftStationRule(SafetyRule):
    """P0: 人员走出绿色工位框或彻底离开画面。"""

    is_station_rule: bool = True

    def __init__(self, spec: Dict[str, Any], keypoint_confidence: float, default_cooldown: float):
        super().__init__(spec, keypoint_confidence, default_cooldown)
        self._has_seen_person = False
        self.last_track_id = 0

    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        return self.condition_scene([pose], frame_size, objects)

    def condition_scene(
        self,
        poses: List[PersonPose],
        frame_size: Tuple[int, int],
        objects: Optional[List[ObjectDetection]] = None,
    ) -> Condition:
        width, height = frame_size
        station_poly = normalized_polygon(self.spec["polygon"], width, height)
        in_station = [
            pose
            for pose in poses
            if point_in_polygon(_person_anchor(pose, self.keypoint_confidence), station_poly)
        ]
        if in_station:
            self._has_seen_person = True
            self.last_track_id = in_station[0].track_id
            return Condition(False, {"in_station_count": len(in_station)})

        if poses:
            self._has_seen_person = True
            self.last_track_id = poses[0].track_id
            return Condition(True, {"reason": "人员已走出工位区域", "detected_people": len(poses)})

        require_prior = bool(self.spec.get("require_prior_presence", True))
        if self._has_seen_person or not require_prior:
            return Condition(True, {"reason": "画面中未检测到在岗人员", "detected_people": 0})
        return Condition(False, {"reason": "等待人员上岗", "detected_people": 0})


class HandNearHeadRule(SafetyRule):
    """P0: 任一手腕贴近同侧耳朵或鼻子（不加低头条件，避免与疑似睡着冲突）。"""

    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        shoulder_w = _shoulder_width(pose, self.keypoint_confidence)
        if shoulder_w is None:
            return Condition(False, {"reason": "肩部关键点不可见"})

        threshold = float(self.spec.get("distance_shoulder_ratio", 0.38))
        pairs = (
            ("left_wrist", ("left_ear", "nose")),
            ("right_wrist", ("right_ear", "nose")),
        )
        best_ratio: Optional[float] = None
        best_pair: Optional[Tuple[str, str]] = None
        for wrist_name, targets in pairs:
            wrist = pose.keypoints.get(wrist_name)
            if not wrist or wrist.confidence < self.keypoint_confidence:
                continue
            for target_name in targets:
                target = pose.keypoints.get(target_name)
                if not target or target.confidence < self.keypoint_confidence:
                    continue
                ratio = math.hypot(wrist.x - target.x, wrist.y - target.y) / shoulder_w
                if best_ratio is None or ratio < best_ratio:
                    best_ratio = ratio
                    best_pair = (wrist_name, target_name)

        if best_ratio is None:
            return Condition(False, {"reason": "手腕或头部关键点不足"})
        return Condition(
            best_ratio <= threshold,
            {
                "distance_ratio": round(best_ratio, 3),
                "threshold_ratio": threshold,
                "matched_pair": list(best_pair) if best_pair else [],
            },
        )


class HeadTurnRule(SafetyRule):
    """P1: 躯干直立但明显扭头张望。"""

    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        max_torso_angle = float(self.spec.get("max_torso_angle", 25.0))
        torso_angle = _torso_angle(pose, self.keypoint_confidence)
        if torso_angle is not None and torso_angle >= max_torso_angle:
            return Condition(False, {"torso_angle": round(torso_angle, 1), "reason": "躯干未保持直立"})

        shoulder_w = _shoulder_width(pose, self.keypoint_confidence)
        nose = pose.keypoints.get("nose")
        if shoulder_w is None or not nose or nose.confidence < self.keypoint_confidence:
            return Condition(False, {"reason": "头部或肩部关键点不可见"})
        shoulder_mid = midpoint(
            pose.keypoints["left_shoulder"],
            pose.keypoints["right_shoulder"],
            self.keypoint_confidence,
        )
        if shoulder_mid is None:
            return Condition(False, {"reason": "肩部关键点不足"})

        offset_ratio = abs(nose.x - shoulder_mid[0]) / shoulder_w
        threshold = float(self.spec.get("yaw_offset_ratio", 0.28))
        return Condition(
            offset_ratio >= threshold,
            {"yaw_offset_ratio": round(offset_ratio, 3), "threshold": threshold},
        )


class HandAboveShoulderRule(SafetyRule):
    """P1: 手臂高举伸入上方区域。"""

    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        shoulder_w = _shoulder_width(pose, self.keypoint_confidence)
        if shoulder_w is None:
            return Condition(False, {"reason": "肩部关键点不可见"})

        margin_ratio = float(self.spec.get("above_shoulder_ratio", 0.25))
        raised: List[str] = []
        for side in ("left", "right"):
            wrist = pose.keypoints.get(f"{side}_wrist")
            shoulder = pose.keypoints.get(f"{side}_shoulder")
            if (
                wrist
                and shoulder
                and wrist.confidence >= self.keypoint_confidence
                and shoulder.confidence >= self.keypoint_confidence
                and (shoulder.y - wrist.y) >= margin_ratio * shoulder_w
            ):
                raised.append(f"{side}_wrist")
        return Condition(bool(raised), {"raised_wrists": raised, "above_shoulder_ratio": margin_ratio})


class SingleFootLiftRule(SafetyRule):
    """P1: 单脚离地。"""

    def condition(self, pose: PersonPose, frame_size: Tuple[int, int], objects=None) -> Condition:
        max_torso_angle = float(self.spec.get("max_torso_angle", 30.0))
        torso_angle = _torso_angle(pose, self.keypoint_confidence)
        if torso_angle is not None and torso_angle >= max_torso_angle:
            return Condition(False, {"torso_angle": round(torso_angle, 1), "reason": "躯干未保持直立"})

        left_ankle = pose.keypoints.get("left_ankle")
        right_ankle = pose.keypoints.get("right_ankle")
        if (
            not left_ankle
            or not right_ankle
            or left_ankle.confidence < self.keypoint_confidence
            or right_ankle.confidence < self.keypoint_confidence
        ):
            return Condition(False, {"reason": "双脚踝关键点不可见"})

        height = max(1.0, pose.bbox[3] - pose.bbox[1])
        lift_ratio = abs(left_ankle.y - right_ankle.y) / height
        threshold = float(self.spec.get("lift_height_ratio", 0.07))
        return Condition(
            lift_ratio >= threshold,
            {"lift_height_ratio": round(lift_ratio, 3), "threshold": threshold},
        )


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
    "hands_stopped": HandsStoppedRule,
    "single_hand_off": SingleHandOffRule,
    "person_left": PersonLeftStationRule,
    "hand_near_head": HandNearHeadRule,
    "head_turn": HeadTurnRule,
    "hand_above_shoulder": HandAboveShoulderRule,
    "single_foot_lift": SingleFootLiftRule,
}


class RuleEngine:
    STATION_TRACK_KEY = -1

    def __init__(self, rules: Iterable[Dict[str, Any]], keypoint_confidence: float, default_cooldown: float):
        self.rules: List[SafetyRule] = [
            RULE_TYPES[str(spec["type"])](spec, keypoint_confidence, default_cooldown)
            for spec in rules
            if spec.get("enabled", True)
        ]
        self._states: Dict[Tuple[int, str], TemporalState] = {}

    def _apply_temporal(
        self,
        rule: SafetyRule,
        state_key: Tuple[int, str],
        track_id: int,
        result: Condition,
        now: float,
    ) -> Optional[Alert]:
        state = self._states.setdefault(state_key, TemporalState())
        if not result.active:
            state.active_since = None
            state.last_seen = now
            return None

        if state.active_since is None or (state.last_seen is not None and now - state.last_seen > 1.0):
            state.active_since = now
        state.last_seen = now
        active_duration = now - state.active_since
        cooled_down = state.last_alert is None or now - state.last_alert >= rule.cooldown
        if active_duration >= rule.duration and cooled_down:
            state.last_alert = now
            details = dict(result.details)
            details["active_duration"] = round(active_duration, 2)
            return Alert(
                rule_id=rule.id,
                rule_type=rule.type,
                rule_name=rule.name,
                severity=rule.severity,
                track_id=track_id,
                message=result.message or rule.message,
                details=details,
            )
        return None

    def evaluate(
        self,
        pose: PersonPose,
        frame_size: Tuple[int, int],
        now: float,
        objects: Optional[List[ObjectDetection]] = None,
    ) -> List[Alert]:
        alerts: List[Alert] = []
        for rule in self.rules:
            if rule.is_station_rule:
                continue
            result = rule.condition(pose, frame_size, objects)
            alert = self._apply_temporal(rule, (pose.track_id, rule.id), pose.track_id, result, now)
            if alert is not None:
                alerts.append(alert)
        return alerts

    def evaluate_scene(
        self,
        poses: List[PersonPose],
        frame_size: Tuple[int, int],
        now: float,
        objects: Optional[List[ObjectDetection]] = None,
    ) -> List[Alert]:
        alerts: List[Alert] = []
        active_ids: Set[int] = set()
        for pose in poses:
            active_ids.add(pose.track_id)
            alerts.extend(self.evaluate(pose, frame_size, now, objects))
        for rule in self.rules:
            if not rule.is_station_rule:
                continue
            result = rule.condition_scene(poses, frame_size, objects)
            track_id = getattr(rule, "last_track_id", 0)
            alert = self._apply_temporal(rule, (self.STATION_TRACK_KEY, rule.id), track_id, result, now)
            if alert is not None:
                alerts.append(alert)
        self.expire_missing(active_ids, now)
        return alerts

    def expire_missing(self, active_track_ids: Set[int], now: float, max_age: float = 2.0) -> None:
        for rule in self.rules:
            rule.expire_tracks(active_track_ids)
        expired = [
            key
            for key, state in self._states.items()
            if key[0] != self.STATION_TRACK_KEY
            and key[0] not in active_track_ids
            and state.last_seen is not None
            and now - state.last_seen > max_age
        ]
        for key in expired:
            del self._states[key]

    def normalized_zones(self) -> List[Dict[str, Any]]:
        """返回供前端 Canvas 与后端绘制共用的 0~1 归一化区域列表（红/绿/黄框）。"""
        zones: List[Dict[str, Any]] = []
        has_work_zone = False
        for rule in self.rules:
            if isinstance(rule, HandsOffZoneRule):
                has_work_zone = True
                zones.append(
                    {
                        "role": "work",
                        "label": str(rule.spec.get("zone_label", "作业区")),
                        "rule_id": rule.id,
                        "points": [[float(x), float(y)] for x, y in rule.spec["polygon"]],
                    }
                )
        for rule in self.rules:
            if isinstance(rule, PersonLeftStationRule) and not has_work_zone:
                zones.append(
                    {
                        "role": "work",
                        "label": str(rule.spec.get("zone_label", "工位区")),
                        "rule_id": rule.id,
                        "points": [[float(x), float(y)] for x, y in rule.spec["polygon"]],
                    }
                )
            elif isinstance(rule, SingleHandOffRule):
                labels = rule.spec.get("zone_labels") or ["左手操作位", "右手操作位"]
                for idx, poly in enumerate(rule.spec["polygons"]):
                    label = str(labels[idx]) if idx < len(labels) else f"操作位 {idx + 1}"
                    zones.append(
                        {
                            "role": "hands",
                            "label": label,
                            "rule_id": rule.id,
                            "points": [[float(x), float(y)] for x, y in poly],
                        }
                    )
            elif isinstance(rule, DangerZoneRule):
                zones.append(
                    {
                        "role": "danger",
                        "label": str(rule.spec.get("zone_label", "危险区")),
                        "rule_id": rule.id,
                        "points": [[float(x), float(y)] for x, y in rule.spec["polygon"]],
                    }
                )
        return zones

    def polygons(self, frame_size: Tuple[int, int]) -> List[ZoneOverlay]:
        width, height = frame_size
        return [
            ZoneOverlay(
                role=str(zone["role"]),
                label=str(zone["label"]),
                rule_id=str(zone["rule_id"]),
                points=normalized_polygon(zone["points"], width, height),
            )
            for zone in self.normalized_zones()
        ]
