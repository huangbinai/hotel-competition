# M11 全链路编排与联调契约 (`m11_live_orchestration` v1.0)

> **Scope**: M11 全链路联调与赛前闭环（D 本机语音 ↔ Hub+C 中枢与看板 ↔ B PMS ↔ A M10 Live）。  
> **Baseline**: 基于 `main`（M9 已收口 + M10.5 核心礼仪与语音包已签收）。  
> **Ownership**: 本契约冻结 3 路零文件重叠并行边界（`Codex-1` / `Codex-2` / `Codex-3`），Wave 2 由主指挥合流接入 `deploy/scripts/hotelctl.py` 并跑全量 `hotelctl test`。

---

## 1. 范围与安全硬红线

1. **语音动作隔离红线不变**：模块 D 继续强制 `HOTEL_SKILL_ISOLATION=true`。语音带路统一走 `guide_confirmation` → `hub_bridge` → Hub `/api/hub/events/nav-request` → Hub 全局互斥锁 → A `cmd.goto_poi`，严禁绕过 Hub 直接让灵心调用动作技能。
2. **只读与原包保护**：严禁修改 `da2df29` 原包（`modules/module_a_nav/nanhu_nav/hdu/{readonly,mapdesk,trial}/SHA256SUMS`）、`modules/module_b_pms/` 核心源码、`docs/reference/`，以及本阶段冻结的 `modules/module_a_nav/live/*` 与 `hub/*`。
3. **机密与隐私隔离**：`.env`、API Key、令牌（`HOTEL_HDU_BRIDGE_TOKEN`、`ROBOT_DEVICE_TOKEN`、`HUB_INGEST_TOKEN`）、SQLite 运行库、真实酒店地图与 `bindings.json` 严禁提交至 Git，日志与 CLI 输出一律脱敏/掩码。
4. **尊重 M10.5 真机安全边界**：`SelectDanceType` 中途软件停舞（`StopMotion` / `SetMotionInterrupt`）原厂返回 `0xFF0001`，本轮**继续暂缓舞蹈真机放行**；P2 节目单与真机联调使用已签收的 `PlayMotion` 礼仪包（`wave_hands`、`bow_welcome`、`hand_heart`）+ TTS + `checkin_gesture`（其中 `step_back_privacy` 严格静止保护）。
5. **明确不在 M11 范围**：HDU `RosRpcWrapper` 表情适配、`lan_fallback` 3 分钟现场热切演练、自动部署至生产服务器。
6. **编码规范**：全仓库文本强制 LF（`\n`）换行符，兼容 Windows PowerShell 5.1。

---

## 2. Lane 1 契约（`Codex-1`）：控制机 A-Live 编排器

- **独占文件**：
  - `deploy/scripts/live_robot.py`
  - `tests/test_m11_live_robot.py`
- **隔离约束**：严禁导入或修改 `deploy/scripts/hotelctl.py` 与 `deploy/scripts/local_dialogue.py`（仅允许只读读取 `runtime/hotelctl/local-d-state.json` 关联显示状态）。
- **运行时文件（均位于 `runtime/hotelctl/`，不入 Git）**：
  - 私有环境文件：`live-a.env`
  - 锁/状态/停止/日志：`live-a.lock`、`live-a-state.json`、`live-a.stop`、`live-a-tunnel.stop`、`live-a.log`
- **`live-a.env` 键与默认值**：

| 键名 | 默认值 | 说明 |
| --- | --- | --- |
| `HOTEL_HDU_SSH_HOST` | `a3u-test-robot` | HDU SSH 别名 |
| `HOTEL_HDU_REMOTE_DIR` | `/tmp/nanhu-m10-bridge` | HDU 用户可写临时目录，严禁写入系统目录或 `da2df29` |
| `HOTEL_HDU_BRIDGE_PORT` | `18739` | 固定回环端口（严禁占用 `18734`/`18738`/`8080`） |
| `HOTEL_HDU_BRIDGE_TOKEN` | `""` | 可选；CLI 输出必须掩码 |
| `HOTEL_HDU_POINTCLOUD_TOPIC` | `/perception/pcl_filtered_body` | M10.5 已验主路点云话题 |
| `HOTEL_HDU_ROBOT_FRAME` | `pelvis_link` | 点云坐标系 |
| `ROBOT_HUB_URL` | `ws://127.0.0.1:18080` | 跨机必须为 `wss://` |
| `ROBOT_DEVICE_ID` | `a3u-nanhu-01` | 设备 ID |
| `ROBOT_DEVICE_TOKEN` | `""` | 启动控制器必填；CLI 输出必须掩码 |
| `HOTEL_A_BINDINGS_PATH` | `""` | 可选本机路径；`--mode live` 时必填 |

