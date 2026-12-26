# A 模块 ↔ 云端 Hub 双向 WSS 接入协议（`robot_ws_protocol` v1.0）

> **面向对象**：A 模块（导航定位与运动控制 / 梯控 / BMS / AimDK 动作执行）开发工程师。  
> **连接模型**：机器人端作为 **WebSocket Client** 主动出站连接公网服务器 Nginx 暴露的 WSS 端点，彻底规避机器人跨公网被反向直连和 NAT 穿透难题。

---

## 1. 连接与鉴权规范

- **生产连接 URL**：`wss://<PUBLIC_DOMAIN>/ws/robot?device_id=<ROBOT_DEVICE_ID>`
- **本地/局域网调试 URL**：`ws://127.0.0.1:8080/ws/robot?device_id=a3u-nanhu-01`
- **部署与状态识别**：跨机使用经 Nginx 鉴权的 `wss://`。明文 `ws://` 仅限 `127.0.0.1` 回环或受控转发的本地端。看板通过 `GET /api/health` 的 `mock_robot_enabled` 布尔值识别 Hub 内置模拟器。`true` 表示已配置内置模拟器，在线情况另看 `robot.online` 和心跳。`false` 或字段缺失不能证明连接真机。`robot.alerts` 含 `OBSERVE_ONLY` 时明确标记只读。该接口不授予运动权限。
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
- 节目默认启用主动问候互斥。只有明确配置 `mutex_policy.pause_proactive_dialogue=false` 时跳过 D 静音与恢复。该 HTTP 回调由 Hub 调用，不经过 A 的 WSS。
- Hub 向 D 的 `POST /api/control/proactive-mute` 发送当前节目非空字符串 `program_id`、布尔值 `muted` 及 `reason`。开场发送 `true` 和 `program_performing`，收尾发送 `false` 和 `program_ended`。两次均需 HTTP 2xx 且 JSON 对象同时满足 `ok` 为布尔 `true`、`proactive_muted` 是与该次 `muted` 相同的布尔值、`program_id` 与本次请求的节目 ID 逐字相同。允许额外字段。缺项、`null`、数字或字符串代替布尔值、错属节目和超时均不构成确认。不得用请求值补全回执。
- 启用互斥但没有 D 客户端或未确认静音时，节目失败且不派发节目动作。已尝试静音的请求即便失败也要尝试恢复。急停优先通知 A，收尾等待在途静音结束再恢复，释放节目锁前检查恢复回执。恢复未确认时记录 `dialogue_restore_unconfirmed` 和 `D_RESTORE_UNCONFIRMED` 告警，不发布整场成功。已失败、已中止、净空被拦截等结果保留原有状态和原因。回执只确认主动问候控制，不证明扬声器静音或真实播报。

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
- 共享站 `/hotel` 的 Hub 启动时先建立 P0 只读保护，再启动业务轮询。此保护不表示设备在线或已触发物理急停。离线、未知状态、只读告警以及未确认停稳时保持保护。只在已鉴权设备的心跳明确报告 `IDLE`、无在途任务、`estop=false`、`charging=false`、有效定位、正常电量且没有告警时解除启动保护。后续急停和人工接管仍独立处理，云端重启不向 A 发动作。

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
| `cmd.goto_poi` | 启动 `goto(poi)` 引导状态机 | `{"cmd_id", "task_id", "poi_id", "auto_return_origin": true, "spoken_intro", "lang": "zh\|en\|ja\|ko", "arrival_spoken"}`（`lang` 与 `arrival_spoken` 可选） |
| `cmd.cancel_task` | 随时取消当前任务 | `{"cmd_id", "task_id", "reason", "return_origin": false, "lang": "zh\|en\|ja\|ko"}`（`return_origin=true` 表示停稳播报后自动返航迎宾原点，`false` 仅原地停稳不返航；`return_origin`/`lang` 可选） |
| `cmd.estop` | 云端软急停/紧急中止演出 | `{"cmd_id", "reason"}` |
| `cmd.clear_estop` | 现场确认安全后解除软件安全锁定（须 HDU 硬件急停未按下） | `{"cmd_id", "reason"}` |
| `cmd.check_clearance_2m` | 触发周围 2 米净空扫描 | `{"cmd_id", "program_id", "radius_m": 2.0}` |
| `cmd.play_tts` | 本机播报主持词/提示语 | `{"cmd_id", "program_id", "item_index", "text", "lang": "zh", "speed": 1.0}` |
| `cmd.set_expression` | 切换机器人面部表情 | `{"cmd_id", "program_id", "item_index", "expression_id", "duration_sec"}` |
| `cmd.play_action` | 执行礼仪动作/手势 | `{"cmd_id", "program_id", "item_index", "action_id"}` |
| `cmd.play_dance` | 执行舞蹈动作（A 须先验 2m 净空，真机仅支持遥控器硬件急停，须现场监护） | `{"cmd_id", "program_id", "item_index", "dance_id", "require_clearance_2m": true}` |
| `cmd.checkin_gesture` | 挑战 2 自助入住指路手势（Hub 等待超时放宽至 `25.0s` 以覆盖真机 `PlayMotion` 时长） | `{"cmd_id", "session_id", "state", "gesture_target": "kiosk_screen\|id_reader\|camera\|card_slot\|step_back_privacy\|wave_hands\|apology\|point_front_desk"}` |
| `cmd.sync_floor_whitelist` | 同步客人/员工楼层白名单 | `{"cmd_id", "guest_floors": [1,2,12,13], "staff_floors": [1,2,12,13,18], "updated_at"}` |
| `cmd.display_head_screen` | 驱动 A3-Ultra 头部曲面屏播放预渲染视频（零运动、不占动作槽位，`observe`/`live` 均可受理） | `{"cmd_id", "asset_id", "repeat": -1\|1, "duration_sec": 0, "priority": 100}`。经 HDU AimRT MQTT `/aimmaster/face/play`（`aimdk.protocol.HFAEmoction`）播发 21 个标准 `asset_id`：`hotel_expr_{neutral,smile,welcome,happy,love,celebrate,wink,guiding,listening,farewell,apology}`、`hotel_photo_countdown_321`、`hotel_ota_qr_{zh,en,ja,ko}`、`hotel_banner_{welcome,wedding,gala,festival,clearance_warn}` |
| `cmd.check_floor_access` | 触发 A 本机楼层白名单验权测试（零物理运动，严禁物理进梯） | `{"cmd_id", "task_id", "role": "guest\|staff", "target_floor": 18}`。`observe`/`live` 均可受理：授权楼层上报 `elevator.status(phase="ARRIVED_FLOOR")`；越权上报 `elevator.status(phase="WHITELIST_BLOCKED", detail="该楼层未授权，请联系前台。")`，并在 `live` 空闲无抑制时播报拒绝提示音 |

