# 03 · 部署与运维 SOP（公网 Nginx 主方案 + 现场局域网兜底）

> **现有生产入口位于 mozai 共享站点的 `/hotel/`。** 保留共享代理、其他站点和现有入口规则。禁止用本仓库的独立根站 Nginx 模板覆盖共享配置。下文根路径示例与 `linux_services.py preflight` 的站点检查面向独立部署副本，不能用其结果判断共享站点是否可用。

现有路由、服务归属和版本差异见[现网核查与双机方案](09-CLOUD-AND-AI.md)。当前 `/hotel/pms/` 直接到 B，共享代理负责改写。M8.7 在本机验证了由 C 统一代理的候选路径，生产配置未改。下方独立站的完整配置仍只适用于独立站。

### 共享站点前端构建

在 `modules/module_c_dashboard/frontend/` 以 `VITE_BASE_PATH=/hotel/` 构建到新的临时目录。以下示例在仓库根目录使用 PowerShell，环境变量只在构建期间生效。

```powershell
$dist = Join-Path ([IO.Path]::GetTempPath()) ("hotel-build-" + [guid]::NewGuid())
$oldBase = $env:VITE_BASE_PATH
Push-Location modules/module_c_dashboard/frontend
try {
    $env:VITE_BASE_PATH = '/hotel/'
    npm.cmd run build -- --outDir $dist
    if ($LASTEXITCODE) { throw '前端构建失败' }
} finally {
    $env:VITE_BASE_PATH = $oldBase
    Pop-Location
}
D:/esp/python.exe -B -c "from pathlib import Path; import sys; from deploy.scripts.deploy_preflight import check_hotel_build; print(check_hotel_build(Path(sys.argv[1])))" $dist
```

检查返回 `index.html` 中核对通过的初始 JS、CSS 和预加载引用数。所有引用必须以 `/hotel/assets/` 开头，且本地对应文件存在、非空、无链接或路径越界。检查不访问站点。共享代理实际路径改写、动态加载、浏览器刷新、API、WSS、SSE 及证书信任需另行验证。

### 共享站候选路径的离线复核

准备单独的本地目录 `$copy`，其中 `.env` 只需以下非机密字段。示例域名只用于解析，预检不会解析 DNS。不要复制真实账号、密钥或服务器业务数据。

```dotenv
DEPLOY_MODE=cloud_nginx
HUB_HOST=127.0.0.1
HUB_PORT=8080
PMS_BASE_URL=http://127.0.0.1:8082
PUBLIC_BASE_URL=https://hotel.test.invalid/hotel
PUBLIC_WS_URL=wss://hotel.test.invalid/hotel
PMS_PUBLIC_VIEW_URL=https://hotel.test.invalid/hotel/pms/
HUB_CORS_ORIGINS=https://hotel.test.invalid
```

```powershell
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py preflight --root $copy --shared-entry $dist --json
D:/esp/python.exe -X utf8 -B deploy/scripts/shared_site_smoke.py $dist
```

第一条只做入口配置和构建产物静态核对，输出 `scope=offline_shared_entry`。只接受单一同源入口。不会检查 Nginx、证书、鉴权、真实进程和 B/D 部署，不能同时传入 `--nginx`、`--cert` 或 `--with-d`。独立站的 `preflight` 规则保持不变。

第二条是独立浏览器检查，需要 Python 3.11+、项目依赖、`aiohttp`、`cryptography`、可由 Node 加载的 `playwright` 和已安装的 Chromium。必要时将 `NODE_PATH` 指向本机依赖目录，`HOTEL_CHROMIUM` 指向 Chromium 可执行文件。只使用本仓库刚构建的可信目录，脚本不会下载浏览器。它会创建两层回环代理、一次性 TLS 证书和临时库，证书例外限于此次 Chromium 进程中的临时公钥。用独立临时口令验证店长及前台登录，随后以本机钩子发送合成事件并核对看板和大屏的回执。无 B receiver、D、真实 A 或外部活动源。

**进入实际代理联调前**，按[前台契约](../contracts/pms_embed.md)确认 `/hotel/pms/` 只经一套改写，前台访问限制保留在能确认实际来源的层级。补验大请求、长连接超时、邻站和完整回退。上述命令均不会修改或重载任何远端服务。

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
  - `/api/screen/stream` 设置 `proxy_buffering off` 以便及时转发 SSE；
  - `/pms/` 保留路径交给 C 现有适配层，由它代理 B 的前台页面。

