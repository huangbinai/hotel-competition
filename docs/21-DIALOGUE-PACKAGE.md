# 21 · 本机 Windows 模块 D 运行环境与自检

适用于「嘉兴雷迪森酒店SDK_新」`AI_AGENT_4d183159`。当前主运行方式为**本机 Windows 独立 `.venv` + 纯云端 CAG（`inline_context`）+ 火山 2.0 SAUC（`audio2llm`）+ 火山方舟 HTTPS**，统一通过 `.\hotelctl.cmd local-d` 管理，详见 [09-CLOUD-AND-AI.md](09-CLOUD-AND-AI.md)。

## 1. 运行环境要求

- 在 `modules/module_d_dialogue/03_hotel_agent_sdk/.venv` 建立原生 Windows Python 3.12 独立虚拟环境。
- 安装本地纯 Python `linksoul_agentsdk-1.5.0a1` wheel 与 `openai==2.48.0`、`websocket-client>=1.7.0`、`PyJWT>=2.8.0`。
- 全量知识文件位于 `modules/module_d_dialogue/03_hotel_agent_sdk/config/hotel_knowledge_full.md`（UTF-8、LF、非空）。
- 专名纠错映射位于 `modules/module_d_dialogue/03_hotel_agent_sdk/config/asr_confusion_map.json`。

## 2. 自检与启停命令

```powershell
# 只读检查运行时、独立 venv 与必要资产（不读取私有 .env 明文）
modules\module_d_dialogue\03_hotel_agent_sdk\.venv\Scripts\python.exe -I -B deploy\scripts\dialogue_readiness.py

# 初始化本机私有 .env（锁定仅当前 Windows 用户可读）
.\hotelctl.cmd local-d init-env

# 完整自检与启停
.\hotelctl.cmd local-d check
.\hotelctl.cmd local-d start
.\hotelctl.cmd local-d status
.\hotelctl.cmd local-d logs
.\hotelctl.cmd local-d stop
```

## 3. 安全与隔离约束

- `HOTEL_SKILL_ISOLATION=true`：未完成运动联调前保持技能动作隔离。
- `HOTEL_KB_PROVIDER=inline_context` 与 HTTPS `HOTEL_LLM_BASE_URL` 强制校验，不依赖本地 RAGFlow / Ollama / Rerank 或 SenseVoice。
- 同一 `AGIBOT_APP_ID` 全网仅允许 **1 个**在线实例。
- 私有 `.env` 严禁提交 Git 或在终端/日志中回显明文。
