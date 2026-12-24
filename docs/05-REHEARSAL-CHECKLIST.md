# 05 · A 模块真机接入契约审查 & 赛前彩排总验收清单

> 本文档对应里程碑 **M7（A 模块真机接入 & 赛前彩排总验收）**，汇总 `da2df29` 交付包合并与契约审查结果、A3-Ultra V3.3.23 HDU 实测发现、6 条赛题主线验收检查表（严格区分“已通过仿真/只读真机验证项”与“需现场人工监护的实机运动验收项”）及最终比赛演示启动 SOP。

---

## 1. A ↔ Hub 契约一致性审查与 M7 对齐记录

已逐行审计合并包 [modules/module_a_nav/nanhu_nav/](../modules/module_a_nav/nanhu_nav/)（原 `A3-Ultra-导航新机部署包-da2df29`）与 [contracts/robot_ws_protocol.md](../contracts/robot_ws_protocol.md)、[contracts/poi_catalog.json](../contracts/poi_catalog.json)、[contracts/checkin_fsm.schema.json](../contracts/checkin_fsm.schema.json)：

| 审查项 | 协议要求 | M7 合并前状态 / 发现差异 | M7 处置与现状 |
|---|---|---|---|
| **1. 出站 WSS 与 Bearer 鉴权** | `wss://<DOMAIN>/ws/robot?device_id=...` + `Authorization: Bearer` | `client.py` 仅允许 `ws://127.0.0.1` 或 `wss://`，强制 `Bearer` 请求头；与 `websockets` v15/v16 兼容 | **已对齐**：文档化 `lan_fallback` 须经 SSH 本地转发接入，不降级安全性 |
| **2. 1s 心跳与 5s 断线看门狗** | 1s `robot.heartbeat`，0.5s 回 `hub.pong`；5s 无响应本机中止演出 | `Controller.receive` 严格要求 `hub.pong.server_time` **单调严格递增**，原 Hub `now_iso()` 仅秒级精度且只读模式会上报 `null` 电量/急停/位姿导致 Hub `float(None)` 异常 | **已修复**：[hub/a_ws_gateway.py](../hub/a_ws_gateway.py) 升级毫秒级单调 `hub.pong`；[hub/mutex_lock.py](../hub/mutex_lock.py)、[DashboardView.vue](../modules/module_c_dashboard/frontend/src/views/DashboardView.vue) 完整兼容 `null` 只读遥测 |
| **3. 只读模式告警级别区分** | 只读接入不得被误判为致命急停故障导致崩溃或混乱 | 原 Hub 将 `FAULT` + `OBSERVE_ONLY` 一律记为 `critical` `ROBOT_FAULT` | **已对齐**：Hub 识别 `OBSERVE_ONLY` 时记录 `warn` 级 `ROBOT_OBSERVE_ONLY` 告警，同时保留 P0 互斥保护防误派单 |
| **4. `cmd_id` / `msg_id` 幂等去重** | 下行 `cmd.*` 带 `cmd_id` 幂等，`cmd.ack` 即时回执 | A 端 SQLite `Journal` 重连可能重发 outbox 事件，Hub 原未对 A 上行 `msg_id` 去重 | **已对齐**：`RobotWSGateway` 新增 1024 容量 `msg_id` LRU 去重（心跳除外） |
| **5. 11 个标准 `poi_id`** | 与 `contracts/poi_catalog.json` v1.0.0 完全一致 | 经字节级比对，`nanhu/navigation/poi_catalog.json` 与契约 100% 一致（共 11 个点位） | **通过**：无需修改，`tests/test_m7_module_a_integration.py` 已加回归断言 |
| **6. 2m 净空本机检测** | `cmd.check_clearance_2m` / `cmd.play_dance` 前检 `2.0m` 净空 | `Simulation` 端 `Controller` 每次必检并汇报 `CLEARANCE_BLOCKED`；`Observer`（只读）正确拒绝并返回 `CLEARANCE_UNAVAILABLE` | **已对齐**：仿真与程序门禁闭环通过；真机激光雷达/视觉净空待物理执行包接通 |
| **7. 挑战 2 自助入住手势枚举** | 覆盖 `checkin_fsm.schema.json` 全部 8 个 `a_gesture` 目标 | `nanhu/navigation/hub/protocol.py` 原仅列 4 个目标，缺少 `step_back_privacy`、`wave_hands`、`apology`、`point_front_desk` | **已对齐**：已同步补全 [contracts/robot_ws_protocol.md](../contracts/robot_ws_protocol.md) 与 A 端 `protocol.py` 全部 8 个目标 |
| **8. `goto_poi` / 节目空字段校验** | 允许可选 `spoken_intro=null` 或单发无 `program_id` 动作 | A 端 `protocol.py` 要求 `spoken_intro` 为非空或 `""`，`program_id` 为有效标识符，Hub 原传 `None` 会被 `INVALID_PAYLOAD` 拒绝 | **已修复**：`RobotWSGateway` 规范化默认 `spoken_intro=""`、`program_id="adhoc"` |
| **9. 楼层白名单本机拦截** | `cmd.sync_floor_whitelist` 持久化缓存 + 乘梯强拦截 | `Controller.elevator()` 本机强制核查 `guest_floors`/`staff_floors`，非授权触发 `WHITELIST_BLOCKED`；Hub 原 `target_floor=None` 会抛 `TypeError` | **已修复**：`RobotWSGateway._handle_elevator_status` 安全容错 `target_floor=None` |

