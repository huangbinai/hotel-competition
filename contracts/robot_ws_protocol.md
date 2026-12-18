# A 模块 ↔ 云端 Hub 双向 WSS 接入协议（`robot_ws_protocol` v1.0）

> **面向对象**：A 模块（导航定位与运动控制 / 梯控 / BMS / AimDK 动作执行）开发工程师。  
> **连接模型**：机器人端作为 **WebSocket Client** 主动出站连接公网服务器 Nginx 暴露的 WSS 端点，彻底规避机器人跨公网被反向直连和 NAT 穿透难题。

---

## 1. 连接与鉴权规范

- **生产连接 URL**：`wss://<PUBLIC_DOMAIN>/ws/robot?device_id=<ROBOT_DEVICE_ID>`
- **本地/局域网调试 URL**：`ws://127.0.0.1:8080/ws/robot?device_id=a3u-nanhu-01`
- **鉴权方式**（二选一，推荐 Header）：
  1. HTTP Header：`Authorization: Bearer <ROBOT_DEVICE_TOKEN>`
  2. Query 兜底（仅无法自定义 WS Header 的 SDK 使用）：`?device_id=...&token=<ROBOT_DEVICE_TOKEN>`
- **断线重连策略**：A 端实现指数退避重连（`1s → 2s → 4s → 最大 10s`），重连成功后立即上报一次全量 `robot.heartbeat`。
- **白名单补发**：每个鉴权连接的首个有效心跳后，Hub 异步补发仍未确认的当前白名单（含初始版本），使用新 `cmd_id` 并保留原 `updated_at`。仅对应版本的肯定回执可确认同步。A 按时间先后应用，等时同内容幂等接受，等时不同内容拒绝 `WHITELIST_CONFLICT`，旧版本拒绝 `STALE_WHITELIST`。同一连接不按心跳反复重试。

---

## 2. 安全闭环与心跳看门狗红线（强制要求）

1. **5 秒心跳超时本机保护**：A 端每 `1s` 上报一次 `robot.heartbeat`，Hub 收到后在 `0.5s` 内回传 `hub.pong`。连续 `5s` 未收到新鲜 `hub.pong` 或 WSS 断开，A 本机中止远程导航及返程（`CANCELLED`）、梯控陪同（`FAILED`）、舞蹈及其他动作（`ABORTED`，恢复安全姿态）。终态携带 `HUB_DISCONNECTED`，未发出的终态在重连后补送，禁止恢复远程任务。保留本机避障停稳、回充和急停保护。
2. **2 米净空本机检测**：收到 `cmd.check_clearance_2m` 或执行 `cmd.play_dance` 前，A 必须利用机载激光雷达 / 深度视觉检测周围半径 `2.0m` 内是否存在人或障碍物，并将真实最小距离上报给 Hub；若 `< 2.0m` 则本机直接拒绝起舞并回报 `CLEARANCE_BLOCKED`。
3. **楼层限权本机强校验**：Hub 通过 `cmd.sync_floor_whitelist` 下发 `guest_floors` 与 `staff_floors` 后，A 持久化缓存在本机内存/配置中；乘梯前必须在 A 本机二次校验目标楼层是否合法，非白名单楼层直接拦截并触发提示语音。

---

## 3. 通用消息帧格式

所有 JSON 帧均遵循统一外层包络：

```json
{
  "msg_id": "msg_9a8b7c6d",
  "type": "robot.heartbeat",
  "device_id": "a3u-nanhu-01",
  "timestamp": "2026-12-16T12:00:00+08:00",
  "payload": {}
}
```

- Hub 下发的所有指令 `cmd.*` 均携带 `cmd_id`（用于幂等去重）。
- A 收到任何 `cmd.*` 后应立即返回一条 `cmd.ack`，并在执行结束时回报对应状态事件。
- 节目必需动作须同时取得 `accepted=true` 与相同 `cmd_id`、`program_id`、`item_index` 的 `COMPLETED`，允许终态先到。自助入住手势沿用 `program_id=session_id`、`item_index=0`。净空检测还须取得同一指令和节目的有效读数，距离有限且至少 2 米，起舞时 A 再次校验。
- `program_execution_event` 中，A 的原始回执使用 `ACTION_PROGRESS`（携带 `cmd_id`、`action_status`）或 `CLEARANCE_RESULT`（携带 `cmd_id`）。整场状态由编排器 `module_c` 发布。断线使运行中的整场失败，人工停止或本机急停中止整场，迟到的单项回执不能改写整场结果。软件停止未获 A 确认时标记 `estop_unconfirmed`，不得据此认定本体已停稳。
- 启用主动问候互斥时，编排器在释放节目锁前等待 D 恢复确认。恢复未确认时记录 `dialogue_restore_unconfirmed` 并告警，不发布整场成功。已中止、净空被拦截等结果保留原有原因。

