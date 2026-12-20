# 嘉兴南湖雷迪森酒店机器人赛题 — AI 协作与工程总规范 (`AGENTS.md`)

> 本文件为 `hotel-competition` 独立仓库的最高工程规范。**所有 AI 编程助手与人类工程师在修改任何代码前必须先通读本文件及相关契约。**

## 当前比赛语音路线 · M8.31 起优先遵循

**正式入口为公司组织下独立比赛应用和 SDK 模板的「嘉兴雷迪森酒店SDK_新」`AI_AGENT_4d183159`。** 负责人已确认平台配置为 A3 Ultra、`audio2llm` 原始音频输入与文本输出、小天 1x、Agent 调用、识别信息传入 Agent、主动迎宾和动作联动关闭、空间任务留空、关联酒店知识库。计划直接绑定测试 A3-Ultra，设备绑定和端到端验收单独记录。

- 酒店 D 在 4090 使用独立目录、独立 `.venv`、独立 `.env` 和 `hotel-dialogue-d.service`。仅为新应用注册 `audio2llm` 一种被动回调。每个应用全网单实例。禁止改造、重启、切换、接管或影响原有 `a3u-linksoul.service` 和 `a3u-rag`，禁止共用其凭据、环境、代码目录、数据集和运行锁。
- 只通过 4090 回环 HTTP 复用现有 Ollama、RAGFlow、Rerank。RAGFlow 酒店专库待独立创建、授权和核对，严禁默认选用公司其他库。灵心已关联的酒店库与本地 RAGFlow 专库分开核实。
- 吊装阶段保持 `HOTEL_SKILL_ISOLATION=true`，禁止语音直接触发 SDK 动作。保留 A 本机安全闭环。仅负责人在私有 `.env` 手工填写凭据，禁止将真实值写入文档、代码、样例、日志或 Git。不得改动队友原始交付手册。
- [当前部署清单](docs/09-CLOUD-AND-AI.md)与[任务板](docs/04-TASK-BOARD.md)优先于历史合并、交接、旧智能体、同机启动及多回调方案。未获明确授权仅做本地离线工作。

---

## 1. 项目定位与单一事实来源（Single Source of Truth）

本项目服务于 **元笙具身智能部署态应用挑战赛 · 南湖赛区赛题 3（嘉兴南湖雷迪森酒店 · 智元远征 A3-Ultra）**，整合四个并行团队模块：
- **A（`modules/module_a_nav/`）**：导航定位与运动控制（建图、11点位 `goto(poi)`、避障、2m 净空检测、BMS/急停、梯控与楼层限权、演出动作/舞蹈）。
- **B（`modules/module_b_pms/`）**：酒店业务系统适配（Hotel-PMS，预订/房态、任务派发、耗材预测补货）。
- **C（`modules/module_c_dashboard/`）+ Hub（`hub/`）**：统一联调中枢 + 店长端服务看板（挑战 4）+ 节目单时间轴编排（加分 P2）+ `/screen` 大堂大屏。
- **D（`modules/module_d_dialogue/`）**：对话交互与知识库（LinkSoul AgentSDK、中英日韩四语 ASR/RAG、OTA 评价引导）。

**规范与契约索引：**
- [01-ARCHITECTURE.md](docs/01-ARCHITECTURE.md)：模块化中枢架构、分层依赖、端口、互斥锁与数据库规划
- [02-CONTRACTS-GUIDE.md](docs/02-CONTRACTS-GUIDE.md)：A/B/C/D 跨组联调接口说明
- [03-DEPLOYMENT-AND-OPS.md](docs/03-DEPLOYMENT-AND-OPS.md)：公网 Linux + Nginx HTTPS/WSS 主部署 & 现场局域网兜底 SOP
- [04-TASK-BOARD.md](docs/04-TASK-BOARD.md) 记录各阶段里程碑与验收标准，以顶部当前执行范围为准。
- [contracts/](contracts/)：全部结构化跨模块协议（唯一事实来源）
- [团队任务分工方案.pdf](docs/reference/团队任务分工方案.pdf)：原始赛题分工方案（只读）

---

## 2. 硬性红线（Non-Negotiable Rules）