### 尚待 A 队友接通的真机硬件执行能力（当前 `da2df29` 只读/仿真边界）
按 A 队友交付说明（`da2df29` 为 **仅只读采集 + 地图管理 + 离线/受控试行包**）：
- 现阶段 HDU 侧已启用 `nanhu-hdu-readonly.pyz observe --map-tf`，实时输出真实 `pose`（`map → pelvis_link`）与工作图校验；
- 物理行走闭环、真机 2 米净空传感器测距、真机 AimDK TTS/表情/舞蹈驱动、真机物理梯控按铃与完整双槽 BMS/急停发布（完整遥测模式，非 `--map-tf`）需 A 队友在现场完成对应实机授权与外接驱动集成后方可在监护下启用。

---

## 2. 真机 HDU 实测环境与合并架构（`192.168.1.108`）

1. **仓库合并目录结构**：
   - 原根目录下交付包已整理迁入 [modules/module_a_nav/nanhu_nav/](../modules/module_a_nav/nanhu_nav/)，保留了 [modules/module_a_nav/mock_robot.py](../modules/module_a_nav/mock_robot.py) 供 CI 无地图离线回归。
   - `modules/module_a_nav/nanhu_nav/hdu/{readonly,mapdesk,trial}/` 二进制 `.pyz` 与 `SHA256SUMS` 保持 **零改动**。
2. **HDU Desktop 管理路径**：
   - 主机 `192.168.1.108`（Linux ARM64 `aarch64`, ROS 2 Jazzy, Python `3.11.2`, root overlay 可用 `2.4 GiB`）。
   - 项目代码已同步至 `/home/agi/Desktop/hotel-competition`（精简同步约 `4.2 MB`，不含 `.venv/`、`node_modules/`、`.env` 与任何口令/真实地图/SQLite）。
