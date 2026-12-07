"""新规则的最小可运行验证：不依赖 torch / ultralytics，只用合成骨架。

参考站位（1280×720 画面）：工人站在 x≈0.40，肩宽约 154px，
双手放在身前两个黄色操作位里。所有场景都从这一站位推演。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.pipeline_safety.config import load_config
from src.pipeline_safety.rules import RuleEngine
from src.pipeline_safety.types import Keypoint, PersonPose
from src.pipeline_safety.zones import zone_registry_from_config

CONFIG = load_config(ROOT / "config" / "safety" / "default.json")
FRAME = (1280, 720)

# 参考站位
REFERENCE = dict(
    nose=(512, 150), ear_l=(480, 162), ear_r=(544, 162),
    shoulder_l=(435, 250), shoulder_r=(589, 250),
    elbow_l=(420, 320), elbow_r=(604, 320),
    wrist_l=(442, 390), wrist_r=(582, 390),
    hip_l=(461, 480), hip_r=(563, 480),
    knee_l=(461, 610), knee_r=(563, 610),
    ankle_l=(461, 700), ankle_r=(563, 700),
)

ENGINE = RuleEngine(CONFIG["rules"], 0.35, 8.0, zone_registry_from_config(CONFIG))


def make_pose(track_id=1, **overrides):
    values = dict(REFERENCE)
    values.update(overrides)
    names = ["nose", "left_ear", "right_ear", "left_shoulder", "right_shoulder",
             "left_elbow", "right_elbow", "left_wrist", "right_wrist",
             "left_hip", "right_hip", "left_knee", "right_knee", "left_ankle", "right_ankle"]
    order = ["nose", "ear_l", "ear_r", "shoulder_l", "shoulder_r", "elbow_l", "elbow_r",
             "wrist_l", "wrist_r", "hip_l", "hip_r", "knee_l", "knee_r", "ankle_l", "ankle_r"]
    kps = {
        name: Keypoint(x=float(values[key][0]), y=float(values[key][1]), confidence=0.95)
        for name, key in zip(names, order)
    }
    return PersonPose(track_id=track_id, bbox=(400.0, 120.0, 620.0, 720.0),
                      confidence=0.95, keypoints=kps)


def fresh_engine():
    global ENGINE
    ENGINE = RuleEngine(CONFIG["rules"], 0.35, 8.0, zone_registry_from_config(CONFIG))


def run(pose, seconds=6.0, step=0.1, objects=None, moving=False):
    """按固定步长推进时间，返回这段时间内产生的告警。moving=True 表示双手在做活。"""
    now = 1000.0
    fired = []
    steps = int(seconds / step)
    for index in range(steps):
        now += step
        current = pose
        if moving:
            offset = 55.0 if index % 2 == 0 else -55.0
            current = make_pose(
                track_id=pose.track_id,
                wrist_l=(pose.keypoints["left_wrist"].x + offset, pose.keypoints["left_wrist"].y),
                wrist_r=(pose.keypoints["right_wrist"].x - offset, pose.keypoints["right_wrist"].y),
            )
        for alert in ENGINE.evaluate_frame([current], FRAME, now, objects):
            fired.append((alert.rule_id, alert.message, round(alert.details.get("active_duration", 0), 2)))
        ENGINE.expire_missing({current.track_id}, now)
    return fired


def show(title, fired):
    print(f"\n=== {title} ===")
    if not fired:
        print("  (无告警)")
    for rule_id, message, duration in fired:
        print(f"  · {rule_id:28s} {duration:>5}s  {message}")


def main() -> int:
    failures = []

    def expect(name, fired, want, forbid=()):
        ids = {r for r, _, _ in fired}
        if want not in ids:
            failures.append(f"{name}：没有触发 {want}（实际 {sorted(ids)}）")
        for bad in forbid:
            if bad in ids:
                failures.append(f"{name}：同时触发了 {bad}")


    # 1) 正常作业：双手在黄色操作位里持续动作，不该报警
    fresh_engine()
    fired = run(make_pose(), 8.0, moving=True)
    show("正常作业（不该报警）", fired)
    if fired:
        failures.append(f"正常作业误报：{[r for r, _, _ in fired]}")

    # 2) 双手抽到身侧
    fresh_engine()
    fired = run(make_pose(wrist_l=(300, 390), wrist_r=(724, 390)), 6.0)
    show("双手离开作业区", fired)
    expect("双手离开作业区", fired, "hands_off_work_zone",
           forbid=("single_hand_off_station", "hands_motion_stopped"))

    # 3) 双手停住（在黄框里不动）
    fresh_engine()
    fired = run(make_pose(), 8.0, moving=False)
    show("双手动作停止", fired)
    expect("双手动作停止", fired, "hands_motion_stopped",
           forbid=("single_hand_off_station", "hands_off_work_zone"))

    # 4) 单手脱离操作位（右手抽走）
    fresh_engine()
    fired = run(make_pose(wrist_r=(900, 390)), 6.0)
    show("单手脱离操作位", fired)
    expect("单手脱离操作位", fired, "single_hand_off_station", forbid=("hands_off_work_zone",))

    # 5) 手贴近头部
    fresh_engine()
    fired = run(make_pose(wrist_l=(470, 165)), 6.0)
    show("手贴近头部", fired)
    expect("手贴近头部", fired, "hand_near_head")

    # 6) 人员离开工位（人走出绿框，但还在画面里）
    fresh_engine()
    fired = run(make_pose(shoulder_l=(180, 250), shoulder_r=(334, 250),
                          elbow_l=(165, 320), elbow_r=(349, 320),
                          wrist_l=(180, 390), wrist_r=(360, 390),
                          nose=(257, 150), ear_l=(225, 162), ear_r=(289, 162),
                          hip_l=(206, 480), hip_r=(308, 480),
                          knee_l=(206, 610), knee_r=(308, 610),
                          ankle_l=(206, 700), ankle_r=(308, 700)), 6.0)
    show("人员离开工位（走出绿框）", fired)
    expect("人员离开工位", fired, "person_left_station",
           forbid=("hands_off_work_zone", "hands_motion_stopped", "head_turned_away"))

    # 7) 人员离开画面（跟踪消失）
    fresh_engine()
    now = 2000.0
    fired = []
    pose = make_pose()
    for _ in range(20):
        now += 0.1
        for alert in ENGINE.evaluate_frame([pose], FRAME, now):
            fired.append((alert.rule_id, alert.message, 0.0))
    for _ in range(30):
        now += 0.1
        for alert in ENGINE.evaluate_frame([], FRAME, now):
            fired.append((alert.rule_id, alert.message, 0.0))
    show("人员离开画面", fired)
    expect("人员离开画面", fired, "person_left_station")

    # 8) 弯腰（已有规则仍要能演，且不与手部规则叠报）
    fresh_engine()
    fired = run(make_pose(nose=(583, 300), ear_l=(551, 312), ear_r=(615, 312),
                          shoulder_l=(506, 409), shoulder_r=(660, 409),
                          elbow_l=(470, 500), elbow_r=(640, 500),
                          wrist_l=(500, 590), wrist_r=(620, 590)), 6.0)
    show("过度弯腰", fired)
    expect("过度弯腰", fired, "excessive_bend", forbid=("hands_motion_stopped",))

    # 9) 危险区（手伸进红框）——话术要分开
    fresh_engine()
    fired = run(make_pose(wrist_l=(980, 400)), 6.0)
    show("手进入危险区域", fired)
    expect("手进入危险区域", fired, "danger_zone_entry", forbid=("single_hand_off_station",))
    message = [m for r, m, _ in fired if r == "danger_zone_entry"][0]
    if "手" not in message:
        failures.append(f"危险区话术没有区分手：{message}")

    # 10) 脚进入危险区域
    fresh_engine()
    fired = run(make_pose(ankle_l=(980, 700)), 6.0)
    show("脚进入危险区域", fired)
    message = [m for r, m, _ in fired if r == "danger_zone_entry"]
    if not message:
        failures.append("脚进入危险区域 没有触发")
    elif "脚" not in message[0]:
        failures.append(f"危险区话术没有区分脚：{message[0]}")

    # 11) 单脚离地
    fresh_engine()
    fired = run(make_pose(ankle_l=(461, 640)), 6.0)
    show("单脚离地", fired)
    expect("单脚离地", fired, "single_foot_raised")

    # 12) 半身坐姿在绿框内 + ByteTrack 切换 track_id（1 -> 2）绝不能误报「人员离开工位」
    fresh_engine()
    now = 3000.0
    fired = []
    seated_t1 = make_pose(track_id=1, hip_l=(461, 718), hip_r=(563, 718))
    seated_t2 = make_pose(track_id=2, hip_l=(461, 718), hip_r=(563, 718))
    for i in range(40):
        now += 0.1
        p = seated_t1 if i < 15 else seated_t2
        for alert in ENGINE.evaluate_frame([p], FRAME, now):
            fired.append((alert.rule_id, alert.message, 0.0))
    show("半身在岗 + 换 track_id（不该报离岗）", fired)
    if any(r == "person_left_station" for r, _, _ in fired):
        failures.append("半身在岗换 track_id 误报了 person_left_station")

    # 13) 动态关闭某条规则后，该规则不再报警，其他规则正常报警
    fresh_engine()
    ENGINE.set_rule_enabled("hand_near_head", False)
    fired = run(make_pose(wrist_l=(470, 165)), 4.0)
    if any(r == "hand_near_head" for r, _, _ in fired):
        failures.append("动态关闭 hand_near_head 后仍然触发了告警")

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