店长端一次急停请求至多下发一条 `cmd.estop`。抢占节目锁时同步中止节目，D 恢复主动问候不得阻塞急停发送。`robot_notified=true` 仅表示 A 已明确接受该命令。离线、超时或拒绝均返回 `false`，实际急停状态以 A 本机遥测为准。未确认时保留人工锁，允许重试，收到本机急停再复位的遥测后才恢复派发。缺失或未知的 `estop` 不能解除 P0，必须收到 `estop=false` 且离开 `ESTOP` / `FAULT`。新连接在第一次有效心跳前不接受自动派发。

管理员在现场确认安全后可通过 `POST /api/robot/unlock` 触发解锁，Hub 向在线机器人发送 `cmd.clear_estop`。A 端调用 HDU 桥接 `POST /api/v1/estop/clear`；若硬件急停按钮仍按下（`HARDWARE_ESTOP_ACTIVE`）或遥测未知（`TELEMETRY_UNAVAILABLE`）或通道忙（`CHANNEL_BUSY`），A 端直接拒绝。确认解锁成功后，A 端清除本机锁存与 `stop_unconfirmed`、重建租约并在下次心跳恢复上报 `IDLE`，Hub 同步释放 `manual_estop`/`estop_fault` 锁。

带路任务以 `task_id` 关联全部 `nav.status`。启用 `auto_return_origin` 时，目的地到达后继续等待 `welcome_origin` 到达或失败、取消回执。`cmd.ack` 只确认指令受理。失联后独立带路等待 A 补送 `CANCELLED`，接待业务另记 `failed` 并通知前台，重连不重派。取消必须等待 A 的终态，不能仅凭发送成功认定已取消。

`POST /api/hub/events/nav-request` 使用 `event_id` 去重。`ok` 表示事件已接收，`dispatched` 表示本次派发已收到肯定 ACK，`reason` 说明未派发的原因，`task_id` 关联执行结果。未配置令牌、无明确带路请求、重复上报或机器人正忙时均不自动派发。D 可识别 9 个逻辑点位（其中 `luggage` 与 `front_desk`、`restaurant` 与 `elevator` 合法共位，物理标定 7 点）；其中 7 个对客点位可发起带路，`welcome_origin` 仅允许在二轮确认后携带 `origin_return_confirmed=true` 申请返航（`auto_return_origin=false`），`charging_station` 仍仅限运维端控制。

`POST /api/hub/events/nav-cancel` 供 D 上报语音中途取消意图，复用 `X-Hub-Token` 共享令牌鉴权、10 秒时间窗校验与 `event_id` 去重。`payload.action` 取值：`cancel_and_return`（取消并停稳播报后自动返航迎宾原点，下发 `cmd.cancel_task(return_origin=true)`）或 `stop_hold`（仅原地停稳，不自动返航，下发 `cmd.cancel_task(return_origin=false)`）。无在途带路任务时安全返回 `200 {"ok": true, "cancelled": false, "reason": "no_active_nav"}`。