### 1.2 关键避坑清单
1. **B 模块必须禁 `receiver`**：
   - 检查 `modules/module_b_pms/config/config.ini` 确保 `[server] host = 127.0.0.1`、`port = 8082`。
   - 启动务必使用 `deploy/systemd/hotel-pms-server.service.example`（或 `./scripts/manage.sh start server`），**绝不可**用同时拉起 `receiver` 的默认启动方式。
   - `/pms/` 由 C 统一改写静态资源、请求前缀、`Host`、`Origin` 和 Cookie 路径，Nginx 不再重复改写。
2. **D 模块单实例与离线模型**：
   - 全网仅允许 **1 个** `AGIBOT_APP_ID` 实例在线，防止 WebSocket 互踢。
   - 如服务器无法访问 GitHub，预先将 `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17` 模型目录复制到 `modules/module_d_dialogue/03_hotel_agent_sdk/models/`。
3. **环境变量与鉴权**：
   - 从 `.env.example` 复制生成根目录 `.env`，**务必修改** `ADMIN_PASSWORD`、`JWT_SECRET`、`ROBOT_DEVICE_TOKEN`。
   - 执行 `chmod 600 .env`。D 的私有凭据只放在 D 自己的 `.env`，同样限制权限。不要把令牌放入 URL 或命令行。
   - D 回调与 Hub 使用相同的 `HUB_INGEST_TOKEN`。令牌为空时禁用对话带路。`HUB_CORS_ORIGINS` 只允许具体可信来源。
   - 将 `deploy/nginx/hotel-competition.conf.example` 复制到 Nginx 的站点配置，替换域名、证书链和私钥路径。模板仅放行回环。按场地策略在服务块的 `deny all` 前加入受信控制端、大屏、A 出口或 VPN 的 `allow` 规则，保留看板登录与 A 令牌鉴权。`/pms/` 另有独立白名单，仅加入前台来源。D 直接经回环访问 Hub，模板拒绝外部 `/api/hub/events/`。
   - 核对证书有效期和主机名，执行 `sudo nginx -t`，检查通过后再执行 `sudo systemctl reload nginx`。禁止跳过证书验证。

---

## 2. 保留回环绑定的现场兜底

Windows 控制机负责操作与检查。以下命令在备用 Linux 主机仓库根目录执行。提前备好依赖、前端构建、局域网 DNS、可信证书和 Nginx 站点。切换脚本只写本仓库根 `.env`，不会改 Nginx、证书、远端 A 配置或运行中的进程。

| 访问方式 | 命令 | 生成的入口 |
|---|---|---|
| 公网 HTTPS/WSS | `bash deploy/scripts/switch_mode.sh cloud_nginx --domain hotel.example.com` | Nginx 443，Hub 回环 8080 |
| 局域网域名 | `bash deploy/scripts/switch_mode.sh lan_fallback --domain hotel.lan` | Nginx 443，域名须在证书 SAN 内 |
| 局域网私有 IPv4 | `bash deploy/scripts/switch_mode.sh lan_fallback --ip 192.168.10.25` | `https://192.168.10.25` 和 `wss://192.168.10.25`，证书须含此 IP 的 SAN |
| 仅本机调试 | `bash deploy/scripts/switch_mode.sh lan_fallback --ip 127.0.0.1 --port 18080` | 仅回环使用 HTTP/WS，不可供其他设备直接访问 |

跨机模式下可用 `--port 8443` 指定 **Nginx 的 TLS 端口**，同时核对站点监听端口和防火墙。禁止使用旧 `--bind-all`。切换时校验输入、候选 `.env` 和 `HubConfig`，发现无效配置时保留原文件。成功后保留权限受限的 `.env.bak.*` 备份并原子替换。首次无 `.env` 时从模板生成，启动前仍须配置真实的强密码和令牌。只在受控主机保存备份。

---

## 3. 服务启停与巡检

同一服务只用一种管理方式。长期运行建议采用 `deploy/systemd/` 模板，先核实 `[server]` 的回环地址和 D 的单实例归属，再按实际路径、专用用户和虚拟环境安装。脚本不会接管 systemd 进程。D 服务模板含自动重启策略，切换主机前应通过原管理器停止它并核实状态，避免备用机与它争用同一应用。