- **子命令（`argparse(..., allow_abbrev=False)`）**：
  - `init-env [--force]`：初始化私有 `runtime/hotelctl/live-a.env`（安全权限，默认不覆盖已有文件）。
  - `build-bridge [--out-dir <dir>]`：调用 `modules.module_a_nav.live.package_bridge.build`，输出 `.pyz` 路径与 SHA-256。
  - `deploy-bridge [--ssh-host <alias>] [--remote-dir <dir>] [--dry-run]`：构建 `.pyz` 与 `SHA256SUMS`，通过 `scp` 传至用户可写远端目录并校验远端 SHA-256；严禁改动 HDU 系统配置/Python 或 `da2df29`。
  - `start [--mode observe|live] [--allow-live-motion] [--bindings <path>] [--ssh-host <alias>] [--hub-url <url>] [--no-remote-bridge] [--no-tunnel]`
    - **安全门禁**：默认 `observe`（远端桥接不加 `--allow-motion`，`LiveController --mode observe`）；`--mode live` 必须同时显式传入 `--allow-live-motion` **且**提供通过 `modules.module_a_nav.live.nav_executor.validate_bindings` 校验的 `--bindings`（或 `HOTEL_A_BINDINGS_PATH`）。
    - **SSH 隧道参数**：`ssh -N -L 127.0.0.1:18739:127.0.0.1:18739 -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 <host>`。
    - 原子写入 `runtime/hotelctl/live-a-state.json`。
  - `stop [--stop-remote-bridge]`：仅停止本编排器托管的 `LiveController` 与 SSH 隧道（基于 run/PID 跟踪）；可选停止本编排器托管的远端桥接 PID；严禁误杀无关进程或触碰 `18734`/`18738`/`8080`。
  - `status [--json]`：汇总托管 A-Live 状态、可选桥接健康/净空摘要及只读 `local-d-state.json` 联动状态。
  - `health [--bridge-url http://127.0.0.1:18739] [--json]`：查询 `GET /api/v1/health`、`GET /api/v1/telemetry`、`GET /api/v1/clearance`（按需携带 `X-Bridge-Token`，不泄露令牌明文）。

- **冻结的 `runtime/hotelctl/live-a-state.json` 结构**（供 `Codex-2` `stack-check` 只读消费）：

```json
{
  "run_id": "<hex>",
  "status": "running|stopped|degraded",
  "mode": "observe|live",
  "allow_live_motion": false,
  "ssh_host": "a3u-test-robot",
  "bridge_url": "http://127.0.0.1:18739",
  "hub_url": "ws://127.0.0.1:18080",
  "device_id": "a3u-nanhu-01",
  "bindings_path": null,
  "controller_pid": null,
  "tunnel_pid": null,
  "started_at": "2026-12-24T13:00:00+08:00",
  "updated_at": "2026-12-24T13:00:00+08:00"
}
```

---

## 3. Lane 2 契约（`Codex-2`）：11 点位标定与全链路只读自检

- **独占文件**：
  - `deploy/scripts/live_bindings.py`
  - `tests/test_m11_live_bindings.py`
