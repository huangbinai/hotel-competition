# 04 · 比赛验收任务板（M9/M11 已收口 · M10 核心礼仪与语音包已签收）

> 2026-12-24。酒店事实以 `knowledge/` 内官方 FAQ（85 条）和酒店原始资料为准，按[正式 120 题](../modules/module_d_dialogue/02_云端知识库备份/eval_dataset_120.csv)验收。资料冲突或缺项单列，不补写服务承诺。保留现有安全兜底，不扩展衍生场景，不重复已通过的测试。

| 阶段 | 验收结果与下一步 |
| --- | --- |
| M9.1–M9.2 · 接通 | **已完成**。主运行机为本机 Windows 纯云端 CAG（`hotelctl.cmd local-d`），`HOTEL_SKILL_ISOLATION=true`。[中文首轮与动作隔离](22-PLATFORM-ASR.md#3-m92-真机首轮对话)通过 |
| M9.3 · 知识库 | **已完成并切纯云端 CAG**。现行正式方案使用全量汇编 `config/hotel_knowledge_full.md`（`inline_context`）直塞前缀缓存（原 RAGFlow 路线已彻底退场）。[记录](22-PLATFORM-ASR.md#4-m93-专库实测) |
| M9.4 · 四语与专名 | **阶段通过，跨轮补测后 5/5**。沿用①中文和③日语前台，②英语设施、④韩语前台、⑤由拳包厢均由现场确认。⑤触发纠错，答出由拳包厢和 13 楼，未提云顶。仍有句中切段，④首次未完整播完，补测未命中快速路由。[真机记录](22-PLATFORM-ASR.md#5-m94-真机记录) |
| M9.5 · 首音 | **已完成（达标 ≤ 2 秒）**。2026-12-23 切国内高速多语言音色、分句流式恢复、`bigmodel_async` 非阻塞收尾与启动预热后，真机 HDU `commit→emit` 实测英语 `1.58 s`、中文 `1.64–1.93 s`、日语 `1.75–1.91 s`（前缀缓存 `95%–99%`），详见 [22-PLATFORM-ASR.md](22-PLATFORM-ASR.md#6-首音与-m9-收口评测) |
| M9.6 · 正式评测 | **已按「纯文本全量 + 真机抽测」正式收口**。固定基线 `84dd95a` 实测官方 120 题 `118/120`（98.3%，安全专项 `12/12`）、刁钻 60 题 `54/60`（90.0%）、四语均衡 120 题语义 `120/120`（100%），并同步收口时间核对与四语带路确认补丁、清理 12 份退役旧稿，不再续跑真机 120 题，详见 [22-PLATFORM-ASR.md](22-PLATFORM-ASR.md#6-首音与-m9-收口评测) |

## M10 · A 模块真机执行能力补齐（与 M9 解耦并行）

> 2026-12-23 立项。M10 不依赖 M9.5/M9.6 完成，继续保持 `HOTEL_SKILL_ISOLATION=true` 与 `da2df29` 原包（`modules/module_a_nav/nanhu_nav/hdu/{readonly,mapdesk,trial}/SHA256SUMS`）零改动。挑战 3 物理梯控执行不在本轮范围（保留现有楼层白名单同步与本机硬拦截）。

| 阶段 | 执行会话 / 独占文件 | 状态与范围 |
| --- | --- | --- |
| M10.0 · 契约冻结 | `main`（已完成） | **已完成**。冻结[内部桥接契约](../contracts/hdu_live_bridge.md)与共享接口 [interfaces.py](../modules/module_a_nav/live/interfaces.py)，清理旧 4 路 worktree，采用单分支零文件重叠 3 路并行 |
| M10.1 · `Codex-1`（HDU 只读探针） | `modules/module_a_nav/live/hdu_probe.py`、`tests/test_m10_hdu_probe.py`、`runtime/reports/m10-hdu-probe.json` | **已完成**。真机 `a3u-test-robot` 只读实测完成：确认 `127.0.0.1:18739` 空闲、`clearance_2m_ready=true`（`/perception/pcl_filtered_body`，`pelvis_link`，9.75 Hz）、62 动作/25 表情/10 舞蹈（`dance_name`），`RcEmoticonPlayerService` / `RcMotionPlayerService` 仅暴露 ROS 2 `RosRpcWrapper` |
| M10.2 · `Codex-2`（HDU Bridge） | `modules/module_a_nav/live/hdu_bridge.py`、`modules/module_a_nav/live/package_bridge.py`、`tests/test_m10_hdu_bridge.py` | **已完成**。HDU Python 3.11.2 零依赖回环桥接 `.pyz` 完成真机 `observe_only` 联调：health/telemetry（`1F` 位姿、双槽 `[100,100]`、充电、`PASSIVE`）/clearance（`1.4651m`, `CLEARANCE_BLOCKED`）/lease/403 门禁全部通过，临时进程已停清且 `18739` 已释放 |
| M10.3 · `Codex-3`（控制机 Live 执行层 + AimDK 驱动） | `modules/module_a_nav/live/{bridge_client.py,nav_executor.py,aimdk_actions.py,controller.py,__main__.py,resource_map.json}`、`tests/test_m10_live_control.py` | **已完成**。适配 `PncServiceState_*` 与 `TTSStatusType_*` 真机枚举、回填 `resource_map.json`（禁 `161`/`162`、`apology` 表情留 `null`、`step_back_privacy` 严格静止复核），单测全绿 |
| M10.4 · Wave 2 合流与端到端回归 | `tests/test_m10_e2e_integration.py`、`main` | **已完成**。真实 `BridgeServer ↔ BridgeClient ↔ LiveController` 端到端回环验证通过（含 observe_only 门禁、PNC 去程+双帧停稳+自动返航、TTS、dance 2m 净空拦截与放行、隐私手势、硬急停锁存） |
| M10.5 · 现场监护真机验收与安全边界（2026-12-24） | `modules/module_a_nav/live/{hdu_bridge.py,resource_map.json,ros_rpc.py,package_bridge.py}`、`tests/test_m10_*.py` | **核心礼仪与语音包正式签收（M10 全套 473 passed）**。① **已真机通过**：`AlertChannel` / `MotionControlMotionInfoChannel` 真实 `.so` 描述符解码（`ALERTS_UNAVAILABLE` 清零）；持续 HTTP 轮询 ≤ `0.178–0.191 Hz`（全程 0 新增 HDS 告警）；**L1 静止 TTS 闭环**（带后缀 `trace_id` 捕获 `Playing → NOTInQue` 自动判 `FINISHED` 并释放通道，零 `STOP_FAILED`）；**L2 `PlayMotion` + `StopMotion` 礼仪动作包**：`hand_heart`（`v31_heart_pose`，5.3s，自然完成 + 2s 中停）、`wave_hands`（`v32_danhui_Skeleton0_ta`，6.9s，自然完成，最小净空 `2.307m`）、`bow_welcome`（`v31_jugongzhixie2_Skeleton1`，12.1s，自然完成，最小净空 `3.189m`）、`checkin_gesture.wave_hands`（2.5s 中停，ROS `40ms` 内确认 `motion_running=false`）；`checkin_gesture.apology` 复用已验鞠躬资源与 `step_back_privacy` 严格静止保护均回归通过；**双点云净空对比**确认主路 `/perception/pcl_filtered_body`（`r>0.35m, z∈[0.1,2.0]m`）在三项动作 213 帧中 100% 有效且 0 个 `<2m` 误报点，备选 `/perception/lidar_perception/filtered` 在该高度带内无有效点（不替换主路）。② **暂缓边界**：不再推进 `SelectDanceType` 中途软件停舞（原厂 `StopMotion`/`SetMotionInterrupt` 均返回 `0xFF0001`），暂缓舞蹈真机放行；此前短舞 0.351m 近点本轮未复现，保留记录。③ **待验**：真机导航（短距单点 / 酒店实地 11 点位 PNC 闭环）与云端 Hub + 店长端看板真机联调。 |

## M11 · 全链路联调与赛前闭环（Wave 1 三路零重叠并行）

> 2026-12-24 立项。在 M9 收口与 M10.5 核心礼仪/语音包签收基线上，打通 D（本机语音）↔ Hub+C（中枢与看板）↔ B（PMS）↔ A（M10 Live）统一编排、11 点位标定与自检、四端真协议 6 主线闭环及云端共享站候选包同步准备。保持 `HOTEL_SKILL_ISOLATION=true`、`da2df29` 原包与 `SelectDanceType` 暂缓边界不变，不做自动发生产。

| 阶段 | 执行会话 / 独占文件 | 状态与范围 |
| --- | --- | --- |
| M11.0 · 契约冻结 | `main`（已完成） | **已完成**。冻结 [m11_live_orchestration.md](../contracts/m11_live_orchestration.md) 与 3 路零文件重叠边界（`Codex-1` / `Codex-2` / `Codex-3`） |
| M11.1 · `Codex-1`（控制机 A-Live 编排器） | `deploy/scripts/live_robot.py`、`tests/test_m11_live_robot.py` | **已完成（87 passed）**。实现 `init-env` / `build-bridge` / `deploy-bridge` / `start`（默认 `observe`，`live` 双门禁）/ `stop` / `status` / `health`，令牌掩码、SSH 参数、冻结 `live-a-state.json` 与停止归属校验全部覆盖 |
| M11.2 · `Codex-2`（11 点位标定与只读自检） | `deploy/scripts/live_bindings.py`、`tests/test_m11_live_bindings.py` | **已完成（53 passed）**。实现 `init-template` / `capture` / `validate` / `stack-check`（含防入库护栏、模板与 `<0.05m` 间距拦截、`map_id` 校验、6 项只读核验与脱敏） |
| M11.3 · `Codex-3`（四端真协议回归与云端同步核验） | `deploy/scripts/live_e2e_rehearsal.py`、`deploy/scripts/cloud_sync_check.py`、`tests/test_m11_live_e2e.py`、`tests/test_m11_cloud_sync.py` | **已完成（14 passed，6/6 主线闭环，ZIP `3033b6ff439b`）**。真实 `Hub+C`（`MOCK_ROBOT_ENABLED=false`）+ 真实 `B`（无 `receiver`）+ 真实 `Bridge`（回环临时端口工厂）+ 真实 `LiveController` + 真实 `D` 回调 6 主线闭环通过；`cloud_sync_check` 确认 `production_deployed=false` 且保留 M8.32 回退 4 项阻断记录 |
| M11.4 · Wave 2 合流与全量回归 | `deploy/scripts/hotelctl.py`、`tests/test_m11_hotelctl_integration.py`、`docs/04-TASK-BOARD.md`、`docs/05-REHEARSAL-CHECKLIST.md` | **已完成（`hotelctl test` 全绿）**。已将 `live-a` / `bindings` / `live-rehearse` / `cloud-sync` 接入 `hotelctl.cmd`（透传 Windows `PROGRAMDATA`/`USERNAME`/`USERDOMAIN`），补齐跨路集成测试。全量回归 `2,057 passed`（28 warnings、94 subtests）、对话 `32/32`、回调 PASS、`rehearsal` `6/6`、前端 `52 passed`、三次构建及 `git diff --check` 全绿 |
| M11.5 · 现场监护实机联调（1224 地图 + 云端共享站） | `modules/module_a_nav/live/{bridge_client.py,controller.py,hdu_bridge.py}`、`deploy/scripts/live_robot.py`、`tests/test_m10_{hdu_bridge,live_control}.py`、`tests/test_m11_live_robot.py` | **核心全链路真机签收**。① **只读 + 云端四端**：`local-d` 双向隧道（`18080→8080` / `18765→8765`）反向静音/恢复实测通过（`proactive_muted: True ↔ False`），公网 `https://mozai.sparkrobot.cloud/hotel/api/health` 确认 `robot.online=true`、`pms.online=true`、`db_ok=true`；② **修复 3 个实战 Bug**：`BridgeClient` 默认超时升至 `1.5s` 且 `LiveController._refresh()` 瞬时超时不清空 `<1s` 缓存、`Bridge._tts()` 向 `PlayTTS` 剔除上游拒收的 `lang`/`speed`（真机带 `lang="zh", speed=1.0` 播报 `FINISHED`）、`REMOTE_START` 自动加载 ROS 2/AimRT 环境与自有 `rpc_routes.json`；③ **真机净空硬保护**：距障碍 `1.125m` 下发 `wave_hands` 被硬拦截返回 `CLEARANCE_BLOCKED`；④ **1224 地图（`1798096422152`）云端 Hub → 真机 PNC 自动往返 + OTA 闭环**：任务 `nav_d_12d89b8944764501` 全链路 `STARTED → ARRIVED(front_desk) → RETURNING_ORIGIN → ARRIVED(welcome_origin, succeeded)`（最终 `(-0.97, 0.36)`, `yaw=-0.0001`, 距原点 `0.19m`, 0 告警），OTA `/api/screen/state` 切 `SHOW_OTA_QR`。**仍待现场**：酒店实地 11 点位全量标定与舞蹈软件停舞暂缓边界不变 |

## M12 · 到点交互优化与云端共享站发布（2026-12-24）

| 阶段 | 提交 / 目标 | 状态与验收证据 |
| --- | --- | --- |
| M12.1 · 自然礼貌带路确认与真人语音闭环 | `8aeba05`（`guide_confirmation.py`） | **已真机通过**。放宽常见礼貌前缀/后缀确认口令（如「好的，确认去前台」「好的，去前台」「嗯，确认去前台吧」及 EN/JA/KO 等价表达），保持纯泛确认/疑问/否定/引用/错目标拦截；`193 passed`、`dialogue_rehearsal` `32/32`。真机语音任务 `nav_d_d9462abbfed24a92` 完成往返闭环（`16:04:55` 语音 → `16:05:16` 到达 `front_desk` → `16:05:37` 返回 `welcome_origin`，0 告警） |
| M12.2 · 到点播报停留与 Hub 自动触发 OTA | `45df8af`（`hub/a_ws_gateway.py`、`backend/main.py`、`live/{nav_executor,controller,__main__}.py`） | **已完成并离线闭环**。Hub 在非原点 `ARRIVED` 自动触发 `nav_arrived` OTA 通知；A-Live CLI 默认 `--return-dwell-sec 4.0` 并在返航前尽最大努力播报「已到达{poi_name}，祝您一切顺利，我先返回迎宾位了。」；`test_m11_arrival_ux.py` `4 passed`、`live_e2e_rehearsal` `6/6 PASS`（`ota_initiator: "hub_on_nav_arrived"`、`background_errors: []`）。另核实本台 A3-Ultra V3.3.23 的 `RcEmoticonPlayerService` 无厂商 SERVER 节点，`ros_rpc.py` 维持 fail-closed |
| M12.3 · Hub+C 云端共享站正式发布 | `45df8af` → `https://mozai.sparkrobot.cloud/hotel/` | **已发布并公网验收 7/7 通过**。候选包 ZIP SHA-256 `e100e678a76c96f30cf451408f11f359bd368e14d2a40327e6a38cb0ea1de3c8` 双次构建逐字节复核一致；切换前在 `/opt/white-dew/hotel-competition/runtime/recovery-20261224-163744` 完成源码、`dist/` 与 `hub_c.sqlite3` 在线快照备份（`PRAGMA integrity_check=ok`）；原子更新 25 项后端/契约（相对现网实际变更 3 项：`contracts/poi_catalog.json`、`hub/a_ws_gateway.py`、`modules/module_c_dashboard/backend/main.py`）与 9 项前端 `dist/` 文件，34/34 磁盘 SHA-256 一致；仅重启 `hotel-hub-c.service`（PID `3614022 → 3997960`，`NRestarts=0`），`hotel-pms-server.service`（PID `1429589`）与 `x2-nginx.service`（PID `1953305`）未触碰。公网 `/hotel/api/health`、`/hotel/`（`no-store` 与 HTML 哈希一致）、4 项引用静态资源哈希、`/hotel/screen` 与 `/hotel/api/screen/state`、未授权 `/hotel/api/dashboard/summary` `401`、外部 `/hotel/api/hub/events/dialogue` `403` 及魔仔 `/` `200` 均通过。待机器人充电完成后可复测新版到点播报 + 4s 停留 + 自动 OTA 二维码 |

[M0–M8 历史记录](archive/04-TASK-BOARD-M0-M8.md) · [首音实测](archive/16-AUDIO-EVIDENCE.md) · [评测记录](archive/18-QA-WINDOW.md)
