# 嘉兴南湖雷迪森酒店 · 智能迎宾与自助入住系统（南湖赛区赛题 3）

基于 **智元远征 A3-Ultra** 的酒店机器人多模块协同系统，覆盖迎宾多语对话、大堂多点位引导、PMS 业务联动、自助入住引导、物理梯控与楼层限权、店长端服务看板及可编排大堂节目单。

## 单人维护入口

项目由用户本人独立负责开发、运维与验收。A/B/C/D 表示功能边界。统一从 `hotelctl.cmd` 管理仿真、回归和[酒店资料](docs/20-HOTEL-CONTENT.md)。`/screen` 仅用于可选的活动与评价演示。

M9 语音与纯云端 CAG 知识库已收口，当前按 [M9/M10 任务板](docs/04-TASK-BOARD.md)推进 M10 真机执行联调。模块 D 运行于本机 Windows 独立 `.venv`（`.\hotelctl.cmd local-d`），采用**灵心原始音频 → `audio2llm` → 火山 2.0 SAUC（`bigmodel_async`）→ 专名纠错 → 纯云端 CAG（`inline_context` + `config/hotel_knowledge_full.md` + 火山方舟）**。详情见[本机模块 D 与云端共享站](docs/09-CLOUD-AND-AI.md)及[真机记录与四语验收](docs/22-PLATFORM-ASR.md)。

Windows 双击 [hotelctl.cmd](hotelctl.cmd)，先选 `1` 检查依赖，再选 `2` 启动本机仿真并打开看板。店长账号为 `manager`，本次临时口令文件位置由菜单 `3` 显示。选 `9` 停止并释放临时数据库，选 `0` 仅退出菜单。命令行也可以在仓库根目录执行以下命令。

```powershell
.\hotelctl.cmd doctor
.\hotelctl.cmd start
.\hotelctl.cmd status
.\hotelctl.cmd stop
```

`start` 仅托管本机回环仿真，使用临时 PMS、内置模拟 A 和模拟 D。它不管理 Linux 服务或连接机器人。正式业务在 Linux 运行，Windows 经受保护的 HTTPS 看板操作。首次使用前准备项目 Python 依赖和前端 `node_modules`。详见[入口说明](deploy/scripts/README.md)。

```powershell
D:/esp/python.exe deploy/scripts/hotelctl.py test
D:/esp/python.exe deploy/scripts/hotelctl.py robot
D:/esp/python.exe deploy/scripts/hotelctl.py report
D:/esp/python.exe deploy/scripts/hotelctl.py preflight --root "$env:HOTEL_STAGED_ROOT" --json
```

`test` 检查契约、Python 测试、六线彩排、前端单测、根路径和 `/hotel/` 两份独立构建、Git 空白差异及后台异常。日志与构建产物存入独立临时目录。彩排使用 B 的本机 HTTP 服务、D 的本机 HTTP 钩子和 A 仿真，不启动 B receiver 或 LinkSoul。`robot` 可用 `--series` 回放已有的 20 帧资料，`report` 分开记录原题提示、后续确认和 120 题人工评分。物理动作和声学表现按[现场清单](docs/05-REHEARSAL-CHECKLIST.md)另行签收。

**保留公司共享站点的 `/hotel/` 入口。** 上例 `HOTEL_STAGED_ROOT` 由操作人指向本机独立部署副本，`preflight` 只读检查独立站模板。生产使用两层代理和用户级服务，先看[现网核查与双机方案](docs/09-CLOUD-AND-AI.md)。禁止用独立站模板覆盖共享代理。

| 要处理的事 | 从哪里开始 |
|---|---|
| 查酒店资料或修订问答 | 店长登录后打开「房态与业务 → 酒店速查」。菜单 `19` 查看资料版本，按[资料维护流程](docs/20-HOTEL-CONTENT.md)更新和回退 |
| 启停或检查本机模块 D | 双击 [本机语音与OTA控制.cmd](本机语音与OTA控制.cmd)，或执行 `.\hotelctl.cmd local-d check/start/status/stop`（默认维护云端共享站双向 SSH 隧道）。详见[本机运行环境](docs/21-DIALOGUE-PACKAGE.md) |
| 核对纯云端 CAG 知识与 120 题评测 | `.\hotelctl.cmd ai` 校验全量知识与四语回环钩子；`.\hotelctl.cmd qa` / `qa-window` 管理 120 题评测与评分 |
| 看服务状态、处理告警、派发带路和编排节目 | C 看板与 `/api/health`。C 和 Hub 由同一 FastAPI 应用装配 |
| 排查接待单 | 从 `pms_task_id` 查接单与执行终态，再用 `pms_<pms_task_id>` 查播报和往返。对接逻辑在 `hub/` |
| 排查对话带路 | 查看 D 的意图事件、Hub 的派发回执和 A 的 `nav.status`。两端配置相同的 `HUB_INGEST_TOKEN` 后才允许自动派发 |
| 修改跨模块行为 | 先改 `contracts/` 和 `.env.example`。A 保留本机安全保护，B 只开 server，D 同一应用只开一个实例 |
| 启停部署服务 | 见[部署脚本说明](deploy/scripts/README.md)。生产启停与离线验证分开执行 |

