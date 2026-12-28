# 嘉兴南湖雷迪森酒店机器人 · Hotel Bot V2

> V1（M13.5）历史版本与全套旧文档完整保留于 Git 标签 `v1-m13.5-baseline`。

**大堂活动与婚宴主持** · [比赛演示与现场操作手册](docs/P2-OPERATIONS.md) · [功能验收报告与待真机核对项](docs/P2-ACCEPTANCE.md)

**酒店问答** · [比赛原件、知识生成与本地回归](docs/HOTEL-KNOWLEDGE.md) · [原文冲突与待核实事项](docs/KNOWLEDGE-CONFLICTS.md)

**房态与耗材** · [数据源切换、外部只读接口与库存操作](docs/PMS.md)

V2 将原来的 4 个模块、7 个进程与双 SSH 隧道彻底合并为：

- **1 个跨平台单进程（`src/hotel_bot/`）**：集成配置、日志、WAL SQLite、安全互锁、双通道语音 AI、原生 PMS（30 间本地样本、225 间模拟房源、外部只读房态和 13 种耗材 3 天预测）、节目单、入住陪护与 FastAPI Web/WS。
- **1 个免登录 Vue 3 总控台（`frontend/`）**：总览、9 点位派发/入住陪护/21 套头屏试播/梯控白名单、节目单与舞蹈、原生 PMS 前台、对话调试台与实时脱敏日志；顶栏常驻「暂停运动」「静音本地问答」「紧急急停」。
- **1 个极薄 ARM64 HDU 桥接（`hdu_bridge/`）**：含 ROS 2/AimDK 桥接、安全地图工具与 `deploy_hdu.py` 一键用户级 `systemd` 开机自启部署器。

## 快速开始

- **本机启动（含免登录看板）**：`.\start.cmd --mock --no-voice`（默认打开 `http://127.0.0.1:8080/`，接口文档 `/docs`）。
- **连接真机 HDU**：配置根目录 `.env`（模板见 [.env.example](.env.example)），运行 `.\start.cmd`。
- **一键部署上机器人 HDU（开机自启）**：
  ```powershell
  .\.venv\Scripts\python.exe hdu_bridge\deploy_hdu.py --host a3u-hotel deploy
  ```
- **快速验证**：
  ```powershell
  $env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m pytest -v
  cd frontend; npm test; npm run build
  ```

详见 [docs/V2-ARCHITECTURE.md](docs/V2-ARCHITECTURE.md) 与 [AGENTS.md](AGENTS.md)。
