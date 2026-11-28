# Industrial Pose Guard

高危作业姿态安全防护 Skill。Agent 用它盯一个工位：读取姿态风险、播报纠正、在紧急级别升级，并取回可审计事件。

## 何时调用

- 用户要求监控流水线、工位、弯腰、跌倒、晕倒、低头不动、危险区域或安全帽。
- 班前开工、异常升级、班后复盘需要结构化姿态事件。
- 重复性动作的幅度检查只作为补充，入口是 `/coach`。

## 权限

- 需要工位摄像头画面。
- 只输出规则结论和证据数值，不生成医疗诊断。
- 疑似跌倒和疑似晕倒必须由现场安全员确认后才算处置完成。

## 输入

工位与规则在 `config/safety/default.json`。实时帧提交到：

`POST /safety/api/frame`，表单字段 `frame`。

## 输出

`GET /safety/api/events` 返回事件列表：

- `station`：工位
- `rule_id` / `rule_name` / `severity` / `message`
- `details`：倾角、运动量或检测依据
- `acknowledged`：安全员是否已确认

## 编排约定

| severity | Agent 动作 |
|---|---|
| `high` | 向班组发送 `message`，不中断产线 |
| `critical` | 通知现场安全员，附上 `details`，等待人工确认 |

`critical` 对应 `fall_detected` 与 `possible_unconsciousness`。安全帽、弯腰、低头静止和危险区域按配置发出，不把辅助检测直接升级成停线。

## 接口

| 方法 | 路径 | 作用 |
|---|---|---|
| GET | `/safety/monitor` | 实时监测工作台 |
| POST | `/safety/api/frame` | 提交一帧画面 |
| GET | `/safety/api/events` | 读取告警 |
| POST | `/safety/api/events/<id>/acknowledge` | 确认告警 |
| GET | `/safety/api/summary` | 汇总 |
| GET | `/coach` | 标准作业姿态矫正 |

服务入口：`python web_app.py`，默认端口 `4000`。