## 模块职责与服务端口

| 模块 | 职责 | 技术栈 | 默认本机绑定端口 | 代码位置 |
|---|---|---|---|---|
| **A** | 导航定位、AimDK 动作/舞蹈、2m 净空、梯控/限权、BMS | ROS2 / AimDK + Outbound WSS | 机器人端出站连云端 `/ws/robot` | [modules/module_a_nav](modules/module_a_nav/README.md) |
| **B** | Hotel-PMS 房态、订单、派单、耗材预测补货 | FastAPI + SQLite（零入侵独立运行） | `127.0.0.1:8082` | [modules/module_b_pms](modules/module_b_pms/README.md) |
| **Hub + C** | 业务编排、店长看板、酒店速查、节目单和可选活动展示 | FastAPI + SQLite + Vue 3 / ECharts | `127.0.0.1:8080` | [hub](hub/README.md) · [module_c](modules/module_c_dashboard/README.md) |
| **D** | LinkSoul 四语对话、纯云端 CAG 知识、OTA 评价引导 | Python + LinkSoul SDK + 火山 2.0 SAUC / 方舟 | 本机 Windows 回环 `127.0.0.1:8765` | [当前语音路线](docs/09-CLOUD-AND-AI.md) |

## 目录结构

```text
hotel-competition/
├── AGENTS.md                  # AI 协作规范、安全红线与工程纪律
├── .env.example               # 统一环境变量模板（公网 Nginx / 现场局域网切换）
├── contracts/                 # 唯一事实来源：POI、事件、WSS、节目单、入住状态机契约
├── docs/                      # 架构、联调指南、部署运维 SOP、M9/M10 任务板
├── hotelctl.cmd               # Windows 单人运维入口
├── 本机语音与OTA控制.cmd        # 双击打开 local-d 交互菜单（模块 D 启停与状态）
├── hub/                       # 联调中枢（运行期与 C 合并，代码层严格解耦）
├── modules/
│   ├── module_a_nav/          # A 接入说明与 Mock A 仿真器
│   ├── module_b_pms/          # B 模块源码（零修改）
│   ├── module_c_dashboard/    # C 模块（后端 + Vue 3 前端）
│   └── module_d_dialogue/     # D 模块源码与云端知识库备份
└── deploy/                    # Nginx HTTPS/WSS 反代与 systemd 服务模板
```

## 文档导航

- **协作规范与 5 条硬红线**：[AGENTS.md](AGENTS.md)
- **架构设计**：[docs/01-ARCHITECTURE.md](docs/01-ARCHITECTURE.md)
- **模块接口**：[docs/02-CONTRACTS-GUIDE.md](docs/02-CONTRACTS-GUIDE.md) · [contracts/robot_ws_protocol.md](contracts/robot_ws_protocol.md)
- **部署与运维**：[docs/03-DEPLOYMENT-AND-OPS.md](docs/03-DEPLOYMENT-AND-OPS.md)
- **当前任务板（M9/M10）**：[docs/04-TASK-BOARD.md](docs/04-TASK-BOARD.md)
- **彩排与现场签收**：[docs/05-REHEARSAL-CHECKLIST.md](docs/05-REHEARSAL-CHECKLIST.md)
- **本机模块 D 与云端共享站**：[docs/09-CLOUD-AND-AI.md](docs/09-CLOUD-AND-AI.md)
- **酒店资料维护**：[docs/20-HOTEL-CONTENT.md](docs/20-HOTEL-CONTENT.md)
- **本机模块 D 运行环境与自检**：[docs/21-DIALOGUE-PACKAGE.md](docs/21-DIALOGUE-PACKAGE.md)
- **灵心平台与真机语音验收**：[docs/22-PLATFORM-ASR.md](docs/22-PLATFORM-ASR.md)
- **M0–M8 历史归档**：[docs/archive/README.md](docs/archive/README.md)
- **历史内部任务分工（只读）**：[docs/reference/团队任务分工方案.pdf](docs/reference/团队任务分工方案.pdf)
