# 02 · A / B / C / D 跨组联调协议指南

本指南基于 [contracts/](../contracts/) 中的正式 Schema 编写，用于 A/B/C/D 四位开发者快速对齐接口。

---

## 1. 给 A 模块队友（导航定位、运控、梯控、AimDK 动作）

1. **接入协议全文**：请直接阅读 [contracts/robot_ws_protocol.md](../contracts/robot_ws_protocol.md) 与 [modules/module_a_nav/README.md](../modules/module_a_nav/README.md)。
2. **点位必须严格一致**：建图与 `goto(poi)` 必须使用 [contracts/poi_catalog.json](../contracts/poi_catalog.json) 中的 11 个标准 `poi_id`：
   - `welcome_origin`, `front_desk`, `self_checkin`, `elevator`, `restroom`, `luggage`, `lobby_bar`, `restaurant`, `ballroom`, `meeting_stairs`, `charging_station`。
3. **本机安全闭环要求**：
   - **5s WSS 心跳看门狗**：云端断连超过 5 秒，本机安全中止远程动作/舞蹈。
   - **2 米净空本机校验**：收到 `cmd.check_clearance_2m` 或 `cmd.play_dance` 时必须先用本机传感器验净空。
   - **楼层限权本机校验**：缓存 Hub 下发的 `cmd.sync_floor_whitelist` 规则，乘梯选层前本机强拦截非授权楼层。

---

## 2. 给 B 模块队友（Hotel-PMS）— 零入侵对接

B 模块源码保持 **零修改**，由 `hub` 主动对接 B 暴露的现有 HTTP 接口（`http://127.0.0.1:8082`）：

| 用途 | 调用 B 的接口 | 频率 / 说明 |
|---|---|---|
| 健康探活 | `GET /health` | 每 10 秒一次 |
| 看板房态/入住摘要 | `GET /api/occupancy` | 每 10 秒只读拉取一次 |
| 看板耗材缺货预警 | `GET /api/replenishment` | 每 10 秒只读拉取一次 |
| 领取机器人接待任务 | `POST /api/tasks/claim` (`{"target":"reception"}`) | 每 2 秒轮询一次（仅在机器人空闲且未演出时领取） |
| 15 秒内接单回执 | `POST /api/tasks/{task_id}/ack` (`{"claim_token","success":true}`) | 领取后立即发送回执 |
| 脱敏订单查询 | `GET /api/orders/{order_id}` | 仅取脱敏姓氏（如 `张**`）与 VIP 标识 |

`acknowledged` 表示 Hub 已接单。`vip_welcome` 播报脱敏欢迎语后引导至前台，`guide_check_in` 引导至自助机。缺少可用称呼时 VIP 统一称“贵宾”。Hub 核对播报完成、导航受理、目的地到达和返航到达，再以同一 `pms_<pms_task_id>` 记录 `completed`。执行失败或 A 失联时记录 `failed` 并提醒前台接手，抢占取消记录 `cancelled`。看板按业务单计一次。

> **关键运维提醒**：联调时 B 务必只运行 `server`，**禁止启动内置 `receiver`**，避免抢走 `reception` 任务。

---

## 3. 给 D 模块队友（LinkSoul 对话与知识库）— M2 轻量对齐清单

1. [metrics_logger.py](../modules/module_d_dialogue/03_hotel_agent_sdk/metrics_logger.py) 只将脱敏元数据写入本地 JSONL 并异步上报到 `DIALOGUE_METRICS_PUSH_URL`。未测得的首音耗时留空，`total_elapsed_ms` 单独记录。看板缺少实测样本时显示 `--`。
2. D 可识别 11 个点位。问路只记录提示。明确请求去单一对客点位时，D 才向 `HUB_NAV_REQUEST_URL` 提交 `dispatch_requested=true`。D 和 Hub 必须设置相同的非空 `HUB_INGEST_TOKEN`，两端时钟偏差与排队耗时合计应控制在 10 秒内。Hub 仅在机器人空闲时派发，按 `event_id` 去重。回原点和充电由运维端控制。
3. `OTA_SCREEN_WEBHOOK_URL` 只控制二维码和待机切换。C 的 `/screen` 使用内置四语文案，节目字幕由编排器管理。
4. 演出前后确认 D 暂停及恢复主动问候。入住状态变化则走本机状态机和服务完成钩子。恢复失败时检查 `D_RESTORE_UNCONFIRMED` 告警。

---

## 4. C 模块（店长端看板 + 节目单 + 大屏）对内/对外接口总览

- **看板 & 运维 REST API**：`/api/dashboard/summary`、`/api/events`、`/api/alerts`、`/api/whitelist/floors`、`/api/programs/*`、`/api/checkin/*`、`/api/auth/login`
- **实时推送**：`/ws/dashboard`（看板实时指标/告警推送）、`/api/screen/stream`（`/screen` 大堂大屏 SSE 实时指令流）
- **Hub 内部接收口**包含 `/api/hub/events/dialogue`、`/api/hub/events/nav-request`、`/api/hub/events/ota-screen` 和 `/ws/robot`。