- **隔离约束**：严禁导入 `deploy/scripts/live_robot.py`；涉及状态或配置时直接只读读取 `runtime/hotelctl/live-a-state.json`、`runtime/hotelctl/live-a.env`、`runtime/hotelctl/local-d-state.json` 与模块 D `.env`。
- **子命令（`argparse(..., allow_abbrev=False)`）**：
  - `init-template --map-id <id> --out <path> [--pnc-path <path>] [--overwrite]`
    - 从 `contracts/poi_catalog.json` 读取全部 11 个标准 POI。
    - **防入库护栏**：拒绝写入 Git 跟踪的源码目录（如 `contracts/`、`modules/`、`hub/`、`deploy/`、`docs/`、`tests/`），仅允许写入 `runtime/` 下或仓库根目录之外的路径。
    - 输出符合 `validate_bindings` 结构的模板 JSON，且每个 POI 使用 `"source": "uncalibrated_template"`、`id: 1..11`、`x=0.0, y=0.0, yaw=0.0`（保证原始模板在未标定前无法意外通过 `validate` / live 预检）。
  - `capture --poi <poi_id> --out <path> [--bridge-url http://127.0.0.1:18739] [--source live_capture] [--id <id>] [--pnc-path /rpc/aimdk.protocol.PncService/PlanningNaviToPose2D] [--token-env HOTEL_HDU_BRIDGE_TOKEN] [--reset-map]`
    - 通过 `BridgeClient.telemetry()` 读取实时位姿（可选从指定环境变量读取 `X-Bridge-Token`，不打印令牌）。
    - 强制校验 `ok is True`、`localization_ok is True`、有效 `map_id`、`pose.floor == "1F"`、有限 `x/y/yaw`。
    - 原子创建或更新 `--out`（同样拒绝写入仓库源码目录），已有文件时强制校验 `map_id` 一致（除非显式 `--reset-map`）。
    - 写入 `source`（默认 `"live_capture"`）、`id`、`x`、`y`、`yaw`、`map_id`、`floor: "1F"`。
  - `validate <path> [--bridge-url <url>] [--allow-template] [--json]`
    - 调用 `modules.module_a_nav.live.nav_executor.load_bindings` + `validate_bindings`。
    - 默认拒绝任何 `"source": "uncalibrated_template"` 的 POI（仅 `--allow-template` 放行）。
    - 检查不同 POI 的 `(x, y)` 间距（`< 0.05m` 时默认报错，仅 `--allow-template` 放行/降级）。
    - 若传入 `--bridge-url`，在线校验 `live.map_id == bindings.map_id` 且 `pose.floor == "1F"`。
  - `stack-check [--hub-url <url>] [--bridge-url <url>] [--bindings <path>] [--live-a-state <path>] [--local-d-state <path>] [--d-env <path>] [--json]`
    - 严格只读、零运动、零机密明文输出。
    - 返回结构化 JSON：`{"ok": bool, "summary": {...}, "checks": [{"name": str, "status": "pass|warn|fail|skip", "detail": ...}]}`。
    - 必须覆盖 6 项检查：
      1. `poi_catalog_sync`：`contracts/poi_catalog.json` 与 `modules/module_a_nav/nanhu_nav/nanhu/navigation/poi_catalog.json` 字节一致且为 11 个标准 POI。
      2. `da2df29_integrity`：核验 `modules/module_a_nav/nanhu_nav/hdu/{readonly,mapdesk,trial}/SHA256SUMS`。
      3. `module_d_isolation`：若 D `.env` 存在，核验 `HOTEL_SKILL_ISOLATION=true`、`HOTEL_KB_PROVIDER=inline_context`、`OTA_SCREEN_HOST=127.0.0.1` 及回环 hook URL（不打印密钥）；若 `local-d-state.json` 存在一并汇总。
      4. `module_a_bindings`：若传入 `--bindings` 或 `live-a-state.json` 中存在 `bindings_path`，执行绑定校验。
      5. `module_a_bridge`：若传入 `--bridge-url` 或 `live-a-state.json` 处于 `running`，查询 `/api/v1/health`、`/api/v1/telemetry`、`/api/v1/clearance`。
      6. `hub_health`：若传入 `--hub-url`，查询 `GET <hub_url>/api/health`。
    - 无 `"fail"` 项返回退出码 `0`，存在 `"fail"` 返回 `1`。

---

## 4. Lane 3 契约（`Codex-3`）：四端真协议 6 主线闭环与云端同步核验

- **独占文件**：
  - `deploy/scripts/live_e2e_rehearsal.py`
  - `deploy/scripts/cloud_sync_check.py`
  - `tests/test_m11_live_e2e.py`
  - `tests/test_m11_cloud_sync.py`