3. **实测关键发现与避坑约束**：
   - **端口冲突规避**：实测 HDU 上已有 `mozai-telepresence` 占用 `127.0.0.1:8080`；HDU 只读采集占 `127.0.0.1:18734`，地图管理占 `127.0.0.1:18738`。Hub+C **禁止直接部署或启动在 HDU 的 8080 端口**（Hub+C 应部署在云端主机或独立控制电脑）。
   - **HDU 系统 Python 约束**：实测 HDU `/usr/bin/python3` 未预装 `websockets`/`dotenv`/`httpx`；严禁使用 `apt` 或修改 HDU 系统 Python。因此 `nanhu.navigation.hub --mode observe` 应在 **控制电脑 `.venv`** 运行，通过受控 SSH 本地转发（`ssh -N -L 127.0.0.1:18734:127.0.0.1:18734 agi@192.168.1.108`）读取 HDU 只读数据并出站连接公网 `wss://` Hub（`lan_fallback` 模式再附加 `-L 127.0.0.1:18080:127.0.0.1:8080` 连向 Hub 控制机）。
   - **TF 坐标系与只读首检**：该台开发版 3.3.23 HDU 当前实测以 `--map-tf --tf-frame pelvis_link` 运行 `nanhu-hdu-readonly.pyz observe`，已验证 `bash check.sh --map-tf` 通过（`ros_jazzy=true, rclpy=true, tf2_ros=true, motion_authorized=false`），且通过 A 的 `Observer` 已成功把真实 `pose` 与工作图推送至 Hub `/api/dashboard/summary` 并下发同步楼层白名单。
   - **硬件红线**：全程严禁修改 HDU/MDU/ADU 系统配置、自启动或向 MDU 部署任何程序；密码、私钥与真实酒店地图严禁写入仓库或脚本。

---

## 3. 赛题 6 大主线验收与彩排检查表

> **说明**：`[x]（自动化 / 仿真 / 只读实机已验）` 表示已通过 `pytest`、`deploy/scripts/rehearsal_smoke.py` 或 HDU 只读实时联调验证；`[ ]（现场实机待验）` 表示需要赛场物理本体移动/声学/视觉/电梯联动及现场安全监护人签收。

### 3.1 基础 1 + 加分 P3：四语迎宾、周边问答 `<= 2s` 与 OTA 评价亮码
- [x] `metrics_logger` 与 `hub_bridge` 支持中英日韩四语异步上报至 `/api/hub/events/dialogue`，本地记录脱敏指标。彩排的 4 个时延由脚本预置，仅验证统计和上报，不计为现场首音成绩。
- [x] [本机四语问答演练](archive/15-DIALOGUE-REHEARSAL.md)通过 32 项合成场景。受控肯定回复须匹配语种、地点和当前轮次。空回复、拒绝、附带条件和重复事件不产生新的带路申请。
- [x] D 端 `POST /api/event/service_completed`（`nav_arrived` / `checkin_done`）驱动 Hub `/api/screen/state` & `/api/screen/stream` 切换至 `SHOW_OTA_QR`（含 4 语切换与 30s 倒计时条）
- [ ] 酒店大堂四语听测前确认唯一受管实例、设备绑定和语音状态。按[首音记录说明](archive/16-AUDIO-EVIDENCE.md)预登记轮数，同一时钟测唤醒至声学首音 `<= 2000ms`。缺测也保留在分母内。另验实机口播与 `/screen` 四语二维码同步展示，留存脱敏证据。
- [ ] 单独核验四语一句话带路。先在无运动输出条件下验证同点位申请、明确拒绝和中断。只出现提示的轮次不能下发导航命令。实际 A 受理、到达和返航另行签收。

### 3.2 基础 2 + 稳态运维：11 点位 `goto(poi)`、避障、取消返航与 BMS 保护
- [x] A/C/D 三端 `poi_catalog.json` 全 11 个标准点位（`welcome_origin` .. `charging_station`）100% 一致
- [x] A `Simulation` ↔ Hub 实时打通 `cmd.goto_poi`（含 `spoken_intro`、`auto_return_origin=True`）、`AVOIDING_OBSTACLE`、`RETURNING_ORIGIN`、`cmd.cancel_task` 与低电 `low_battery_blocked` 互斥保护（已在 `test_m7_module_a_integration.py` 及 `rehearsal_smoke.py` Track 2 通过）
- [x] 真机 HDU 只读遥测实时回传 `map_id=1797394141287` 下真实定位坐标 `pose` 至 Hub 看板（经 SSH 隧道实测通过）
- [ ] 现场实机验证：在酒店 1F 真实工作图上完成 11 个标准点位逐点标定与往返复核，含行人动态绕障、半途取消返航原点及低电回充演练

