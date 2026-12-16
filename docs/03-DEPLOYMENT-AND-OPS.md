# 03 · 部署与运维 SOP（公网 Nginx 主方案 + 现场局域网兜底）

---

## 1. 方案 A（推荐主方案）：公司公网 Linux + Nginx HTTPS/WSS 统一部署

### 1.1 架构原则
- **所有后端服务仅绑定 `127.0.0.1`**：
  - `Hub + Module C` → `127.0.0.1:8080`
  - `Module B (Hotel-PMS)` → `127.0.0.1:8082`
  - `Module D (AgentSDK)` → `127.0.0.1:8765`
- **Nginx 统一作为公网入口**（`443 HTTPS/WSS`，配置 SSL 证书，例如 Let's Encrypt），负责：
  - `/` 静态托管或反代 C 前端与 API；
  - `/ws/robot` 与 `/ws/dashboard` 启用 `Upgrade` + `Connection "upgrade"` + `proxy_read_timeout 3600s` 长连接；
  - `/api/screen/stream` 关闭 `proxy_buffering off` 以保证 SSE 零延迟推送；
  - `/pms/`（可选）反代 B 的前台页面。

### 1.2 关键避坑清单
1. **B 模块必须禁 `receiver`**：
   - 检查 `modules/module_b_pms/config/config.ini` 确保 `[server] host = 127.0.0.1`、`port = 8082`。
   - 启动务必使用 `deploy/systemd/hotel-pms-server.service.example`（或 `./scripts/manage.sh start server`），**绝不可**用同时拉起 `receiver` 的默认启动方式。
   - 若通过 Nginx 反代 `/pms/` 给前台用，务必在 Nginx 透传正确的 `Host` 和 `Origin`，否则 B 会返回 `403 invalid_origin`。
2. **D 模块单实例与离线模型**：
   - 全网仅允许 **1 个** `AGIBOT_APP_ID` 实例在线，防止 WebSocket 互踢。
   - 如服务器无法访问 GitHub，预先将 `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17` 模型目录复制到 `modules/module_d_dialogue/03_hotel_agent_sdk/models/`。
3. **环境变量与鉴权**：
   - 从 `.env.example` 复制生成根目录 `.env`，**务必修改** `ADMIN_PASSWORD`、`JWT_SECRET`、`ROBOT_DEVICE_TOKEN`。
   - `chmod 600 .env`。

---

## 2. 方案 B（现场兜底）：比赛现场笔记本局域网快速切换

若赛场网络出现公网波动或无法出网，**3 分钟内**可切换为纯局域网模式：

1. **修改根目录 `.env`**：
   - 将 `DEPLOY_MODE=lan_fallback`
   - 将 `PUBLIC_BASE_URL=http://<笔记本局域网IP>:8080`、`PUBLIC_WS_URL=ws://<笔记本局域网IP>:8080`
   - 若需局域网设备直接访问 `Hub + C`，将 `HUB_HOST=0.0.0.0`（或通过本机 Nginx 监听局域网 IP）
2. **修改 A 机器人端连接地址**：
   - 将机器人侧连接地址从 `wss://<公网域名>/ws/robot` 改为 `ws://<笔记本局域网IP>:8080/ws/robot`（同样携带 `ROBOT_DEVICE_TOKEN`）。
3. **B 与 D 保持连接笔记本 `127.0.0.1`**：无需改动端口，重启 `Hub + C` 即可无缝生效。
   - 注：D 若完全断公网，LinkSoul 云端无法使用，因此现场比赛只要路由器有稳定 Wi-Fi/4G 上行，优先使用方案 A 或让笔记本共享稳定网络。

---

## 3. 服务启停与健康检查（systemd 模板见 `deploy/systemd/`）

```bash
# 1. 启动 B（仅 server，禁 receiver）
sudo systemctl enable --now hotel-pms-server

# 2. 启动 Hub + C（先确保 frontend 已 npm run build）
sudo systemctl enable --now hotel-hub-c

# 3. 启动 D（确认无其他测试机占用同一 APP_ID）
sudo systemctl enable --now hotel-dialogue-d

# 4. 本机健康巡检（或直接运行 ./deploy/scripts/health_check.sh）
curl -s http://127.0.0.1:8082/health
curl -s http://127.0.0.1:8080/api/health
curl -s http://127.0.0.1:8765/api/health
```

---

## 4. 一键运维脚本（`deploy/scripts/`）

