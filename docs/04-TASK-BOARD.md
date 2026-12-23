# 04 · M9 比赛验收任务板

> 2026-12-23。酒店事实以 `knowledge/` 内官方 FAQ（85 条）和酒店原始资料为准，按[正式 120 题](../modules/module_d_dialogue/02_云端知识库备份/eval_dataset_120.csv)验收。资料冲突或缺项单列，不补写服务承诺。保留现有安全兜底，不扩展衍生场景，不重复已通过的测试。

| 阶段 | 验收结果与下一步 |
| --- | --- |
| M9.1–M9.2 · 接通 | **已完成**。主运行机为本机 Windows 纯云端 CAG（`hotelctl.cmd local-d`），`HOTEL_SKILL_ISOLATION=true`。[中文首轮与动作隔离](22-PLATFORM-ASR.md#3-m92-真机首轮对话)通过 |
| M9.3 · 知识库 | **已完成并切纯云端 CAG**。现行正式方案使用全量汇编 `config/hotel_knowledge_full.md`（`inline_context`）直塞前缀缓存（原 RAGFlow 路线已彻底退场）。[记录](22-PLATFORM-ASR.md#4-m93-专库实测) |
| M9.4 · 四语与专名 | **阶段通过，跨轮补测后 5/5**。沿用①中文和③日语前台，②英语设施、④韩语前台、⑤由拳包厢均由现场确认。⑤触发纠错，答出由拳包厢和 13 楼，未提云顶。仍有句中切段，④首次未完整播完，补测未命中快速路由。[真机记录](22-PLATFORM-ASR.md#5-m94-真机记录) |
| M9.5 · 首音 | **目标 ≤ 2 秒**。②④⑤完整回答轮次的 HDU 最终转写至首包分别为 2,467、1,402、1,763 ms。优先查英语首包和韩语路由，唤醒到扬声器可辨首音仍待实测 |
| M9.6 · 正式评测 | **准备就绪，正式计分 0/120**。已核对 120 个不同题号，中文 105 题，英日韩各 5 题。固定题集、模型、纠错规则和 `config/hotel_knowledge_full.md` 摘要，独立记录首次结果与重试，逐题人工评分。目标 ≥ 108/120（90%） |

## M10 · A 模块真机执行能力补齐（与 M9 解耦并行）

> 2026-12-23 立项。M10 不依赖 M9.5/M9.6 完成，继续保持 `HOTEL_SKILL_ISOLATION=true` 与 `da2df29` 原包（`modules/module_a_nav/nanhu_nav/hdu/{readonly,mapdesk,trial}/SHA256SUMS`）零改动。挑战 3 物理梯控执行不在本轮范围（保留现有楼层白名单同步与本机硬拦截）。

| 阶段 | 分支 / 工作树 | 状态与范围 |
| --- | --- | --- |
| M10.0 · 契约冻结 | `main` | **已完成**。冻结[内部桥接契约](../contracts/hdu_live_bridge.md)与共享接口 [interfaces.py](../modules/module_a_nav/live/interfaces.py)，拆分 4 路零文件重叠 worktree |
| M10.1 · `W1 · hdu-probe` | `m10/hdu-probe` | **待执行**。纯标准库 SSH 只读探针（`a3u-test-robot`）：核查 ROS 2 激光雷达/深度/定位/电池/急停话题、AimDK 资源列表与执行接口元数据，输出脱敏报告至 `runtime/reports/m10-hdu-probe.json` |
| M10.2 · `W2 · hdu-bridge` | `m10/hdu-bridge` | **待执行**。HDU 零依赖回环桥接守护进程（`127.0.0.1:18739`）、2m 净空测距（`LaserScan`/`PointCloud2`）、5s 本地租约看门狗、默认 `observe_only` 门禁、急停锁存与 `.pyz` 打包工具 |
| M10.3 · `W3 · nav-live` | `m10/nav-live` | **待执行**。控制机 `BridgeClient`、`NavExecutor`（PNC `PlanningNaviToGoal`/`Pose2D`、5s 轮询限频、双帧停稳复核、返航/取消/急停）、`LiveController` 与 CLI（强制 `--allow-live-motion`） |
| M10.4 · `W4 · aimdk-actions` | `m10/aimdk-actions` | **待执行**。控制机 `AimdkActionDriver`（`play_tts`、`set_expression`、`play_action`、`play_dance` 强制 2m 净空复检、`checkin_gesture` 全部 8 个手势且 `step_back_privacy` 严格静止）及资源映射表 |
| M10.5 · 合流与验证 | `main` | **待执行**。回填 W1 实测话题与 AimDK 资源 ID，审查合并 4 分支，跑全量 `hotelctl test`，现场人工监护验收另行签收 |

[M0–M8 历史记录](archive/04-TASK-BOARD-M0-M8.md) · [首音实测](archive/16-AUDIO-EVIDENCE.md) · [评测记录](archive/18-QA-WINDOW.md)
