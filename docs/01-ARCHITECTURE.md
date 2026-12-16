# 01 · 系统总体架构与模块设计

## 1. 设计目标

在“四组并行 + A 模块延后接入 + 公网云端托管 + 真机安全闭环”的约束下，采用 **模块化中枢架构**：
- **源码严格分层**：`contracts/`（唯一协议定义）← `hub/`（跨模块编排中枢）← `modules/module_c_dashboard/`（店长端看板与节目单编排）；
- **运行时单进程合并**：`hub` 与 `module_c_dashboard/backend` 合并为同一 FastAPI + Uvicorn 进程（`127.0.0.1:8080`），共用 `hub_c.sqlite3`，减少进程间 RPC 损耗与部署复杂度；
- **B 模块零入侵**：`modules/module_b_pms` 独立运行于 `127.0.0.1:8082`，仅启动 HTTP `server`（严禁启动 `receiver`）；
- **D 模块轻量契约对齐**：`modules/module_d_dialogue/03_hotel_agent_sdk` 运行于 `127.0.0.1:8765`，保持单一 `AGIBOT_APP_ID` 长连接在线；
- **A 模块主动出站 WSS**：机器人侧作为 WebSocket Client 主动出站连向公网 Nginx `wss://<domain>/ws/robot`，云端无须穿透酒店内网/4G NAT。

---

## 2. 系统拓扑图

```mermaid
flowchart TB
    subgraph Clients["外部端"]
        Mgr["店长 PC / 手机端浏览器"]
        Screen["大堂大屏 / 胸屏 (/screen)"]
        BotA["智元 A3-Ultra 机器人侧 (模块 A)"]
    end

    subgraph Server["公司公网 Linux 服务器"]
        Nginx["Nginx HTTPS / WSS 反代 + 鉴权"]
        subgraph Unified["统一进程: Hub + Module C (127.0.0.1:8080)"]
            Hub["Hub 中枢层<br/>B轮询器 / A WSS网关 / 互斥锁 / 入住状态机 / 白名单同步"]
            ModC["Module C 业务层<br/>看板聚合 / 节目单CRUD与调度 / 告警管理 / /screen SSE"]
            DB[("SQLite: runtime/hub_c.sqlite3")]
            Hub --- DB
            ModC --- DB
        end
        ModB["Module B: Hotel-PMS (127.0.0.1:8082, 禁receiver)"]
        ModD["Module D: LinkSoul SDK (127.0.0.1:8765)"]
    end

    Mgr -->|"HTTPS + WS"| Nginx
    Screen -->|"HTTPS + SSE"| Nginx
    BotA -->|"Outbound WSS + Bearer Token"| Nginx
    Nginx --> Unified
    Nginx -.->|"/pms/ 按需代理"| ModB

    Hub -->|"Pull claim/ack + 只读 occupancy/replenishment"| ModB
    ModD -->|"异步指标上报 + OTA Webhook"| Hub
    Hub -->|"service_completed / 互斥静音"| ModD
```

---

## 3. 端口与服务分配表

| 服务名 | 监听地址（默认） | 公网暴露路径（Nginx） | 职责说明 |
|---|---|---|---|
| **Hub + Module C** | `127.0.0.1:8080` | `/`, `/api/*`, `/ws/*`, `/screen` | 统一后端 + Vue 3 前端静态产物托管 |
| **Module B (PMS)** | `127.0.0.1:8082` | `/pms/`（可选带鉴权反代） | 预订、房态、派单、耗材预测（禁内置 receiver） |
| **Module D (SDK)** | `127.0.0.1:8765` | 仅本机回环（不建议直接公网暴露） | LinkSoul WebSocket + SenseVoice + OTA 钩子 |

---

## 4. 任务互斥锁与优先级调度

为防止“大堂婚宴跳舞期间突然被 PMS 迎宾单打断”或“自助入住引导中被闲时回充抢占”，`hub/mutex_lock.py` 维护全局唯一机器人任务锁，优先级从高到低：

| 优先级 | 任务类别 | 抢占规则 |
|---|---|---|
| **P0 (最高)** | 急停 / 硬件故障 (`ESTOP / FAULT`) | 立即中止一切当前任务并弹窗告警 |
| **P1** | 人工接管 / 店长紧急停止 | 立即中止非安全运动任务并锁定等待复位 |
| **P2** | 加分 P2 · 节目单表演 (`PROGRAM_PERFORMING`) | 演出前校验 A 的 2 米净空；演出期间暂停 B 领单与 D 主动迎宾 |
| **P3** | 挑战 2/3 · 自助入住引导 / 梯控护送 | 原子任务流，未完成/未升人工前不切出 |
| **P4** | 基础任务 2 · 大堂带路 `goto(poi)` | 支持随时取消，到达后自动返航迎宾原点 |
| **P5** | 挑战 1 · PMS `vip_welcome` / `guide_check_in` | 仅在 `IDLE` 时从 B 领取并派发欢迎/引导 |
| **P6 (最低)** | 低电量自动回充 (`RECHARGING`) | 由 A 本机 BMS 触发，若电量低于阈值则拒绝云端新表演/带路指令 |

---

## 5. SQLite 核心表规划（`runtime/hub_c.sqlite3`）

- `events`：全链路标准化事件流水（对应 `contracts/events.schema.json`，支持按时间、类型、模块、结果检索）
- `dialogue_metrics`：来自 D 的多语言对话轮次指标（语种、耗时、需求分类、OTA 触发、是否人工升级）
- `alerts`：前台人工接手告警 & 硬件/BMS 异常告警（含确认状态与处理时间）
- `floor_whitelist`：客人 / 员工允许乘梯楼层白名单及版本同步状态
- `programs`：P2 节目单定义与时间轴 JSON（对应 `contracts/program_timeline.schema.json`）
- `program_runs`：节目单历史执行记录（含定时/手动触发来源、2m 净空结果、耗时与状态）
- `checkin_sessions`：挑战 2 自助入住状态机当前会话与重试次数记录
