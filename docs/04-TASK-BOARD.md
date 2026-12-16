# 04 · 项目开发里程碑任务板（`M0 → M7`）

> 所有开发严格按阶段顺序推进；每阶段仅修改「允许文件范围」，完成后必须跑通对应验收检查后再进入下一阶段。

---

## M0：立项基建、仓库重组与契约锁定
- **状态**：`DONE`
- **目标**：独立建仓 `hotel-competition`、重组 B/D 与 PDF 目录、制定 `AGENTS.md`、锁定全部 `contracts/` 与架构/部署文档。
- **允许范围**：根目录配置文件、`AGENTS.md`、`README.md`、`contracts/`、`docs/`、`deploy/`、`hub/README.md`、`modules/module_{a_nav,c_dashboard}/README.md`；B/D 仅平铺迁入目录，**不改 B/D 源码**。
- **验收标准**：
  - 所有 `contracts/*.json` 通过 `json.load()` 语法校验；
  - `modules/module_b_pms` 与 `modules/module_d_dialogue` 文件数与迁移前一致（48 / 44）；
  - 独立 Git 仓库初始化完成并提交首个规范基线 commit。

---

## M1：Hub 核心底座 + Mock A 仿真器
- **状态**：`DONE`
- **目标**：搭建统一 FastAPI + SQLite 骨架，实现事件总线、任务互斥锁、B PMS 零入侵轮询桥接器、A 出站 WSS 网关及可交互 Mock A 客户端。
- **允许范围**：`hub/`、`modules/module_a_nav/mock_robot.py`、`modules/module_c_dashboard/backend/main.py`（最小装配入口）、`tests/`。
- **交付物**：
  - `hub/config.py`, `hub/db.py`, `hub/event_bus.py`, `hub/mutex_lock.py`, `hub/b_pms_bridge.py`, `hub/a_ws_gateway.py`
  - `modules/module_a_nav/mock_robot.py`（模拟心跳/BMS/导航 `goto(poi)`/2m 净空/舞蹈/梯控）
- **验收标准**：离线 `pytest` 全通过（使用 Fake B + Mock A 验证抢单 `claim+ack`、互斥锁优先级抢占、5s 心跳超时保护）。

---

## M2：D 模块轻量契约对齐
- **状态**：`DONE`
- **目标**：在不破坏原有 LinkSoul 回调与知识库的前提下，完成 D 与 Hub 的 4 项契约对齐。
- **允许范围**：`modules/module_d_dialogue/03_hotel_agent_sdk/`（`metrics_logger.py`, `ota_manager.py`, `main.py`, `.env.example`, 新增轻量 `hub_bridge.py` 与离线单测）。
- **验收标准**：
  - D 的 11 点位 POI 识别与 `contracts/poi_catalog.json` 一致；
  - 异步指标上报、OTA Webhook 与 Hub 离线测试通过（不连外网 LinkSoul）。

---

## M3：C 模块后端 + 挑战 2/3 中枢编排 + P2 节目引擎
- **状态**：`DONE`
- **目标**：补全店长看板聚合 API（含 B 房态/缺货预警 + D 多语/OTA）、人工接手告警、楼层白名单管理与同步、挑战 2 自助入住状态机、P2 节目单 CRUD/定时调度与时间轴执行引擎。
- **允许范围**：`hub/checkin_fsm.py`, `hub/whitelist_sync.py`, `modules/module_c_dashboard/backend/`、`tests/`。
- **验收标准**：
  - 离线测试覆盖：挑战 2 连续失败 2 次自动触发前台告警、完成后触发 OTA；
  - 节目单播放前强制校验 A 的 2m 净空，净空不足时阻止起舞并回报原因，演出期自动锁互斥锁。

---

## M4：C 模块前端（店长端 PC / 手机看板）
- **状态**：`DONE`
- **目标**：使用 Vue 3 + Vite + TypeScript + Tailwind + ECharts 构建店长端看板。
- **允许范围**：`modules/module_c_dashboard/frontend/`、`modules/module_c_dashboard/backend/app.py`（静态托管对接）。
- **核心页面**：
  - **服务概览看板**：平均响应时间、带路成功率、任务完成率、TOP 需求 ECharts 图表、机器人电量/在线/急停健康卡；
  - **跨模块业务摘要**：只读 B 的今日房态/VIP/耗材缺货预警卡 + D 的四语交互 & OTA 触发统计卡；
  - **运维控制台**：实时人工接手告警铃铛与确认处置、楼层白名单编辑与一键同步 A。
- **验收标准**：`npm run build` 零报错；PC + 手机端响应式布局无溢出；WebSocket 实时刷新正常。

---

## M5：C 模块前端（P2 节目单拖拽编辑器 + `/screen` 大堂大屏）
- **状态**：`DONE`
- **目标**：完成可视化时间轴节目单编辑器，以及统一大堂大屏 `/screen`。
- **允许范围**：`modules/module_c_dashboard/frontend/`、`hub/program_runner.py`。
- **核心功能**：
  - 拖拽/排序/编辑时间轴节点（主持词、表情、礼仪动作、舞蹈、倒计时合影），支持一键启动、定时启动、急停按钮；
  - `/screen` 独立全屏路由：接收 SSE 实时切换「待机欢迎屏」「四语 OTA 评价二维码 + 礼遇说明」「活动主持字幕与 3-2-1 合影倒计时」。
- **验收标准**：Mock A 全链路跑通至少 1 套婚宴/大堂活动完整节目单，`/screen` SSE 同步切换无卡顿。

---

## M6：公网 Nginx HTTPS/WSS 部署联调 & 局域网兜底演练
- **状态**：`DONE`
- **目标**：完成公网 Linux 服务器部署脚本、Nginx 配置验证与 B+C/Hub+D+Mock A 四端全链路联调。
- **允许范围**：`deploy/`、`docs/03-DEPLOYMENT-AND-OPS.md`、微调配置。
- **验收标准**：公网域名下店长端登录、Mock A 出站 WSS、B 派单、D 指标/OTA 全部打通；验证 `lan_fallback` 模式可在 3 分钟内切换成功。

---

## M7：A 模块真机接入 & 赛前彩排总验收
- **状态**：`DONE`（软件集成、契约对齐、HDU Desktop 部署、`18734` 只读遥测实机联调与 6 赛道自动化验收已通过；物理本体移动/声学/电梯联动仍需赛场有监护实测并在 `docs/05-REHEARSAL-CHECKLIST.md` 逐项签收）
- **目标**：整合 `da2df29` 真机部署包至 `modules/module_a_nav/nanhu_nav/`（保留 `mock_robot.py` 回归能力），完成契约一致性对齐、HDU Desktop 部署与赛题全流程（基础 1/2 + 挑战 1/2/3/4 + 加分 P1/P2/P3）验收清单与彩排脚本落地。
- **允许范围**：`contracts/`、`hub/`、`modules/module_a_nav/`、`modules/module_c_dashboard/frontend/`、`deploy/scripts/`、`docs/`、`tests/`。
- **验收标准**：
  - `pytest -v tests/`（含 M7 真实 A 客户端契约联调测试）与 `deploy/scripts/rehearsal_smoke.py`（B/Hub+C/D/A 6 主线全流程）全部通过；
  - 真实 HDU（`192.168.1.108`）桌面部署目录检查、`bash check.sh --map-tf` 与只读 `Observer ↔ Hub` 实时遥测/白名单同步验证通过；
  - 真机物理运动部分严格按 [05-REHEARSAL-CHECKLIST.md](05-REHEARSAL-CHECKLIST.md) 现场监护执行并记录，严禁未经核实的实机声明。