### 3.3 挑战 1 + 加分 P1：B 沙箱派单 → Hub 抢单 → 脱敏迎宾 & 耗材缺货预警
- [x] 零入侵对接真实 `module_b_pms` HTTP Server（不启 `receiver`）：B 创建 VIP 订单并派发 `vip_welcome` 后，Hub 2s 内 `claim`、15s 内 `ack`，且全程无未脱敏姓名/手机/身份证号进入跨模块事件或看板（已在 `rehearsal_smoke.py` Track 3 通过）
- [x] P1 耗材缺货事件在店长端看板只读展示 `urgent`/`warning` 等级，并提供跳转 `PMS_PUBLIC_VIEW_URL` 快捷链接
- [ ] 现场实机验证：真机从迎宾原点至前台接驳并脱敏播报 VIP 姓氏称呼（如“陈先生”）

### 3.4 挑战 2：自助入住机分步引导、连续失败升级 & 完成亮码
- [x] `hub/checkin_fsm.py` 严格按 `contracts/checkin_fsm.schema.json` 驱动 A 8 个目标手势（含 M7 补全的 `step_back_privacy`/`wave_hands`/`apology`/`point_front_desk`）及 D 4 语分步话术
- [x] 连续 2 次 `ERR_RETRY` / `ERR_CARD_EMPTY` / 外宾护照自动升至 `ERR_ESCALATE_HUMAN`，生成 `front_desk_assist` 紧急告警并在看板高亮确认接手；正常流转至 `DONE` 自动触发 `checkin_done` OTA 亮码（已在 `rehearsal_smoke.py` Track 4 通过）
- [ ] 现场实机验证：机器人引领客人至大堂自助入住机实物前，物理指路朝向与语音节奏配合验收

### 3.5 挑战 3：楼层白名单管理 & 物理梯控限权
- [x] 店长看板 `PUT /api/whitelist/floors` 实时保存并通过 `cmd.sync_floor_whitelist` 同步至 A `Journal`（已在 M7 离线单测与真实 HDU `Observer` 联调下验证 `synced: true`）
- [x] A 本机 `Controller.elevator()` 强校验 `guest_floors` / `staff_floors`：越权楼层立即拦截上报 `WHITELIST_BLOCKED`（已在 `rehearsal_smoke.py` Track 5 通过）
- [ ] 现场实机验证：酒店电梯口候梯、入梯、视觉识别/按授权楼层按键、到层出梯归位全流程

### 3.6 挑战 4 + 加分 P2：PC/手机看板、节目编排、2m 净空保护 & 互斥急停
- [x] 店长端 Vue 3 + TypeScript + ECharts 前端本地打包无 CDN 依赖（`npm run build` 0 报错），支持 `null` 只读遥测容错、PC/手机响应式布局、告警铃铛与软急停二次确认
- [x] P2 节目单时间轴支持 5 类节点拖拽编辑及 2 套酒店预设模板；执行 `dance` 前强制校验 2m 净空（`<2.0m` 阻止起舞并弹窗提示最小距离，`>=2.0m` 放行），演出期锁 P2 互斥锁并静音 D 主动迎宾，同时实时驱动 `/screen` 大字幕与 3-2-1 倒计时合影（已在 `rehearsal_smoke.py` Track 6 通过）
- [ ] 现场实机验证：赛场手机端实时操控大堂迎宾秀，实测站近 <2m 拦截与清场起舞

---

## 4. 最终比赛演示启动与应急 SOP

### 4.1 标准启动顺序（云端 Nginx 主链路）
1. 在 Linux 上核对 `.env`、生产凭据、前端构建、回环监听和 Nginx 证书及放行来源。按[部署说明](03-DEPLOYMENT-AND-OPS.md)选择一种管理方式。以下适用于仓库脚本管理的环境，默认仅启 B server 和 Hub+C，严禁启动 B `receiver`。
     ```bash
     cd /opt/hotel-competition
     bash deploy/scripts/start_all.sh
     bash deploy/scripts/health_check.sh
     ```
   需要 D 时，先确认相同 `AGIBOT_APP_ID` 全网没有其他实例，再执行 `bash deploy/scripts/start_all.sh --with-d --confirm-d-unique` 和 `bash deploy/scripts/health_check.sh --require-d`。后者只查 HTTP 钩子。
