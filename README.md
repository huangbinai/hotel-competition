# 嘉兴南湖雷迪森酒店 · 智能迎宾与自助入住系统（南湖赛区赛题 3）

基于 **智元远征 A3-Ultra** 的酒店机器人多模块协同系统，覆盖迎宾多语对话、大堂多点位引导、PMS 业务联动、自助入住引导、物理梯控与楼层限权、店长端服务看板及可编排大堂节目单。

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
