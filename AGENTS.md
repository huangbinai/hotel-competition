# 嘉兴南湖雷迪森酒店机器人赛题 — AI 协作规范 (`AGENTS.md`)

> 本文件为 `hotel-competition` 仓库唯一总规范。V1（M13.5）完整基线已归档于 Git 标签 `v1-m13.5-baseline`（commit `550f970`）。

## 1. 当前架构 · V2 单进程一体化（已收口）

仓库已彻底收敛为 **1 个跨平台主进程 + 1 个极薄 HDU 桥接**（详见 [docs/V2-ARCHITECTURE.md](docs/V2-ARCHITECTURE.md)）：

```text
hotel-competition/
├── src/hotel_bot/   # 主进程：config、logging、SQLite、AppState、RobotService、双通道对话、原生 PMS、工作流、FastAPI
├── config/          # 唯一配置源：pois.json、fast_intents.yaml、prompts.yaml、hotel_knowledge.md、asr_corrections.json
├── frontend/        # 唯一 Vue 3 + Tailwind 免登录看板（单一 dist 构建由主进程直出）
├── hdu_bridge/      # ARM64 HDU 极薄桥接、map_manager.py 与一键开机自启部署器 deploy_hdu.py
├── tests/           # <3s 快速全量单测（pytest）
├── start.cmd        # Windows 兜底启动入口（日常由 AI 直接启停与部署）
└── .env.example     # 唯一环境变量模板（真实 .env 仅留本机/HDU，禁止入库）
```

- **AI 端到端负责开发、验证、启停与部署**：用户无需手动敲命令。
- **开发期本机验证**：
  - 后端（按测试金字塔分层）：`pytest -m unit`（纯单测）、`pytest -m integration`（集成）、`pytest -m e2e`（端到端），全量 `$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m pytest -q`
  - 前端：`frontend/` 下 `npm test` 与 `npm run build`
- **一键部署到机器人 HDU（用户级 systemd 开机自启）**：`.\.venv\Scripts\python.exe hdu_bridge\deploy_hdu.py --host a3u-hotel deploy`（支持 `--dry-run`）。

## 2. 硬红线

1. **硬件与系统隔离**：严禁修改 A3-Ultra（HDU/MDU/ADU）系统配置、系统 Python 或向 MDU 部署二开程序；HDU 部署仅限 `~/hotel-bot-v2/` 与 `~/.config/systemd/user/`。
2. **运动安全常驻硬拦截**：无启动期 `observe` 门禁，`RobotService` 在每次运动前硬校验 `motion_paused`、急停、充电锁、1F 楼层锁与净空（舞蹈/常规动作 `>= 2.0 m`，到点 `.mcap` 指引手势 `>= 0.5 m`）；真机运动需现场监护并可随时硬件急停。
3. **隔离公司既有服务**：严禁修改、重启、切换或接管公司原有 `a3u-linksoul.service`、`a3u-rag` 及 RAGFlow 数据；同一 `AGIBOT_APP_ID` 全网仅允许 1 个实例。
4. **机密与隐私隔离**：`.env`、API Key、令牌、SQLite 运行库、模型权重、`.venv/` 和 `runtime/bindings-*.json` 严禁提交至 Git；播报与日志严禁出现完整姓名、手机号或身份证号。
5. **透明可观测与 LF 换行**：严禁吞掉 traceback 或子进程 stderr（只允许脱敏密钥值）；全仓库文本强制 LF 换行符；未跑过的真机联调不得声称已通过。
