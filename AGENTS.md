# 嘉兴南湖雷迪森酒店机器人赛题 — AI 协作规范 (`AGENTS.md`)

> 本文件为 `hotel-competition` 仓库的总规范。修改代码或执行联调前先读本文件。

## 1. 协作方式 · 单人全权负责 · 真机联调优先

用户独自负责全部模块（A/B/C/D 为代码职责划分）的开发、决策、部署和验收，没有外部交接团队。统一入口为 `hotelctl.cmd` 与 [04-TASK-BOARD.md](docs/04-TASK-BOARD.md)。

- **本机与真机在手边，默认直接实测**：模块 D 运行于**本机 Windows 独立 `.venv`**（纯云端 CAG + 火山 2.0 SAUC，通过 `hotelctl.cmd local-d` 启停，经双向 SSH 隧道按需联动云端共享站 Hub）。调试灵心酒店应用、云端看板联动和真机语音时，直接连接真实环境验证，**不要默认退回离线仿真**，也不要为常规调试新造离线 Mock 或摘要校验套娃工具。原 4090 服务器与本地 RAGFlow / Ollama / SenseVoice 路线已彻底退场移除。
- **仅在以下 3 类高危动作前主动确认**：① 机器人物理移动/动作使能；② 修改机器人或服务器系统级配置；③ 触碰公司既有服务或业务数据。其余酒店独立环境调试可直接推进。
- **实测与回归各司其职**：`hotelctl test` 用于防止代码回归，不替代真机验收；真机跑通了就报真机结果，没跑过明确标注。

## 2. 阶段状态 · M9 已收口，当前主线转入 M10

- **正式语音入口**：公司组织下独立应用与模板的「嘉兴雷迪森酒店SDK_新」`AI_AGENT_4d183159`，采用 **灵心原始音频 → 本机模块 D `audio2llm` → 火山 2.0 SAUC 一句话识别（`volc.seedasr.sauc.duration`，`bigmodel_async`）→ 专名纠错 → 纯云端 CAG（`inline_context` + `config/hotel_knowledge_full.md` + 火山方舟 `deepseek-v4-1-flash-261214`）→ 国内高速多语言 TTS 播报**。
- **阶段进展**：M9 已正式收口（M9.1–M9.4 完成、本机 Windows 纯云端 CAG 迁移完成、M9.5 真机首音 ≤ 2 秒达标、M9.6 按官方 120 题 `118/120` + 全新 60 题 `54/60` + 四语均衡 120 题语义 `120/120` 纯文本全量与真机抽测收口，详见 [docs/22-PLATFORM-ASR.md](docs/22-PLATFORM-ASR.md)）；当前主线转入 **M10（A 模块真机执行能力补齐与现场监护分级验收）**，详见 [docs/04-TASK-BOARD.md](docs/04-TASK-BOARD.md)。

## 3. 5 条硬红线

1. **硬件与运动安全**：严禁修改 A3-Ultra（HDU/MDU/ADU）系统配置、系统 Python 或向 MDU 部署二开程序；2 米净空检测、动态避障、急停保护、楼层限权与 5s 心跳超时中止必须在 A 本机闭环。未做运动联调前保持 `HOTEL_SKILL_ISOLATION=true`；真机移动或动作使能时必须有人现场监护并随时可硬件急停。
2. **隔离公司既有服务与单实例互斥**：模块 D 运行于本机 Windows 独立 `.venv`（`modules/module_d_dialogue/03_hotel_agent_sdk/.venv`，本地监听 `127.0.0.1:8765`），经双向 SSH 隧道（`-L 127.0.0.1:18080:127.0.0.1:8080`、`-R 127.0.0.1:18765:127.0.0.1:8765`）联动云端共享站 Hub，支持 `--standalone` 离线降级。酒店赛题不再使用公司 4090 服务器；严禁修改、重启、切换或接管公司原有 `a3u-linksoul.service`、`a3u-rag` 及 RAGFlow 团队数据。同一 `AGIBOT_APP_ID` 全网仅允许 **1 个**实例。
3. **机密与隐私隔离**：`.env`、API Key、口令、SQLite 运行库、模型权重（`models/*.onnx`）和真实酒店数据严禁提交至 Git。机器人不代收银、不代实名核验/发卡、不编造实时房价/Wi-Fi/室内泳池；日志、看板与播报仅允许脱敏称呼（如“陈先生”），严禁出现完整姓名、手机号或身份证号。
4. **代码分层与只读保护**：禁止修改 `docs/reference/` 与 `modules/module_b_pms/` 核心源码（启动 B 禁 `receiver`）。严格保持单向依赖 `modules/module_c_dashboard/backend/ → hub/ → contracts/`；后端统一绑定 `127.0.0.1` 经 Nginx HTTPS/WSS 鉴权对外；全仓库文本强制 LF 换行符。
5. **先契约后代码 & 如实汇报**：跨模块字段、POI ID、事件枚举或状态流转变更，先更新 `contracts/` 与 `.env.example`，再改代码。未跑过的真机联调不得声称已通过。

## 4. 核心文档导航

- [01-ARCHITECTURE.md](docs/01-ARCHITECTURE.md)：系统架构、端口、互斥锁与数据库
- [02-CONTRACTS-GUIDE.md](docs/02-CONTRACTS-GUIDE.md)：A/B/C/D 模块接口指南（协议正文见 [contracts/](contracts/)）
- [03-DEPLOYMENT-AND-OPS.md](docs/03-DEPLOYMENT-AND-OPS.md)：Nginx HTTPS/WSS 部署与运维排查
- [04-TASK-BOARD.md](docs/04-TASK-BOARD.md)：M9 收口与 M10 当前任务板与进度
- [05-REHEARSAL-CHECKLIST.md](docs/05-REHEARSAL-CHECKLIST.md)：6 主线赛前彩排与现场签收清单
- [09-CLOUD-AND-AI.md](docs/09-CLOUD-AND-AI.md)：本机模块 D 运行配置与云端共享站概况
- [20-HOTEL-CONTENT.md](docs/20-HOTEL-CONTENT.md)：酒店资料维护与速查版本管理
- [21-DIALOGUE-PACKAGE.md](docs/21-DIALOGUE-PACKAGE.md)：本机 Windows 模块 D 运行环境与自检
- [22-PLATFORM-ASR.md](docs/22-PLATFORM-ASR.md)：灵心平台配置、热词与真机语音验收
- [docs/archive/](docs/archive/README.md)：M0–M8 历史过程归档（不作为现行流程限制）