---

## 4. A → Hub 上行消息（Robot to Hub）

### 4.1 `robot.heartbeat`（每 1 秒）
```json
{
  "msg_id": "hb_001",
  "type": "robot.heartbeat",
  "device_id": "a3u-nanhu-01",
  "timestamp": "2026-12-16T12:00:00+08:00",
  "payload": {
    "battery_pct": 86.5,
    "charging": false,
    "estop": false,
    "localization_ok": true,
    "pose": { "x": 1.24, "y": -0.35, "yaw": 0.12, "floor": "1F" },
    "active_mode": "IDLE",
    "current_task_id": null,
    "alerts": []
  }
}
```
- `active_mode` 枚举：`IDLE | NAVIGATING | CHECKIN_GUIDE | ELEVATOR_ESCORT | PROGRAM_PERFORMING | RECHARGING | ESTOP | FAULT`
- `alerts` 元素格式：`{"code": "LOW_BATTERY", "severity": "warn", "message": "电量低于20%，准备自主回充"}`
- `pose.yaw` 单位为弧度（rad）；在仅地图/只读遥测模式（如 `--mode observe` / `--map-tf`）下，`battery_pct`、`charging`、`estop` 与 `pose` 允许为 `null`，由 Hub 安全降级展示（不得手填伪造正常值）。

### 4.2 `cmd.ack`（收到指令即回执）
```json
{
  "msg_id": "ack_001",
  "type": "cmd.ack",
  "device_id": "a3u-nanhu-01",
  "timestamp": "2026-12-16T12:00:01+08:00",
  "payload": {
    "cmd_id": "cmd_12345",
    "accepted": true,
    "reject_reason": null
  }
}
```

### 4.3 `nav.status`（大堂带路状态变化，对齐 `poi_catalog.json`）
开启自动返航且目的地并非 `welcome_origin` 时，目的地 `ARRIVED` 仅表示去程结束。Hub 持有导航锁至原点 `ARRIVED` 或任务 `CANCELLED` / `FAILED`，包括重连补送的终态。

```json
{
  "msg_id": "nav_001",
  "type": "nav.status",
  "device_id": "a3u-nanhu-01",
  "timestamp": "2026-12-16T12:00:15+08:00",
  "payload": {
    "task_id": "task_nav_01",
    "poi_id": "self_checkin",
    "status": "STARTED | AVOIDING_OBSTACLE | CANCELLED | ARRIVED | RETURNING_ORIGIN | FAILED",
    "elapsed_ms": 14200,
    "reason": null
  }
}
```

### 4.4 `safety.clearance_2m_result`（舞蹈前 2 米净空检测结果）
```json
{
  "msg_id": "clr_001",
  "type": "safety.clearance_2m_result",
  "device_id": "a3u-nanhu-01",
  "timestamp": "2026-12-16T12:01:00+08:00",
  "payload": {
    "cmd_id": "cmd_clr_01",
    "program_id": "prog_wedding_01",
    "clearance_ok": true,
    "min_obstacle_m": 2.45,
    "reason": null
  }
}
```

### 4.5 `action.progress`（节目动作 / 播报 / 舞蹈 / 迎宾手势执行回执）
```json
{
  "msg_id": "act_001",
  "type": "action.progress",
  "device_id": "a3u-nanhu-01",
  "timestamp": "2026-12-16T12:01:12+08:00",
  "payload": {
    "cmd_id": "cmd_act_01",
    "program_id": "prog_wedding_01",
    "item_index": 2,
    "status": "STARTED | COMPLETED | FAILED | ABORTED",
    "error": null
  }
}
```

