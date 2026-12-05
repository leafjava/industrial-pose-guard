"""工位区域：危险区、作业区、双手操作位。

三个区域用同一套归一化坐标（0～1，原点左上）描述，规则引擎和前端画框
读的是同一份配置，屏幕上画的框和后台判定用的框永远是同一个。

- ``danger``   危险区（红框）：伸进去就报警，来自 ``danger_zone`` 规则的 polygon。
- ``work``     作业区（绿框）：工位上该站的位置，也是双手该待着的地方。
- ``two_hand`` 双手操作位（黄框）：身前两个小框，两只手都该在里面。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .geometry import normalized_polygon

Point = Tuple[float, float]


@dataclass(frozen=True)
class Zone:
    """一个带中文标签的区域。"""

    key: str
    label: str
    polygon: Tuple[Point, ...]

    def scaled(self, width: int, height: int) -> List[Point]:
        return normalized_polygon(self.polygon, width, height)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "polygon": [[round(x, 4), round(y, 4)] for x, y in self.polygon],
        }


def _polygon(value: Iterable[Iterable[float]]) -> Tuple[Point, ...]:
    return tuple((float(point[0]), float(point[1])) for point in value)


class ZoneRegistry:
    """汇总工位上的所有区域。"""

    def __init__(
        self,
        zones_config: Optional[Dict[str, Any]] = None,
        rules: Optional[Iterable[Dict[str, Any]]] = None,
    ):
        self._zones: Dict[str, Zone] = {}
        self._two_hand: List[Zone] = []
        self._load(zones_config or {}, rules or [])

    def _load(self, zones_config: Dict[str, Any], rules: Iterable[Dict[str, Any]]) -> None:
        # 危险区：直接读 danger_zone 规则的 polygon，避免同一块地方写两遍坐标。
        for rule in rules:
            if rule.get("type") != "danger_zone" or not rule.get("enabled", True):
                continue
            polygon = rule.get("polygon")
            if polygon and len(polygon) >= 3:
                self._zones["danger"] = Zone("danger", str(rule.get("zone_label", "危险区")), _polygon(polygon))
            break

        work = zones_config.get("work") or {}
        if work.get("polygon") and len(work["polygon"]) >= 3:
            self._zones["work"] = Zone("work", str(work.get("label", "作业区")), _polygon(work["polygon"]))

        for index, item in enumerate(zones_config.get("two_hand") or []):
            polygon = item.get("polygon")
            if not polygon or len(polygon) < 3:
                continue
            label = str(item.get("label") or "双手操作位")
            self._two_hand.append(Zone(f"two_hand_{index}", label, _polygon(polygon)))

    # ───────────── 查询 ─────────────

    def get(self, key: str) -> Optional[Zone]:
        return self._zones.get(key)

    @property
    def danger(self) -> Optional[Zone]:
        return self._zones.get("danger")

    @property
    def work(self) -> Optional[Zone]:
        return self._zones.get("work")

    @property
    def two_hand(self) -> List[Zone]:
        return list(self._two_hand)

    def work_polygon(self, width: int, height: int) -> Optional[List[Point]]:
        zone = self.work
        return zone.scaled(width, height) if zone else None

    def two_hand_polygons(self, width: int, height: int) -> List[List[Point]]:
        return [zone.scaled(width, height) for zone in self._two_hand]

    # ───────────── 输出 ─────────────

    def as_dict(self, frame_size: Optional[Tuple[int, int]] = None) -> Dict[str, Any]:
        """给前端用的区域描述。坐标保持归一化，前端按视频实际尺寸换算。"""
        width, height = frame_size if frame_size else (0, 0)
        payload: Dict[str, Any] = {
            "danger": self.danger.as_dict() if self.danger else None,
            "work": self.work.as_dict() if self.work else None,
            "two_hand": [zone.as_dict() for zone in self._two_hand],
        }
        if width and height:
            payload["frame"] = {"width": width, "height": height}
        return payload

    def polygons_for_render(self, frame_size: Tuple[int, int]) -> List[Tuple[str, str, List[Point]]]:
        """给 OpenCV 预览用的 ``(key, label, 多边形)`` 列表。"""
        width, height = frame_size
        items: List[Tuple[str, str, List[Point]]] = []
        for zone in (self.danger, self.work):
            if zone:
                items.append((zone.key, zone.label, zone.scaled(width, height)))
        for zone in self._two_hand:
            items.append((zone.key, zone.label, zone.scaled(width, height)))
        return items


def zone_registry_from_config(config: Dict[str, Any]) -> ZoneRegistry:
    """从整份安全配置里抽出区域。"""
    return ZoneRegistry(config.get("zones") or {}, config.get("rules") or [])