| 脚本 | 作用 | 常用命令 |
|---|---|---|
| `start_all.sh` | 按序拉起 B（强制仅 `server` 禁 `receiver`）→ Hub+C（检查 `frontend/dist`）→ D（防重复实例）→ 可选 Mock A | `./deploy/scripts/start_all.sh --with-mock-a` |
| `stop_all.sh` | 按逆序优雅停止进程并清理 PID | `./deploy/scripts/stop_all.sh` |
| `health_check.sh` | 一键巡检 8082 / 8080 / 8765、SQLite `PRAGMA quick_check` 及 B `receiver` 违规检查 | `./deploy/scripts/health_check.sh` |
| `switch_mode.sh` | 一键在 `cloud_nginx` 与 `lan_fallback` 间切换 `.env` 并校验 `HubConfig` | `./deploy/scripts/switch_mode.sh lan_fallback --ip 192.168.10.25` |

---

## 5. 实测高频故障排查清单（Troubleshooting）

| 现象 | 根因定位 | 处理方法 |
|---|---|---|
| 访问 `/pms/` 报 `403 invalid_origin` 或登录后反复跳转登录页 | Nginx 未透传 `127.0.0.1:8082` 的 `Host`/`Origin` 或未重写 Cookie Path | 核对 `deploy/nginx/hotel-competition.conf.example` 中的 `proxy_set_header Host 127.0.0.1:8082;`、`proxy_set_header Origin http://127.0.0.1:8082;` 及 `proxy_cookie_path /api /pms/api;` |
| B 派单后 Hub 看板始终未收到或出现丢单 | 误启动了 Module B 内置 `receiver` 进程与 Hub 抢单 | 运行 `pgrep -f hotel_b.receiver` 检查并强杀，仅保留 `python -m hotel_b` |
| Module D 频繁断线重连或无回复 | 多台机器或同一主机同时运行了多个相同 `AGIBOT_APP_ID` 的 SDK 实例 | 停止开发机/备用机测试进程，确保全网仅保留 1 个 `03_hotel_agent_sdk/main.py` 实例 |
| A 连接 `/ws/robot` 立即被 1008 拒绝 | `device_id` 不匹配或 `Authorization: Bearer <token>` 与 `.env` 不一致 | 核对 `.env` 中 `ROBOT_DEVICE_ID` 与 `ROBOT_DEVICE_TOKEN`，或临时改用 `?device_id=...&token=...` 排查 |
| A 连上后 5 秒掉线并出现 `HEARTBEAT_TIMEOUT` 告警 | A 未按 `1s` 周期上报 `robot.heartbeat` 或网络丢包超过 `ROBOT_HEARTBEAT_TIMEOUT_SEC` | 检查机器人 Wi-Fi/4G 链路与心跳定时器；A 断连期间本机会安全中止表演舞蹈 |
| `/screen` 大屏 SSE 延迟几秒才刷新 | Nginx 默认开启了 `proxy_buffering` | 确认 `/api/screen/stream` 块包含 `proxy_buffering off;`、`proxy_cache off;`、`add_header X-Accel-Buffering no;` 并 `nginx -t && systemctl reload nginx` |
| 打开 `https://<domain>/` 返回 404 | `modules/module_c_dashboard/frontend/dist/` 尚未构建 | 进入 `modules/module_c_dashboard/frontend` 执行 `npm run build` 后重启 `hotel-hub-c` |

---

## 6. 比赛现场 3 分钟应急 Checklist

1. **赛前 30 分钟巡检**：运行 `./deploy/scripts/health_check.sh`，确认 `B`、`Hub+C`、`SQLite quick_check` 均为 `[OK]` 且 `robot_online=true`、`mutex_idle=true`。
2. **若公网域名或云端延迟抖动（3 分钟切换局域网兜底）**：
   - 在比赛笔记本执行：`./deploy/scripts/switch_mode.sh lan_fallback --ip <笔记本局域网IP>`；
   - 重启服务：`./deploy/scripts/stop_all.sh && ./deploy/scripts/start_all.sh`；
   - 将 A 机器人端 WSS 地址切换为脚本输出的 `ws://<笔记本局域网IP>:8080/ws/robot?device_id=a3u-nanhu-01`；
   - 店长平板与大堂大屏浏览器直接访问 `http://<笔记本局域网IP>:8080/` 与 `http://<笔记本局域网IP>:8080/screen`。
3. **演练/彩排重置**：确认关闭所有 `--with-mock-a` 仿真进程后再接入真机 A，避免同一 `ROBOT_DEVICE_ID` 互相顶号。