### 4.6 `elevator.status`（挑战 3 物理梯控与楼层限权状态上报）
```json
{
  "msg_id": "elv_001",
  "type": "elevator.status",
  "device_id": "a3u-nanhu-01",
  "timestamp": "2026-12-16T12:05:00+08:00",
  "payload": {
    "task_id": "task_elv_01",
    "target_floor": 12,
    "role": "guest",
    "phase": "WHITELIST_BLOCKED | CALLING_ELEVATOR | ENTERING_CAR | PRESSING_FLOOR | ASKING_BYSTANDER | ARRIVED_FLOOR | EXITING_RETURNING | FAILED",
    "detail": "12F 在客人白名单内，视觉按钮识别成功"
  }
}
```

---

## 5. Hub → A 下行指令（Hub to Robot）

| 指令 `type` | 用途 | 核心 `payload` 字段 |
|---|---|---|
| `hub.pong` | 心跳回执 | `{"server_time": "..."}` |
| `cmd.goto_poi` | 启动 `goto(poi)` 引导状态机 | `{"cmd_id", "task_id", "poi_id", "auto_return_origin": true, "spoken_intro"}` |
| `cmd.cancel_task` | 随时取消当前任务 | `{"cmd_id", "task_id", "reason"}` |
| `cmd.estop` | 云端软急停/紧急中止演出 | `{"cmd_id", "reason"}` |
| `cmd.check_clearance_2m` | 触发周围 2 米净空扫描 | `{"cmd_id", "program_id", "radius_m": 2.0}` |
| `cmd.play_tts` | 本机播报主持词/提示语 | `{"cmd_id", "program_id", "item_index", "text", "lang": "zh", "speed": 1.0}` |
| `cmd.set_expression` | 切换机器人面部表情 | `{"cmd_id", "program_id", "item_index", "expression_id", "duration_sec"}` |
| `cmd.play_action` | 执行礼仪动作/手势 | `{"cmd_id", "program_id", "item_index", "action_id"}` |
| `cmd.play_dance` | 执行舞蹈动作（A 须先验 2m 净空） | `{"cmd_id", "program_id", "item_index", "dance_id", "require_clearance_2m": true}` |
| `cmd.checkin_gesture` | 挑战 2 自助入住指路手势 | `{"cmd_id", "session_id", "state", "gesture_target": "kiosk_screen\|id_reader\|camera\|card_slot\|step_back_privacy\|wave_hands\|apology\|point_front_desk"}` |
| `cmd.sync_floor_whitelist` | 同步客人/员工楼层白名单 | `{"cmd_id", "guest_floors": [1,2,12,13], "staff_floors": [1,2,12,13,18], "updated_at"}` |

店长端一次急停请求至多下发一条 `cmd.estop`。抢占节目锁时同步中止节目，D 恢复主动问候不得阻塞急停发送。`robot_notified=true` 仅表示 A 已明确接受该命令。离线、超时或拒绝均返回 `false`，实际急停状态以 A 本机遥测为准。未确认时保留人工锁，允许重试，收到本机急停再复位的遥测后才恢复派发。缺失或未知的 `estop` 不能解除 P0，必须收到 `estop=false` 且离开 `ESTOP` / `FAULT`。新连接在第一次有效心跳前不接受自动派发。

带路任务以 `task_id` 关联全部 `nav.status`。启用 `auto_return_origin` 时，目的地到达后继续等待 `welcome_origin` 到达或失败、取消回执。`cmd.ack` 只确认指令受理。失联后独立带路等待 A 补送 `CANCELLED`，接待业务另记 `failed` 并通知前台，重连不重派。取消必须等待 A 的终态，不能仅凭发送成功认定已取消。

`POST /api/hub/events/nav-request` 使用 `event_id` 去重。`ok` 表示事件已接收，`dispatched` 表示本次派发已收到肯定 ACK，`reason` 说明未派发的原因，`task_id` 关联执行结果。未配置令牌、无明确带路请求、重复上报或机器人正忙时均不自动派发。D 可识别 11 个点位，`welcome_origin` 和 `charging_station` 仅用于提示，回原点和回充由运维端控制。

### 标准动作与表情枚举建议（A/C 共识）
- `expression_id`：`smile`（微笑）、`welcome`（热情迎宾）、`happy`（开心庆祝）、`apology`（安抚致歉）、`neutral`（默认待机）
- `action_id`：`wave_hands`（挥手）、`bow_welcome`（轻躬身礼）、`hand_heart`（比心）、`point_left` / `point_right` / `point_front`（手势引导）、`photo_pose`（合影比耶/挥手定格）
- `dance_id`：`welcome_dance_01`、`wedding_celebration_01`、`festival_dance_01`
