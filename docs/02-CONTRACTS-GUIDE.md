# 02 · A / B / C / D 模块接口指南

项目由一人维护。按 [contracts/](../contracts/) 核对四个模块之间的数据和状态，当前运行边界见[部署清单](09-CLOUD-AND-AI.md)。

---

## 1. A 模块（导航定位、运控、梯控、AimDK 动作）

1. **接入协议全文**：请直接阅读 [contracts/robot_ws_protocol.md](../contracts/robot_ws_protocol.md) 与 [modules/module_a_nav/README.md](../modules/module_a_nav/README.md)。
2. **点位必须严格一致**：建图与 `goto(poi)` 必须使用 [contracts/poi_catalog.json](../contracts/poi_catalog.json) 中的 11 个标准 `poi_id`：
   - `welcome_origin`, `front_desk`, `self_checkin`, `elevator`, `restroom`, `luggage`, `lobby_bar`, `restaurant`, `ballroom`, `meeting_stairs`, `charging_station`。
3. **本机安全闭环要求**：
   - **5s WSS 心跳看门狗**：云端断连超过 5 秒，本机安全中止远程动作/舞蹈。
   - **2 米净空本机校验**：收到 `cmd.check_clearance_2m` 或 `cmd.play_dance` 时必须先用本机传感器验净空。
   - **楼层限权本机校验**：缓存 Hub 下发的 `cmd.sync_floor_whitelist` 规则，乘梯选层前本机强拦截非授权楼层。

---

## 2. B 模块（Hotel-PMS）— 零入侵对接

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

## 3. D 模块（LinkSoul 对话与知识库）

M8.36 正式入口仅注册 `asr2llm`。平台给出最终文本，D 使用本地纠错词表后路由。有效请求先发 `on_interrupt`，再返回文本增量、条目结束和回复结束。空输入不回应并清除待确认带路。D 不回传二次 ASR 结果或语音。D 的 `trigger_type=asr2llm` 对应文本轮次，独立声学记录另按[首音契约](../contracts/dashboard_audio.md)处理。跨机通道验收前关闭以下上报和申请地址。

1. [metrics_logger.py](../modules/module_d_dialogue/03_hotel_agent_sdk/metrics_logger.py) 只将脱敏元数据写入本地 JSONL 并异步上报到 `DIALOGUE_METRICS_PUSH_URL`。未测得的首音耗时留空，`total_elapsed_ms` 单独记录。看板缺少实测样本时显示 `--`。
2. D 可识别 11 个点位。问路只记录提示。明确请求去单一对客点位时，D 才向 `HUB_NAV_REQUEST_URL` 提交 `dispatch_requested=true`。D 和 Hub 必须设置相同的非空 `HUB_INGEST_TOKEN`，两端时钟偏差与排队耗时合计应控制在 10 秒内。Hub 仅在机器人空闲时派发，按 `event_id` 去重。回原点和充电由运维端控制。
   - 一句话带路须有当前轮次，原句与纠错后的独立指令均指向同一对客点位。D 会在模型提示中给出同语种、同点位的固定申请话术。模型须正常结束，SDK 文本回调须完整成功，清理后的正文字句须匹配。中文前台话术为“我会尝试申请带您去前台，请等候确认。”中英点位名使用目录中的对应名称，日、韩取该语种首个地点别名。缺少名称时只提示。混语指令、夹杂自报姓名等前缀、泛化应答、拒绝、附带其他正文或输出中断均不申请。见[四语复测](archive/15-DIALOGUE-REHEARSAL.md)。
   - `resolved` 表示本轮回复完成。明确拒绝可以是一次完整答复，仍然不能派单。等待语、模型思考、引用、OTA 附言、失败兜底与中断片段不能拼成成功正文。`dispatch_requested=true` 只表示向 Hub 申请。
   - 中文复合带路首轮仅提示，例如“洗手间在哪？能带我过去吗？”。D 提示后 20 秒内，同一会话紧邻的下一轮须明确说“确认去洗手间”。D 仅用该轮独立的事件 ID 申请一次。省略地点、改口、过期、取消、空识别、静音或会话变化均不沿用先前提示。
   - 提示仅保存在 D 进程内。`agent_id` 可能由多位来宾共用，不能证明说话人身份。现场仍需核验声学串扰和身份隔离。`STARTED` 表示申请，受理和到达须分别检查 A 的回执和导航事件。
3. `OTA_SCREEN_WEBHOOK_URL` 只控制评价提示和待机切换。C 的 `/screen` 使用内置四语文案，节目字幕由编排器管理。评价入口未经确认时只引导离店后在原预订平台评价。酒店信息页不能代替订单评价页。
4. 演出默认暂停主动问候，收尾时再恢复。按[节目回执约定](../contracts/robot_ws_protocol.md)，D 的 `POST /api/control/proactive-mute` 须返回 HTTP 2xx、布尔 `ok=true`、与请求 `muted` 对应的布尔 `proactive_muted` 和原样 `program_id`。只回 `ok`、状态缺失、节目编号不符都不能确认。静音失败不派发动作，恢复失败检查 `D_RESTORE_UNCONFIRMED`。检查 `run.status` 和 `run.error`，启动接口的 `ok` 只表示返回了运行记录。入住状态变化走本机状态机和服务完成钩子。

---

## 4. C 模块的店长看板、速查、节目单和可选活动展示

- **看板 & 运维 REST API**：`/api/dashboard/summary`、`/api/events`、`/api/alerts`、`/api/whitelist/floors`、`/api/programs/*`、`/api/checkin/*`、`/api/auth/login`
- `GET /api/dashboard/content` 只对已登录店长返回当前中文资料。房态时效、迎宾任务、带路各阶段及速查字段见[看板契约](../contracts/dashboard_access.md)。沙箱的 `is_vip` 仅用于模拟指定迎宾，不能推断会员等级。
- **实时推送**采用 `/ws/dashboard` 传递看板指标和告警，`/api/screen/stream` 为可选活动展示提供 SSE。
- **Hub 内部接收口**包含 `/api/hub/events/dialogue`、`/api/hub/events/nav-request`、`/api/hub/events/ota-screen` 和 `/ws/robot`。
