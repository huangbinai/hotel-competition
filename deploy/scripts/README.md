# 运维脚本说明（`deploy/scripts/`）

离线验证可在仓库根目录执行 `D:/esp/python.exe deploy/scripts/verify_offline.py`，或在其他系统用项目 Python 解释器运行同一脚本。只跑六条彩排主线时使用 `deploy/scripts/rehearsal_smoke.py`。两者均无需启动部署服务或配置生产机密。

以下 Linux 部署脚本依赖根目录 `.env`（若尚未创建，将回退读取 `.env.example` 并在 `switch_mode.sh` 时自动生成 `.env`）。部署前确认 B 仅开 server、相同应用的 D 没有其他在线实例，Hub、B、D 仅监听回环地址。

| 脚本 | 用途 | 常用示例 |
|---|---|---|
| `start_all.sh` | 按序拉起 B（强制仅 server 禁 receiver）→ Hub+C → D（单实例防重）→ 可选 Mock A | `./deploy/scripts/start_all.sh --with-mock-a` |
| `stop_all.sh` | 按逆序优雅停止全部受管进程并清理 PID | `./deploy/scripts/stop_all.sh` |
| `health_check.sh` | 巡检 8082 / 8080 / 8765 健康接口、SQLite 读写及 `receiver` 违规检测 | `./deploy/scripts/health_check.sh` |
| `switch_mode.sh` | 切换部署配置。旧版 `lan_fallback` 会生成全网卡监听和明文 WebSocket 配置，暂勿直接用于现场 | `./deploy/scripts/switch_mode.sh cloud_nginx --domain hotel.example.com` |

> **关键安全提醒**：`start_all.sh` 会显式校验并拒绝存在 `hotel_b.receiver` 进程，防止与 Hub 抢占 `reception` 任务。
