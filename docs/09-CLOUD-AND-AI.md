# 09 · 本机模块 D 运行配置与云端共享站概况

> 2026-12-23 起，酒店 D 已全面切换为**纯云端 CAG + 火山 2.0 SAUC** 架构，主运行机为**本机 Windows 独立 `.venv`**（彻底退场原 4090 服务器、本地 RAGFlow / Ollama / Rerank 与 SenseVoice）。历史 M8 核查记录见 [09-CLOUD-AND-AI-M8-HISTORY.md](archive/09-CLOUD-AND-AI-M8-HISTORY.md)。

## 1. 本机 Windows 模块 D 主运行方案

### 架构与关键开关
- **独立环境**：`modules/module_d_dialogue/03_hotel_agent_sdk/.venv`（原生 Windows Python 3.12），安装本地纯 Python `linksoul_agentsdk-1.5.0a1` wheel 与 `openai==2.48.0`、`websocket-client>=1.7.0`、`PyJWT>=2.8.0`。
- **正式语音链路**：灵心「嘉兴雷迪森酒店SDK_新」`AI_AGENT_4d183159` 原始音频 → 本机 D `audio2llm`（`HOTEL_INPUT_MODE=audio2llm`）→ 火山 2.0 SAUC（`volc.seedasr.sauc.duration`，`bigmodel_async`）→ 专名纠错 → 纯云端 CAG（`HOTEL_KB_PROVIDER=inline_context`，全量知识 [`config/hotel_knowledge_full.md`](../modules/module_d_dialogue/03_hotel_agent_sdk/config/hotel_knowledge_full.md)）→ 火山方舟 `deepseek-v4-1-flash-261214`（关闭深度思考，HTTPS 强制，启动异步预热与分句流式输出）→ 灵心国内高速多语言音色（已替换原海外 Azure `zh-CN-YunxiaoMultilingualNeural`，语速 `1.0`）。
- **隔离与并发**：保持 `HOTEL_SKILL_ISOLATION=true`、`HOTEL_FAST_ROUTE=true`、`HOTEL_IGNORE_WHILE_SPEAKING=false`、`OTA_SCREEN_HOST=127.0.0.1`、`OTA_SCREEN_PORT=8765`。同一 `AGIBOT_APP_ID` 全网仅允许 **1 个**实例。

### 云端共享站双向 SSH 隧道（零云端改动）

云端共享站 Nginx 明确对公网 `/hotel/api/hub/events` 返回 403，且云主机 `127.0.0.1:8765` 已有其他监听（云端 Hub 的 `DIALOGUE_BASE_URL` 已预设为 `http://127.0.0.1:18765`）。本机 `hotelctl.cmd local-d start` 默认自动维护以下双向隧道（保活与后台断线重连，不阻塞语音主进程）：

| 隧道方向 | 映射 | 用途 |
| --- | --- | --- |
| 正向 `-L` | 本机 `127.0.0.1:18080` → 云端 `127.0.0.1:8080` | 对话指标上看板、OTA 大屏切码、一句话带路申请 |
| 反向 `-R` | 云端 `127.0.0.1:18765` → 本机 `127.0.0.1:8765` | 云端 Hub 演出时反调本机 `POST /api/control/proactive-mute` |

- 私有 SSH 目标仅写入本机私有 `.env` 的 `HOTEL_CLOUD_SSH_HOST` 或通过 `--cloud-ssh` 传入，严禁写入 Git。
- 异地无云端 SSH 时可传 `--standalone`：跳过隧道并清空三个 Hub 上报 URL 与 `HUB_INGEST_TOKEN`，语音对话照常可用。

### 常用运维命令

```powershell
# 1) 生成/补齐本机私有 .env（并锁定仅当前 Windows 用户可读）
.\hotelctl.cmd local-d init-env

# 2) 从云端共享站静默同步连接信息与 HUB_INGEST_TOKEN（绝不回显明文）
.\hotelctl.cmd local-d sync-cloud --cloud-ssh <user@cloud-host>

# 3) 只读自检（环境、依赖、.env 字段 SET/EMPTY 状态与本机端口）
.\hotelctl.cmd local-d check

# 4) 启动（默认按配置拉起双向隧道；离线降级可加 --standalone）
.\hotelctl.cmd local-d start
.\hotelctl.cmd local-d status
.\hotelctl.cmd local-d logs
.\hotelctl.cmd local-d stop
```

## 2. 公司既有服务隔离红线

- 公司服务器上的既有服务 `a3u-linksoul`、`a3u-rag`、`a3u-bridge`、`a3u-ollama`、`a3u-rerank` 及公司 RAGFlow 团队数据**严禁修改、重启、切换或接管**。
- 酒店赛题已彻底不再使用公司 4090 服务器。

## 3. 云端共享站现网概况

- **公网入口**：`https://mozai.sparkrobot.cloud/hotel/`（由系统 Nginx 443 → `x2-nginx.service` 回环 `18767` 剥离一次 `/hotel`）。
- **部署目录与服务**：`/opt/white-dew/hotel-competition`，用户级 `hotel-hub-c.service`（`127.0.0.1:8080`）与 `hotel-pms-server.service`（`127.0.0.1:8082`，禁 `receiver`）。
- **路由分工**：
  - `/hotel/`、`/hotel/lobby`、`/hotel/dispatch`、`/hotel/programs`：店长登录，管理 API 用 Bearer，`/hotel/ws/dashboard` 校验同源和首帧身份。
  - `/hotel/pms/`：经 C 转发 Hub 访问 B，员工 Cookie 限 `/hotel/pms/api`。
  - `/hotel/screen`、`/hotel/api/health`：活动展示 SSE 与匿名健康检查；项目代理拒绝外部 `/hotel/api/hub/events`。
- **边界**：云主机不运行比赛 D；本机模块 D 通过双向 SSH 隧道接入云端 Hub 回环（`18080→8080` 与 `18765→8765`）。历史发布记录见 [13-HOTEL-RELEASE.md](archive/13-HOTEL-RELEASE.md)。
