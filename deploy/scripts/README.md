# 运维脚本说明（`deploy/scripts/`）

所有脚本均在仓库根目录或任意路径下可执行，依赖根目录 `.env`（若尚未创建，将回退读取 `.env.example` 并在 `switch_mode.sh` 时自动生成 `.env`）。

| 脚本 | 用途 | 常用示例 |
|---|---|---|
| `start_all.sh` | 按序拉起 B（强制仅 server 禁 receiver）→ Hub+C → D（单实例防重）→ 可选 Mock A | `./deploy/scripts/start_all.sh --with-mock-a` |
| `stop_all.sh` | 按逆序优雅停止全部受管进程并清理 PID | `./deploy/scripts/stop_all.sh` |
| `health_check.sh` | 巡检 8082 / 8080 / 8765 健康接口、SQLite 读写及 `receiver` 违规检测 | `./deploy/scripts/health_check.sh` |
| `switch_mode.sh` | 3 分钟内切换 `cloud_nginx` 与 `lan_fallback` 模式并校验 `HubConfig` | `./deploy/scripts/switch_mode.sh lan_fallback --ip 192.168.10.25` |

> **关键安全提醒**：`start_all.sh` 会显式校验并拒绝存在 `hotel_b.receiver` 进程，防止与 Hub 抢占 `reception` 任务。