- **隔离约束**：严禁修改 `rehearsal_smoke.py`、`hotel_release.py`、`deploy_preflight.py`、`verify_offline.py`、`hotelctl.py`、`hub/*`、`modules/*`。
- **`deploy/scripts/live_e2e_rehearsal.py`**：
  - 在隔离回环环境中串联真实协议栈（支持 `--json`，全通过退出码 `0`）：
    - 真实 `Hub + Module C` FastAPI/Uvicorn（临时回环端口，**`MOCK_ROBOT_ENABLED=false`**）。
    - 真实 `module_b_pms` HTTP Server（临时回环端口，**严禁启 `receiver`**）。
    - 真实 `modules.module_a_nav.live.hdu_bridge.BridgeServer`（接可控 Fake 上游机器人 RPC + 真实 `ClearanceSensor` PointCloud2 注入）。由于原 `BridgeServer` 生产默认硬绑 `127.0.0.1:18739`，不得修改 `hdu_bridge.py`：可在彩排脚本内提供安全回环子类/工厂（仅绑定 `127.0.0.1:0` 临时端口并复用 `Handler`/`Bridge.watchdog`）避免端口冲突。
    - 真实 `LiveController`（`mode="live"` + 真实 `BridgeClient` + `NavExecutor` + `AimdkActionDriver` + `resource_map.json`），经真实出站 WebSocket 连入 Hub `/ws/robot?device_id=...`。
    - 真实模块 D 组件：`GuideConfirmation` + `HubBridge` + `create_hotel_callbacks`（临时回环端口，`HOTEL_SKILL_ISOLATION=true`）。
  - 必须完整覆盖 6 条赛题主线：
    1. **Track 1（四语问答 + 带路确认 + OTA）**：D `GuideConfirmation` offer → confirm → `HubBridge` 投递 `/api/hub/events/nav-request` → Hub 下发 `cmd.goto_poi` 至 `LiveController` → PNC 去程 + 双帧停稳 + 自动返航 `welcome_origin` → D `/api/event/service_completed` → Hub `/api/screen/state` 切 `SHOW_OTA_QR`；同时验证未确认/拒绝/纯咨询不派发导航。
    2. **Track 2（11 点位带路 + 取消返航 + 低电拦截）**：带路半途取消返航原点，及低电量（`<20%`）触发 `LOW_BATTERY` 拦截。
    3. **Track 3（挑战 1 B PMS 派单 + P1 耗材预警）**：真实 B Server VIP 派单 → Hub 在 SLA 内 `claim`/`ack`，仅出现脱敏称呼（无完整姓名/手机号/身份证号），耗材预警只读可见。
    4. **Track 4（挑战 2 自助入住 FSM + 手势 + 升级告警）**：`checkin_fsm` 驱动 `LiveController` `checkin_gesture`（验证 `step_back_privacy` 严格静止、`wave_hands`/`apology` 复用已验 `PlayMotion` 资源）和 D `/api/event/checkin_fsm`；连续 2 次失败升 `front_desk_assist` 告警；正常完成触发 OTA 亮码。
    5. **Track 5（挑战 3 楼层白名单同步 + 本机硬拦截）**：`PUT /api/whitelist/floors` 同步至 `LiveController` SQLite journal；未授权楼层本机拦截 `WHITELIST_BLOCKED`。
    6. **Track 6（挑战 4 + P2 礼仪节目单 + 2m 净空保护 + D 演出静音 + 急停锁存）**：使用 M10.5 已验 `PlayMotion`（`wave_hands`、`bow_welcome`、`hand_heart`）+ TTS 锁 P2 互斥锁、调用 D `/api/control/mute_proactive` 静音并在结束后恢复；`<2m` PointCloud2 拦截 `check_clearance_2m`/`play_dance`（`CLEARANCE_BLOCKED`）；急停立即取消任务并在 Bridge 锁存硬急停。
- **`deploy/scripts/cloud_sync_check.py`**：
  - 纯本地/离线核验工具，**严禁自动发布生产或对线上服务器执行写操作**。
  - 支持 `--out-dir <path>`（可选，默认使用临时目录或校验不污染仓库）与 `--json`：
    1. 复用 `hotel_release.candidate()`（或调用 `hotel_release.py`）校验当前 `HEAD` 可构建确定性 Hub+C `/hotel/` 候选包并通过旧库 ASGI 冒烟；并运行/报告 `rollback-check`。
    2. 统计相对 `hotel_release.BASE`（M8.32 基线）的 `added` / `modified` / `unchanged` 文件清单，并确认全部交付源码为 LF 换行。
    3. 复用 `deploy_preflight` 只读检查函数核对 `.env.example`、`modules/module_d_dialogue/03_hotel_agent_sdk/.env.example`、`deploy/nginx/hotel-shared-project.locations.review`、`deploy/systemd/hotel-{hub-c,pms-server}.service.example` 中的本机 D 双向隧道（`18080→8080`、`18765→8765`）与 A-Live 出站 WSS（`wss://<domain>/hotel/ws/robot`）契约一致性。
    4. 输出明确报告（必须含 `"production_deployed": false`、候选 ZIP SHA-256、rollback blockers、文件变更统计与契约检查明细）。

---

## 5. Wave 1 / Wave 2 协作矩阵

| 阶段 | 执行方 | 独占文件 | 交付与验收 |
| --- | --- | --- | --- |
| M11.0 | 主指挥 | `contracts/m11_live_orchestration.md`、`docs/04-TASK-BOARD.md` | 冻结契约与 3 路边界，提交基线 |
| M11.1 | `Codex-1` | `deploy/scripts/live_robot.py`、`tests/test_m11_live_robot.py` | 控制机 A-Live 编排器 + 完整单测 |
| M11.2 | `Codex-2` | `deploy/scripts/live_bindings.py`、`tests/test_m11_live_bindings.py` | 11 点位标定/校验 + 6 项只读自检 + 完整单测 |
| M11.3 | `Codex-3` | `deploy/scripts/live_e2e_rehearsal.py`、`deploy/scripts/cloud_sync_check.py`、`tests/test_m11_live_e2e.py`、`tests/test_m11_cloud_sync.py` | 四端真协议 6 主线闭环 + 云端候选同步核验 + 完整单测 |
| M11.4 | 主指挥（Wave 2） | `deploy/scripts/hotelctl.py`、`docs/04-TASK-BOARD.md`、`docs/05-REHEARSAL-CHECKLIST.md` | 审查合流 3 路，接入 `hotelctl` 子命令（`live-a`、`bindings`、`live-rehearse`、`cloud-sync`），跑通全量 `hotelctl test` |
