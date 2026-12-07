from __future__ import annotations

from typing import Iterable, List, Sequence, Tuple

import cv2
import numpy as np

from .types import ObjectDetection, PersonPose, SKELETON


# 区域配色（BGR）：危险区红、作业区绿、双手操作位黄。
ZONE_COLORS = {
    "danger": ((0, 0, 255), (0, 0, 255)),
    "work": ((0, 190, 0), (60, 220, 90)),
    "two_hand": ((0, 220, 255), (60, 230, 255)),
}

_FONT = getattr(cv2, "FONT_HERSHEY_SIMPLEX", 0)


def draw_zone(
    frame: np.ndarray,
    key: str,
    label: str,
    polygon: Sequence[Tuple[float, float]],
) -> None:
    """画一个工位区域：半透明填充 + 描边 + 中文标签牌。"""
    if len(polygon) < 3:
        return
    stroke, fill = ZONE_COLORS.get(key, ((200, 200, 200), (200, 200, 200)))
    points = np.array([[int(x), int(y)] for x, y in polygon], dtype=np.int32)
    overlay = frame.copy()
    cv2.fillPoly(overlay, [points], fill)
    cv2.addWeighted(overlay, 0.12, frame, 0.88, 0, frame)
    cv2.polylines(frame, [points], True, stroke, 2, cv2.LINE_AA)

    # 标签牌：贴在框的左上角内侧
    x, y = points[0]
    text = label.encode("utf-8") if isinstance(label, str) else label
    try:
        (tw, th), baseline = cv2.getTextSize(text.decode("utf-8"), _FONT, 0.46, 1)
    except Exception:  # noqa: BLE001 - OpenCV 部分构建不带中文
        (tw, th), baseline = cv2.getTextSize("ZONE", _FONT, 0.46, 1)
    box_x = max(0, min(x, frame.shape[1] - tw - 12))
    box_y = max(th + 6, min(y, frame.shape[0] - 6))
    cv2.rectangle(frame, (box_x, box_y - th - 6), (box_x + tw + 10, box_y), stroke, -1)
    cv2.putText(
        frame,
        text.decode("utf-8") if isinstance(text, bytes) else text,
        (box_x + 5, box_y - 6),
        _FONT,
        0.46,
        (20, 20, 20),
        1,
        cv2.LINE_AA,
    )


def draw_scene(
    frame: np.ndarray,
    poses: Iterable[PersonPose],
    zones: Iterable[Tuple[str, str, Sequence[Tuple[float, float]]]],
    keypoint_confidence: float,
    objects: Iterable[ObjectDetection] = (),
) -> np.ndarray:
    for key, label, polygon in zones:
        draw_zone(frame, key, label, polygon)

    for pose in poses:
        x1, y1, x2, y2 = (int(value) for value in pose.bbox)
        cv2.rectangle(frame, (x1, y1), (x2, y2), (30, 210, 60), 2)
        cv2.putText(
            frame,
            f"ID {pose.track_id} {pose.confidence:.2f}",
            (x1, max(18, y1 - 8)),
            _FONT,
            0.55,
            (30, 210, 60),
            2,
            cv2.LINE_AA,
        )
        for start, end in SKELETON:
            a = pose.keypoints.get(start)
            b = pose.keypoints.get(end)
            if a and b and a.confidence >= keypoint_confidence and b.confidence >= keypoint_confidence:
                cv2.line(frame, (int(a.x), int(a.y)), (int(b.x), int(b.y)), (255, 180, 30), 2)
        for point in pose.keypoints.values():
            if point.confidence >= keypoint_confidence:
                cv2.circle(frame, (int(point.x), int(point.y)), 3, (0, 255, 255), -1)

    colors = {
        "hardhat": (50, 220, 80),
        "helmet": (50, 220, 80),
        "head": (40, 170, 255),
        "no_helmet": (20, 20, 240),
    }
    for item in objects:
        x1, y1, x2, y2 = (int(value) for value in item.bbox)
        color = colors.get(item.label, (190, 100, 220))
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
        cv2.putText(
            frame,
            f"{item.label} {item.confidence:.2f}",
            (x1, max(18, y1 - 6)),
            _FONT,
            0.48,
            color,
            1,
            cv2.LINE_AA,
        )
    return frame