2. Windows 控制机按[机器人只读记录](archive/07-ROBOT-READINESS.md)确认整机版本、遥测完整性与现场监护，运动动作时需有人看守并随时可硬件急停。已授权的 A 客户端通过 WSS 出站，密钥留在授权端。
3. **打开演示终端界面**：
   - 大堂大屏浏览器全屏打开 `https://<PUBLIC_DOMAIN>/screen`（无须登录，SSE 自动重连）；
   - 店长手机/PC 打开 `https://<PUBLIC_DOMAIN>/` 登录看板与 `/programs` 节目编排页。

### 4.2 现场局域网兜底切换（目标 3 分钟，待实测）
1. 先确认 A 已安全停稳，避免主备同时接单或启动两个 D 实例。在备用 Linux 主机提前准备可信证书、DNS、来源白名单和独立配置。下例只适用于由仓库脚本管理的服务。
   ```bash
   bash deploy/scripts/switch_mode.sh lan_fallback --domain hotel.lan
   bash deploy/scripts/stop_all.sh && bash deploy/scripts/start_all.sh
   bash deploy/scripts/health_check.sh
   ```
2. 校验备用 Nginx 与客户端信任链。Windows 看板、大屏使用 `https://hotel.lan/` 和 `/screen`，A 通过 `wss://hotel.lan/ws/robot` 鉴权。经批准的 SSH 本地转发仅向回环提供明文端点。核对心跳、白名单同步及互斥锁后再恢复业务，现场记录切换时长。断网时不承诺云端语音可用。

### 4.3 关停与紧急接管原则
- 若本体出现异常移动或失联，**第一时间使用原厂遥控器 / 硬件急停接管**，禁止用关闭网页、断开 SSH 或杀进程代替急停。
- 正常撤场先确认本体停稳，再依次关闭 A 客户端、转发隧道、手机和大屏。最后由原管理器停服，脚本托管时执行 `bash deploy/scripts/stop_all.sh`。

### 4.4 M11 本机全链路编排与赛前自检入口
控制机统一通过 `hotelctl.cmd` 管理（默认安全 `observe`，严禁未监护解锁运动）：
- **A-Live 编排（`live-a`）**：`hotelctl.cmd live-a init-env` 初始化私有 `runtime/hotelctl/live-a.env`；`build-bridge` / `deploy-bridge --dry-run` 构建并预演上传 HDU Bridge `.pyz`；`start` 默认以 `observe` 模式启动（真机运动必须显式 `--mode live --allow-live-motion --bindings <path>` 且有人现场监护可随时硬件急停）；`status` / `health` / `stop` 查看与安全停止。
- **11 点位标定与只读自检（`bindings`）**：`hotelctl.cmd bindings init-template --map-id <id> --out <runtime或仓库外路径>` 生成防入库模板；现场逐点 `capture --poi <poi_id> --out <path>`；`validate <path>` 校验完整性/间距/在线 `map_id`；`stack-check --json` 执行 6 项只读全链路自检。
- **四端真协议闭环彩排（`live-rehearse`）**：`hotelctl.cmd live-rehearse --json` 在隔离回环环境中串联真实 `Hub+C`（`MOCK_ROBOT_ENABLED=false`）、真实 `B`（禁 `receiver`）、真实 `Bridge`（临时端口工厂）、真实 `LiveController` 与真实 `D` 回调跑通 6 主线。
- **云端候选与契约核验（`cloud-sync`）**：`hotelctl.cmd cloud-sync --json` 离线构建校验 Hub+C `/hotel/` 候选包、回退阻断与双向隧道/WSS 契约（不自动部署生产）。