```bash
# 采用 systemd 时，默认只启动 B server 和 Hub+C
sudo systemctl start hotel-pms-server hotel-hub-c
bash deploy/scripts/health_check.sh
```

---

## 4. 通过仓库脚本临时部署

要求 Linux 提供 `/proc` 和 `pidfd`，使用项目虚拟环境及 `python-dotenv`。脚本检查 B 地址、已知的 systemd 单元、受管身份、端口冲突与违规 receiver。缺失配置、占位凭据或身份冲突都会阻止启动。启动途中失败时只回退本次拉起的服务。

```bash
# 默认不启动 D 或模拟 A
bash deploy/scripts/start_all.sh
bash deploy/scripts/health_check.sh
# 以下命令仅在确认云端、开发机、备用机均无其他同 APP_ID 实例后执行
bash deploy/scripts/start_all.sh --with-d --confirm-d-unique
bash deploy/scripts/health_check.sh --require-d
# 正常撤场，在 A 已安全停稳并断开后执行
bash deploy/scripts/stop_all.sh
```

- `--skip-b` 适用于 B 已由其他管理器按回环配置运行的场景。`--skip-d` 与默认行为相同，不会关闭已运行的 D。完全断网时，LinkSoul 云端功能不可用。本机检查无法证明全网唯一性。
- `--build-frontend` 在启动前构建部署用的 `frontend/dist`。仅在独立演练环境使用 `--with-mock-a`，它启用 Hub 内置模拟器。切换模拟和真实接入前必须先安全停止旧服务。禁止让两者共用在线设备身份。
- `health_check.sh` 检查 B、Hub+C、看板摘要及只读 SQLite `quick_check`，仅打印摘要。默认允许 D 缺席。`--require-d` 只要求 D 的本机 HTTP 钩子可用，LinkSoul、语音和机器人状态仍需单独核对。
- 控制记录位于 `runtime/pids/`，服务日志位于 `runtime/logs/`。脚本使用启动标识、工作目录、用户、系统启动标识和进程启动时间核验身份，再通过 `pidfd` 发送 `SIGTERM`。旧版单行 PID 文件、身份不符或超时均需人工核对。禁止凭裸 PID 或名称批量终止进程。

### 4.1 Linux 部署材料只读预检

部署前可先在本机检查一份受控副本。预检只读本地普通文件，不跟随符号链接、不查看系统进程、不启动服务或连接 LinkSoul。省略 `--root` 时读取当前项目的配置，建议显式指定仓库外的受控副本。保留以下相对路径。

- 根 `.env` 和 `modules/module_b_pms/config/config.ini`。环境变量写明实际值，避免 `${...}` 插值。跨机部署要求 HTTPS/WSS、明确的 CORS 来源、回环绑定、关闭 Mock A 和开启净空检查。
- `deploy/systemd/` 下的三个 `.service`。缺少成品时仅校验对应 `.service.example`，输出 `unit template only`。核对安装路径、运行用户和环境文件仍由部署人员完成。
- `deploy/nginx/hotel-competition.conf` 或 `--nginx` 指定的站点副本。按仓库模板准备，替换域名和证书路径，配置受信控制端来源及独立的前台白名单。自定义 TLS 端口需同步修改 HTTP 跳转。预检仅支持仓库模板结构，不展开 `include`。
- `--with-d` 额外读取 `modules/module_d_dialogue/03_hotel_agent_sdk/.env`，校验凭据、回环钩子及与 Hub 约定的令牌。默认跳过该私有文件。`--confirm-d-unique` 只记录操作人确认。
- `--cert` 接受公开 PEM 证书副本，叶证书放在最前面，需 `cryptography >= 42`。预检只核对日期和 SAN，省略参数会显示 `skipped`。不得复制私钥或将受控副本提交到 Git。

