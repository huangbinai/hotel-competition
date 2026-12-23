# 01 · 系统总体架构与模块设计

## 1. 设计目标

由同一位开发者维护整个系统。Hub 与 C 构成模块化单体，单一 FastAPI 进程提供管理端。保留独立 PMS、语音实例与本机安全控制，避免把业务升级、音频依赖和运动控制绑定在一起。开发、测试、资料发布统一通过 `hotelctl.cmd`。历史分工不再适用。

- **酒店内容**由 C 管理独立的 `runtime/hotel_content.sqlite3`，供管理端查询与本地版本回退。D 侧使用全量汇编知识 [`config/hotel_knowledge_full.md`](../modules/module_d_dialogue/03_hotel_agent_sdk/config/hotel_knowledge_full.md)（纯云端 CAG `inline_context` 前缀缓存）。C 的启用或回退不会自动改写 D 知识文件。无额外常驻服务。房态、派发和楼层授权各沿用原有数据源。详见[资料维护](20-HOTEL-CONTENT.md)。
- **源码严格分层**：`contracts/`（唯一协议定义）← `hub/`（跨模块编排中枢）← `modules/module_c_dashboard/`（店长端看板与节目单编排）；
- **运行时单进程合并**：`hub` 与 `module_c_dashboard/backend` 合并为同一 FastAPI + Uvicorn 进程（`127.0.0.1:8080`），共用 `hub_c.sqlite3`，减少进程间 RPC 损耗与部署复杂度；
- **B 模块零入侵**：`modules/module_b_pms` 独立运行于 `127.0.0.1:8082`，仅启动 HTTP `server`（严禁启动 `receiver`）；
- **D 独立运行于本机 Windows**。`hotelctl.cmd local-d` 管理独立 `.venv` 中的比赛应用，维持全网唯一 SDK 连接，`127.0.0.1:8765` 仅供本机控制和 OTA，经双向 SSH 隧道按需联动云端 Hub。正式语音链路采用 `audio2llm` + 火山 2.0 SAUC 一句话识别 + 专名纠错 + 纯云端 CAG（火山方舟 HTTPS）。详见[本机模块 D 配置](09-CLOUD-AND-AI.md)与[平台验收](22-PLATFORM-ASR.md)。
- **A 模块主动出站 WSS**。共享站路径为 `wss://<domain>/hotel/ws/robot`。机器人侧主动连接，云端无须穿透酒店内网或 4G NAT。

---

## 2. 系统拓扑图

```mermaid
flowchart TB
    subgraph Clients["外部端"]
        Mgr["店长 PC / 手机端浏览器"]
        Screen["可选活动展示端 (/screen)"]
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
            ModC --- Content[("酒店资料版本库 · 只读查询")]
        end
        ModB["Module B: Hotel-PMS (127.0.0.1:8082, 禁receiver)"]
    end
    LS["灵心平台 · 原始音频 / 多语言 TTS"]
    BotA -->|"语音"| LS
    LS -->|"audio2llm 原始音频"| ModD
    ModD -->|"流式文本与结束信号"| LS
    LS -->|"扬声器播报"| BotA
    subgraph Voice["本机 Windows 独立 .venv · 纯云端 CAG"]
        ModD["D · 专名纠错、快速路由与回复"]
        KB["全量知识 hotel_knowledge_full.md (inline_context)"]
        ModD --- KB
        ModD -->|"WSS"| VolcASR["火山 2.0 SAUC 识别"]
        ModD -->|"HTTPS 前缀缓存"| ArkLLM["火山方舟 deepseek-v4-1-flash"]
    end

    Mgr -->|"HTTPS + WS"| Nginx
    Screen -->|"HTTPS + SSE"| Nginx
    BotA -->|"Outbound WSS + Bearer Token"| Nginx
    Nginx --> Unified
    ModC -->|"PMS 前台经 Hub 转发"| Hub

    Hub -->|"Pull claim/ack + 只读 occupancy/replenishment"| ModB
    ModD -.->|"SSH 正向隧道 18080→8080 · 指标/带路/OTA"| Hub
    Hub -.->|"SSH 反向隧道 18765→8765 · 演出静音"| ModD
```

---

## 3. 端口与服务分配表

| 服务名 | 监听地址（默认） | 公网暴露路径（Nginx） | 职责说明 |
|---|---|---|---|
| **Hub + Module C** | `127.0.0.1:8080` | `/hotel/` 下的前端、管理 API、WSS、可选 `/hotel/screen` | 统一后端与 Vue 3 前端静态产物托管 |
| **Module B (PMS)** | `127.0.0.1:8082` | `/hotel/pms/` 经 C 和 Hub 转发 | 预订、房态、派单、耗材预测，禁内置 receiver |
| **Module D (SDK)** | 本机 Windows 的 `127.0.0.1:8765` | 不公开（反向隧道 `18765→8765`） | OTA 与控制钩子。SDK 出站连接灵心 |

表中为共享站路径。前缀由项目代理剥离一次。本机仿真使用根路径。现网仍以 [M8.32 发布记录](archive/13-HOTEL-RELEASE.md)为准，新增资料库只在本地启用。D 和 Hub 分属不同主机，回环地址不能跨机直连。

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