节目单执行 `cmd.set_expression` 时，若 A 返回硬件无表情服务或未映射错误码（`RESOURCE_UNMAPPED` / `SERVICE_UNAVAILABLE` / `ROS_RPC_UNAVAILABLE` / `ACTION_STATUS_UNAVAILABLE` / `EXPRESSION_UNAVAILABLE`），Hub `program_runner` 优雅降级为推送 `/hotel/screen` `SHOW_EVENT_BANNER`（携带 `expression_id`）展示动态表情并继续后续节目节点，不再中断整场演出；其余故障（`BUSY`、`FAILED`、`ABORTED`、超时、断线、回执不匹配）仍严格 fail-closed。

### 标准动作与表情枚举建议（A/C 共识）
- `expression_id`（11 种）：`smile`（微笑）、`welcome`（热情迎宾）、`happy`（开心庆祝）、`apology`（安抚致歉）、`neutral`（默认待机）、`love`（比心/喜爱）、`celebrate`（庆典欢呼）、`wink`（俏皮眨眼）、`guiding`（引导指路）、`listening`（倾听专注）、`farewell`（礼貌送别）
- `action_id`（11 种）：`wave_hands`（挥手）、`bow_welcome`（轻躬身礼）、`hand_heart`（比心）、`point_left` / `point_right` / `point_front`（手势引导）、`photo_pose`（合影比耶/挥手定格）、`greet_wave`（`MotionCommandService` 见面招手）、`taiji_pose`（`MotionCommandService` 打太极拳）、`shrug_apology`（`MotionCommandService` 摊手）、`look_around`（`MotionCommandService` 观望）
- `dance_id`（5 种）：`simple_action_dance`（`灵创-简单动作`，14.6s）、`solo_dance_01`（`灵创-duwu`，20.5s）、`wedding_celebration_01`（`babyshark6_finetune`，27.6s）、`festival_dance_01`（`灵创-太极`，40.5s）、`welcome_dance_01`（`放克派对`，45.7s）

## 6. 本机真机观测摘要（M8.22）

`hotelctl observe --dashboard` 只运行一次短时观测。它与业务 WebSocket 和 `/api/health` 隔离，不产生 `robot.heartbeat`，不登记在线机器人，不参加任务、重连、白名单或急停状态机。C 的临时回环入口通过一次性票据打开页面，仅提供经 Bearer 鉴权的 `GET /api/observation`。任何 HTTP 请求均不能触发设备采集、续期或下行命令。结束后仅可回看脱敏历史。

| 字段 | 语义 |
|---|---|
| `source`、`phase` | 固定 `hdu_readonly`。`waiting` 等待首帧，`collecting` 正在接收本轮增量，`ended` 窗口已结束，`failed` 中断或未通过校验。连续 1500 ms 无新帧后停止显示采集中，终态不可逆。浏览器另行识别断线，不能用重复查询延长时效。 |
| `updated_at`、`age_ms` | 本机最近一次接收有效选样的带时区时间、距该次接收的单调时钟毫秒数，无样本均为 `null`。仅描述本次接收，不能据此宣称设备当前在线。 |
| `report.before`、`report.after` | 前后各一次 `passive_running` 与 `alerts` 数量，未知或未采到不能显示为零，不能作为持续运控状态。 |
| `report.samples`、`report.capture_complete`、`report.issues` | 0 至 20 对双路新消息。仅校验完整窗口和收尾回执后可标为完整。低电、矛盾、置位和收尾异常需保留。完整性与安全性分别判断。 |
| `report.slots` | 两个数组下标 `index`，电量 `charge_pct` 和电流 `current_ma` 为本窗口最小最大值或 `null`。`current_samples` 只计可读的非零电流。`plug_samples`、`charging_samples` 分别计充电器已接及连接、充电状态与正电流一致的次数。`direction` 为 `unknown`、`charging` 或 `discharging`，仅完整 20 对可判方向，不推断实体位置。 |
| `report.tf` | `base_link`、`pelvis_link` 分列相对 `map` 的 `valid` 次数与 `age_ms` 范围或 `null`。校验父子坐标系、时间严格递增、来源年龄 0–500 ms、有限平面值和单位四元数。缺失或无效不计数，不更换坐标系，不代表同图、静止或导航已签收。 |
| `report.estop_observed`、`report.alarm_or_reason_observed`、电池 `abnormal_observed` | 仅 `true` 或 `null`。`estop_clear_confirmed`、`motion_authorized`、`field_accepted` 恒为 `false`。 |

只传选样及脱敏统计。原始报文、设备或地图标识、坐标与轨迹不得出机。SSH 失败、来源变化、缺帧、回执不符均不得沿用为新窗口。浏览器和报告只读 Hub 的白名单摘要，不包含机密或持久化访问票据。