```bash
# 预检临时部署副本，退出码 0 表示静态材料通过，1 表示缺项或阻断
python deploy/scripts/linux_services.py preflight --root /path/to/staged-copy
# 输出机器可读结论
python deploy/scripts/linux_services.py preflight --root /path/to/staged-copy --json
# 仅在明确准备启用 D 且已人工核对全网唯一实例后检查 D 私有配置
python deploy/scripts/linux_services.py preflight --root /path/to/staged-copy \
  --with-d --confirm-d-unique --json
# 显式提供公钥证书以核对有效期和 PUBLIC_BASE_URL 的 SAN
python deploy/scripts/linux_services.py preflight --root /path/to/staged-copy \
  --nginx /path/to/staged-copy/site.conf \
  --cert /path/to/staged-copy/leaf.pem
```

输出中的 `missing` 表示缺少文件、依赖或人工确认，`failed` 表示静态规则不满足，`skipped` 表示当前范围没有检查。参数错误返回 2。`unverified` 单列现场待验项。请在受控环境另行核对 `nginx -t`、私钥配对、客户端信任、系统端口归属、来源放行、服务健康、B 无 receiver、D 全网单实例、LinkSoul 和备用机切换耗时。A 本机安全闭环和物理导航须现场单独签收。

---

## 5. 实测高频故障排查清单（Troubleshooting）

| 现象 | 根因定位 | 处理方法 |
|---|---|---|
| 访问 `/pms/` 报 403、样式缺失或登录后反复跳转 | 前台来源未获放行，或代理绕过 C 的 `/pms/` 适配 | 先查前台白名单。Nginx 保留 `/pms/` 转给 8080，核对 `/pms/static/` 加载和登录 Cookie 的 `/pms/api` 路径 |
| B 派单后 Hub 看板始终未收到或出现丢单 | 误启动了 Module B 内置 `receiver` 进程与 Hub 抢单 | 核对服务归属并用原管理器停止 receiver，仅保留 `python -m hotel_b` |
| Module D 频繁断线重连或无回复 | 多台机器或同一主机同时运行了多个相同 `AGIBOT_APP_ID` 的 SDK 实例 | 停止开发机/备用机测试进程，确保全网仅保留 1 个 `03_hotel_agent_sdk/main.py` 实例 |
| A 连接 `/ws/robot` 立即被 1008 拒绝 | `device_id` 不匹配或 Bearer 请求头与 `.env` 不一致 | 在受控终端核对设备配置，禁止将令牌放在 URL 或日志中 |
| A 连上后 5 秒掉线并出现 `HEARTBEAT_TIMEOUT` 告警 | A 未按 `1s` 周期上报 `robot.heartbeat` 或网络丢包超过 `ROBOT_HEARTBEAT_TIMEOUT_SEC` | 检查机器人 Wi-Fi/4G 链路与心跳定时器；A 断连期间本机会安全中止表演舞蹈 |
| `/screen` 大屏 SSE 延迟几秒才刷新 | Nginx 默认开启了 `proxy_buffering` | 确认 `/api/screen/stream` 块包含 `proxy_buffering off;`、`proxy_cache off;`、`add_header X-Accel-Buffering no;` 并 `nginx -t && systemctl reload nginx` |
| 打开 `https://<domain>/` 返回 404 | `modules/module_c_dashboard/frontend/dist/` 尚未构建 | 进入 `modules/module_c_dashboard/frontend` 执行 `npm run build` 后重启 `hotel-hub-c` |

---

## 6. 比赛现场 3 分钟应急 Checklist

1. 先让现场监护人确认 A 安全停稳。停止旧客户端、原有任务轮询和拟迁移的 D，核对两台主机的服务归属。硬件异常时优先原厂急停，停止云端服务不能替代本机保护。
2. 在备用 Linux 主机执行第 2 节的局域网切换命令。检查 Nginx、证书及客户端信任链，再通过原管理方式重启对应服务。不要混用脚本和 systemd。
3. 运行巡检，在目标设备分别打开 HTTPS 看板和 `/screen`，确认登录、实时刷新和 SSE。A 使用脚本输出的 WSS 地址与 Bearer 请求头。确认设备身份、心跳、互斥锁、急停与白名单回执后，再按 [现场清单](05-REHEARSAL-CHECKLIST.md) 签收。
4. 切换失败时保持机器人停稳。使用原管理器停止本轮备用服务，恢复已核实的 `.env.bak.*` 或重新执行公网切换命令，复核原入口后再恢复单一的 D 实例。记录实际切换耗时，现场演练目标为三分钟。
