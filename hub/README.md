# Hub 跨模块联调中枢

本目录承载四个模块的运行时联动核心，代码层严格与前端看板业务逻辑分离，运行期挂载于 `Hub + Module C` 统一 FastAPI 进程内。

## 计划组件（M1 / M3 分阶段实现）

- `config.py`：统一读取根目录 `.env` 配置（支持 `cloud_nginx` 与 `lan_fallback` 模式）。
- `db.py`：SQLite (`runtime/hub_c.sqlite3`) 连接与表结构初始化。
- `event_bus.py`：统一事件落库与向看板 `/ws/dashboard` 实时广播。
- `mutex_lock.py`：全局任务互斥锁与优先级抢占管理（急停 > 人工 > 节目 > 入住/梯控 > 带路 > PMS 迎宾 > 回充）。
- `b_pms_bridge.py`：零入侵轮询 B 模块 `POST /api/tasks/claim` + 15 秒内 `ack`，并只读同步 `occupancy` / `replenishment`。
- `a_ws_gateway.py`：A 机器人出站 WSS 网关、Bearer Token 鉴权、心跳看门狗、`cmd_id` 幂等下发。
- `checkin_fsm.py`：挑战 2 自助入住状态机（驱动 A 手势 + D 话术 + 失败告警 + OTA）。
- `whitelist_sync.py`：挑战 3 楼层白名单持久化与向 A 下发同步。
- `program_runner.py`：加分 P2 节目单时间轴调度、2 米净空前置校验、演出互斥锁管理。
