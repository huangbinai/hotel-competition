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

> **关键运维提醒**：联调时 B 务必只运行 `server`，**禁止启动内置 `receiver`**，避免抢走 `reception` 任务。

---

## 3. 给 D 模块队友（LinkSoul 对话与知识库）— M2 轻量对齐清单

D 现有交付包非常完善，M2 仅需做 4 项轻量契约对齐（不改核心 RAG/LinkSoul 结构）：

1. **实时指标推送**：[metrics_logger.py](../modules/module_d_dialogue/03_hotel_agent_sdk/metrics_logger.py) 在保留本地 `dialogue_metrics.jsonl` 的同时，异步非阻塞 POST 上报至 `DIALOGUE_METRICS_PUSH_URL`（默认 `http://127.0.0.1:8080/api/hub/events/dialogue`），统一同时填充 `wakeup_to_first_audio_ms` 与 `total_elapsed_ms`。
2. **POI 规则补齐 11 个点位**：补全 `restaurant`（全日餐厅）、`charging_station`（充电桩）与 `meeting_stairs`（二楼会议区指引口）的识别规则，并在识别到带路意图时向 Hub 上报带路请求事件。
3. **OTA 大屏联动**：在 `.env` 配置 `OTA_SCREEN_WEBHOOK_URL=http://127.0.0.1:8080/api/hub/events/ota-screen`，由 C 的 `/screen` 统一展示四语 OTA 二维码与活动主持画面。
4. **互斥静音 & 状态机话术触发**：接收 Hub 在演出期间下发的“暂停主动迎宾”状态位；以及接收 Hub 在挑战 2 状态变更时触发的分步语音/OTA 完成播报（复用 D 已有的 `POST /api/event/service_completed` 并扩展状态机播报接口）。

---

## 4. C 模块（店长端看板 + 节目单 + 大屏）对内/对外接口总览

- **看板 & 运维 REST API**：`/api/dashboard/summary`、`/api/events`、`/api/alerts`、`/api/whitelist/floors`、`/api/programs/*`、`/api/checkin/*`、`/api/auth/login`
- **实时推送**：`/ws/dashboard`（看板实时指标/告警推送）、`/api/screen/stream`（`/screen` 大堂大屏 SSE 实时指令流）
- **Hub 内部接收口**：`/api/hub/events/dialogue`、`/api/hub/events/ota-screen`、`/ws/robot`
