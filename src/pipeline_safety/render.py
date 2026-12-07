from __future__ import annotations

from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Set, Tuple, Union

import cv2
import numpy as np

from .types import ObjectDetection, PersonPose, SKELETON, ZoneOverlay

ZoneInput = Union[ZoneOverlay, Sequence[Tuple[float, float]]]

# BGR colors for OpenCV
ZONE_STYLES = {
    "work": {
        "fill": (60, 190, 80),
        "border": (50, 220, 90),
        "alpha": 0.10,
        "ascii": "WORK ZONE",
    },
    "hands": {
        "fill": (0, 200, 245),
        "border": (0, 220, 255),
        "alpha": 0.14,
        "ascii": "HAND ZONE",
    },
    "danger": {
        "fill": (0, 0, 200),
        "border": (0, 0, 255),
        "alpha": 0.18,
        "ascii": "DANGER ZONE",
    },
}


def _load_cjk_font(size: int = 18):
    try:
        from PIL import ImageFont
    except ImportError:
        return None
    candidates = (
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "/System/Library/Fonts/PingFang.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return None


_CJK_FONT = _load_cjk_font(18)


def _draw_zone_labels(frame: np.ndarray, labels: List[Tuple[int, int, str, Tuple[int, int, int], str]]) -> np.ndarray:
    if not labels:
        return frame
    if _CJK_FONT is not None:
        try:
            from PIL import Image, ImageDraw

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            img = Image.fromarray(rgb)
            draw = ImageDraw.Draw(img)
            for x, y, text, bgr, _ascii in labels:
                r, g, b = bgr[2], bgr[1], bgr[0]
                bbox = draw.textbbox((x, y), text, font=_CJK_FONT)
                pad_x, pad_y = 6, 3
                draw.rectangle(
                    (bbox[0] - pad_x, bbox[1] - pad_y, bbox[2] + pad_x, bbox[3] + pad_y),
                    fill=(15, 23, 38),
                    outline=(r, g, b),
                    width=1,
                )
                draw.text((x, y), text, font=_CJK_FONT, fill=(r, g, b))
            frame[:] = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
            return frame
        except Exception:
            pass

    for x, y, _text, bgr, ascii_text in labels:
        cv2.putText(
            frame,
            ascii_text,
            (x, max(20, y + 16)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            bgr,
            2,
            cv2.LINE_AA,
        )
    return frame


def draw_scene(
    frame: np.ndarray,
    poses: Iterable[PersonPose],
    polygons: Iterable[ZoneInput],
    keypoint_confidence: float,
    objects: Iterable[ObjectDetection] = (),
    alert_track_ids: Optional[Set[int]] = None,
) -> np.ndarray:
    flagged_tracks = alert_track_ids or set()
    zone_labels: List[Tuple[int, int, str, Tuple[int, int, int], str]] = []

    for item in polygons:
        if isinstance(item, ZoneOverlay):
            role = item.role if item.role in ZONE_STYLES else "danger"
            label = item.label
            raw_points = item.points
        else:
            role = "danger"
            label = "危险区"
            raw_points = item

        style = ZONE_STYLES[role]
        points = np.array(raw_points, dtype=np.int32)
        if len(points) < 3:
            continue
        overlay = frame.copy()
        cv2.fillPoly(overlay, [points], style["fill"])
        alpha = float(style["alpha"])
        cv2.addWeighted(overlay, alpha, frame, 1.0 - alpha, 0, frame)
        cv2.polylines(frame, [points], True, style["border"], 2)

        top_x = int(np.min(points[:, 0])) + 8
        top_y = max(8, int(np.min(points[:, 1])) + 6)
        zone_labels.append((top_x, top_y, label, style["border"], str(style["ascii"])))

    for pose in poses:
        x1, y1, x2, y2 = (int(value) for value in pose.bbox)
        is_alert = pose.track_id in flagged_tracks
        box_color = (30, 30, 240) if is_alert else (30, 210, 60)
        thickness = 3 if is_alert else 2
        cv2.rectangle(frame, (x1, y1), (x2, y2), box_color, thickness)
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

    _draw_zone_labels(frame, zone_labels)
    return frame
