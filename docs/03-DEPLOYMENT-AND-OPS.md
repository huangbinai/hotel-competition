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

# 4. 本机健康巡检
curl -s http://127.0.0.1:8082/health
curl -s http://127.0.0.1:8080/api/health
```