### 2.1 只读保护区与零入侵约束
1. **禁止修改 `docs/reference/` 下任何文件**。
2. **严禁直接修改 `modules/module_b_pms/` 的核心业务源码**：B 模块保持独立零入侵运行，以便 B 队友后续更新直接覆盖同步；所有与 B 的集成（`claim`/`ack` 轮询、`occupancy`/`replenishment` 只读聚合）必须在 `hub/` 中完成。
3. **D 模块仅限轻量契约对齐**。保留 `modules/module_d_dialogue/03_hotel_agent_sdk/` 的音频处理、酒店业务和知识库结构。按任务板允许调整正式回调注册、技能隔离与独立部署材料，保留异步上报、POI、OTA 和互斥静音保护。

### 2.2 机器人安全与合规底线
1. **硬件保修红线**：严禁编写任何修改 A3-Ultra HDU/MDU/ADU 系统配置、或向 MDU 部署二开程序的脚本；A 队友代码运行在合规开发机/外部计算节点或官方授权接口侧。
2. **安全闭环必须在 A 本机**：2 米净空检测、动态避障、急停保护与楼层限权拦截 **100% 在 A 本机闭环**；A 与云端 Hub 的 WSS 连接若心跳超时（默认 5s），A 本机必须自动安全中止运动与舞蹈。
3. **酒店业务与脱敏红线**：机器人不代收银、不代实名核验/发卡、不编造实时房价/Wi-Fi/室内泳池；跨模块事件、日志、看板展示与语音播报严禁出现客人完整姓名、手机号、身份证号或未脱敏敏感信息（仅允许脱敏称呼，如“陈先生”）。

### 2.3 代码分层与架构铁律
严格执行以下单向依赖：
```text
modules/module_c_dashboard/backend/ ──▶ hub/ ──▶ contracts/
```
- **运行时单进程合并，源码严格分离**：生产启动时由统一 FastAPI 应用同时挂载 `hub` 与 `module_c` 路由和后台任务；但源码职责不得混杂：
  - `contracts/`：纯 JSON Schema 与协议文档，**唯一事实来源**。
  - `hub/`：只管跨模块协议适配、事件总线、任务互斥锁、B 轮询桥接、A WSS 网关、挑战 2 状态机、白名单下发；**严禁**写前端页面拼装或统计图表 SQL 细节。
  - `modules/module_c_dashboard/backend/`：只管看板聚合查询、P2 节目单 CRUD/定时调度、告警确认、鉴权与静态资源托管；**严禁**绕过 `hub` 直接私连 B/D/A。

### 2.4 公网安全、进程唯一性与机密隔离
1. **B / C+Hub / D 一律绑定 `127.0.0.1`**：统一经 Nginx HTTPS/WSS + 鉴权对外提供服务；严禁无鉴权直接对公网暴露 `0.0.0.0`。
2. **B 启动禁 `receiver`**：生产与联调环境启动 `module_b_pms` 时**严禁启动内置 `receiver`**，否则会与 `hub` 抢单。
3. **D 进程唯一性**：同一 `AGIBOT_APP_ID` 全网仅允许 **1 个** `hotel_agent_sdk` 进程连接 LinkSoul。
4. **严禁提交机密与运行时数据**：`.env`、SQLite 数据库、`frontdesk-password.txt`、模型权重（`models/*.onnx`）及真实酒店数据严禁提交至 Git。全仓库文本强制 LF 换行符。

---

## 3. AI 编码与里程碑推进纪律

1. **先契约，后代码**：任何跨模块字段、POI ID、事件枚举或状态流转调整，必须先更新 `contracts/` 与 `.env.example`，再改代码。
2. **按里程碑逐阶段执行**。遵循 [04-TASK-BOARD.md](docs/04-TASK-BOARD.md) 中的里程碑顺序，每次仅修改当前里程碑允许的文件范围。
3. **100% 离线可测性**：`hub/` 与 `module_c_dashboard/backend/` 的自动化测试必须支持在无真机、无 B/D 进程、无公网条件下运行（使用内置 Mock A / Fake B & D）。
4. **先验证再汇报**：每次交付必须运行对应里程碑的检查与测试命令，如实汇报输出；未跑过的真机联调不得声称已通过。
