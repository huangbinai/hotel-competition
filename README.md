# 嘉兴南湖雷迪森酒店 · 智能迎宾与自助入住系统（南湖赛区赛题 3）

基于 **智元远征 A3-Ultra** 的酒店机器人多模块协同系统，覆盖迎宾多语对话、大堂多点位引导、PMS 业务联动、自助入住引导、物理梯控与楼层限权、店长端服务看板及可编排大堂节目单。

## 单人维护入口

在仓库根目录使用装好项目依赖的 Python 运行以下命令。前端需已安装 `node_modules`。

```powershell
D:/esp/python.exe deploy/scripts/verify_offline.py
```

该命令依次检查契约、全量测试、六条离线彩排主线、前端构建和 Git 空白差异。每次都会打印独立临时目录，内含日志和前端产物。彩排使用本机临时数据库、B 的 HTTP 服务、D 的本机 HTTP 钩子和 A 仿真，不启动 B receiver 或 LinkSoul。物理动作和声学表现按[现场清单](docs/05-REHEARSAL-CHECKLIST.md)另行签收。

| 要处理的事 | 从哪里开始 |
|---|---|
| 看服务状态、处理告警、派发带路和编排节目 | C 看板与 `/api/health`。C 和 Hub 由同一 FastAPI 应用装配 |
| 排查接待单 | 从 `pms_task_id` 查接单与执行终态，再用 `pms_<pms_task_id>` 查播报和往返。对接逻辑在 `hub/` |
| 排查对话带路 | 查看 D 的意图事件、Hub 的派发回执和 A 的 `nav.status`。两端配置相同的 `HUB_INGEST_TOKEN` 后才允许自动派发 |
| 修改跨模块行为 | 先改 `contracts/` 和 `.env.example`。A 保留本机安全保护，B 只开 server，D 同一应用只开一个实例 |
| 启停部署服务 | 见[部署脚本说明](deploy/scripts/README.md)。生产启停与离线验证分开执行 |

## 模块分工与服务端口

| 模块 | 职责 | 技术栈 | 默认本机绑定端口 | 代码位置 |
|---|---|---|---|---|
| **A** | 导航定位、AimDK 动作/舞蹈、2m 净空、梯控/限权、BMS | ROS2 / AimDK + Outbound WSS | 机器人端出站连云端 `/ws/robot` | [modules/module_a_nav](modules/module_a_nav/README.md) |
| **B** | Hotel-PMS 房态、订单、派单、耗材预测补货 | FastAPI + SQLite（零入侵独立运行） | `127.0.0.1:8082` | [modules/module_b_pms](modules/module_b_pms/README.md) |
| **Hub + C** | 跨模块联调中枢 + 店长看板（挑4）+ 节目编排（P2）+ `/screen` 大屏 | FastAPI + SQLite + Vue 3 / ECharts | `127.0.0.1:8080` | [hub](hub/README.md) · [module_c](modules/module_c_dashboard/README.md) |
| **D** | LinkSoul 四语对话、知识库 RAG、OTA 评价引导 | Python + LinkSoul SDK + SenseVoice | `127.0.0.1:8765` | [modules/module_d_dialogue](modules/module_d_dialogue/00_团队交付与部署手册.md) |

## 目录结构

```text
hotel-competition/
├── AGENTS.md                  # AI 协作规范、安全红线与工程纪律
├── .env.example               # 统一环境变量模板（公网 Nginx / 现场局域网切换）
├── contracts/                 # 唯一事实来源：POI、事件、WSS、节目单、入住状态机契约
├── docs/                      # 架构、联调指南、部署运维 SOP、M0~M7 任务板
├── hub/                       # 联调中枢（运行期与 C 合并，代码层严格解耦）
├── modules/
│   ├── module_a_nav/          # A 接入说明与 Mock A 仿真器
│   ├── module_b_pms/          # B 模块源码（零修改）
│   ├── module_c_dashboard/    # C 模块（后端 + Vue 3 前端）
│   └── module_d_dialogue/     # D 模块源码与云端知识库备份
└── deploy/                    # Nginx HTTPS/WSS 反代与 systemd 服务模板
```

## 文档导航

- **架构设计**：[docs/01-ARCHITECTURE.md](docs/01-ARCHITECTURE.md)
- **跨组联调协议**：[docs/02-CONTRACTS-GUIDE.md](docs/02-CONTRACTS-GUIDE.md) · [contracts/robot_ws_protocol.md](contracts/robot_ws_protocol.md)
- **部署与运维**：[docs/03-DEPLOYMENT-AND-OPS.md](docs/03-DEPLOYMENT-AND-OPS.md)
- **开发里程碑**：[docs/04-TASK-BOARD.md](docs/04-TASK-BOARD.md)
- **原始赛题分工**：[docs/reference/团队任务分工方案.pdf](docs/reference/团队任务分工方案.pdf)
