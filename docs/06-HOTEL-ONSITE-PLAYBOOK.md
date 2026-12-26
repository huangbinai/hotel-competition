# 06 · 嘉兴南湖雷迪森酒店现场进场与换机 SOP

> 适用范围：从实验室测试机（`a3u-test-robot`）切换至酒店现场另一台 A3-Ultra（预设 SSH 别名 `a3u-hotel`）。本文仅覆盖换机接入、只读摸底、灵心单实例核对、1F 11 点位标定与分级验机；5–8 分钟评委演示剧本待酒店 11 点位标定完成后另行编写。

---

## 0. 出发前核对（本机已完成）

- [x] 本机 `local-d` 与 `live-a` 均已停机，无残留运行进程或过期锁；
- [x] 云端共享站 `https://mozai.sparkrobot.cloud/hotel/` 已完成 M12.7 发布并通过公网 7/7 验收；
- [x] 本机 `runtime/hotelctl/live-a.env` 已预切至 `HOTEL_HDU_SSH_HOST=a3u-hotel` 与 `HOTEL_A_BINDINGS_PATH=d:\work\firework\A3_ultra\hotel-competition\runtime\bindings-hotel.json`；
- [x] 已生成未标定模板 `runtime/bindings-hotel.json`（防误用于 `live` 模式），同时保留实验室 `runtime/bindings-1224.json` 供对照。

> **三条硬红线**：① 严禁修改酒店机器人系统配置、系统 Python 或向 MDU 部署二开程序；② 严禁触碰公司 `a3u-linksoul.service` / `a3u-rag`；③ 所有 `.env`、令牌与 `runtime/bindings-*.json` 严禁提交至 Git。

---

## 1. 接入酒店机器人网络并配置 `a3u-hotel`

1. 将控制机（Windows）与酒店 A3-Ultra 接入同一可用网络（优先酒店稳定 Wi-Fi，准备手机 5G 热点作备用，确保能访问 `https://mozai.sparkrobot.cloud/hotel/`）。
2. 在本机 `~/.ssh/config` 新增 `Host a3u-hotel` 条目，填入酒店机器人 HDU IP、用户名与免密私钥（勿把 IP/口令写入仓库）：
   ```sshconfig
   Host a3u-hotel
     HostName <酒店机器人-HDU-IP>
     User <HDU用户名>
     IdentityFile ~/.ssh/<你的私钥>
   ```
3. 验证免密连通性与系统 Python 版本（严禁改动系统 Python）：
   ```powershell
   ssh a3u-hotel "uname -a; python3 --version"
   ```

---

## 2. 零动作只读摸底与部署 HDU 桥接

1. 部署 M12 最新 HDU 桥接包 `.pyz`（自动在远端 `/tmp/nanhu-m10-bridge` 校验 SHA-256）：
   ```powershell
   .\hotelctl.cmd live-a deploy-bridge --ssh-host a3u-hotel
   ```
2. 以默认只读 `observe` 模式启动 A-Live（也可双击根目录 [一键总控台.cmd](../一键总控台.cmd) 选 `1`）：
   ```powershell
   .\hotelctl.cmd live-a start --mode observe --auto-reconnect-tunnel
   ```
3. 查询只读健康、遥测与 2 米净空：
   ```powershell
   .\hotelctl.cmd live-a health --json
   ```
   重点核对：
   - 双槽电量 `battery_pct`（建议 `>= 30%` 再跑舞蹈与长距导航）；
   - 急停 `estop: false`、`alerts: []`；
   - 定位 `localization_ok: true`、`floor: "1F"` 与酒店当前 `map_id`；
   - 2m 净空主路话题 `/perception/pcl_filtered_body`（`pelvis_link`）是否有有效帧。
4. **固件差异兜底**：若酒店机器人不是实验室 `V3.3.23`，启动后先只读核查 `GetDanceTypeList`、`GetMotionList` 与 `MotionCommandService/GetMotionList` 返回名称是否与 [resource_map.json](../modules/module_a_nav/live/resource_map.json) 一致；若缺少对应动作名称，先更新本地映射并复核后再试跑。

---

## 3. 灵心语音应用单实例核对

1. **同一 `AGIBOT_APP_ID` 全网仅允许 1 个实例**。确认实验室无遗留 `local-d` 运行，并确认酒店机器人已绑定比赛独立应用 **`AI_AGENT_4d183159`**（不要动公司原有 `a3u-linksoul.service` / `a3u-rag`）。
2. 确认 [modules/module_d_dialogue/03_hotel_agent_sdk/.env](../modules/module_d_dialogue/03_hotel_agent_sdk/.env) 满足 `HOTEL_SKILL_ISOLATION=true`、`HOTEL_KB_PROVIDER=inline_context`、回环钩子指向 `127.0.0.1:18080`：
   ```powershell
   .\hotelctl.cmd local-d check
   .\hotelctl.cmd local-d start
   .\hotelctl.cmd local-d status
   ```
3. 先做 **1 句中文 + 1 句英文** 对话测试，确认首音响应 `<= 2s` 且云端看板/对话事件正常落库。

---

## 4. 酒店 1F 11 点位标定（`runtime/bindings-hotel.json`）

> 务必确保酒店 1F 工作图已建好并处于稳定定位状态（`localization_ok: true`、`floor: "1F"`）。

11 个标准 `poi_id`（与 [contracts/poi_catalog.json](../contracts/poi_catalog.json) 完全一致）：

| 序号 | `poi_id` | 角色 / 说明 |
| --- | --- | --- |
| 1 | `welcome_origin` | **迎宾原点**（第 1 个采录，用 `--reset-map` 锁定酒店 `map_id`） |
| 2 | `front_desk` | 前台总台 |
| 3 | `self_checkin` | 自助入住机 |
| 4 | `elevator` | 客梯厅（1F 候梯口） |
| 5 | `restroom` | 洗手间入口 |
| 6 | `lobby_bar` | 曜大堂吧 |
| 7 | `restaurant` | 全日餐厅 |
| 8 | `ballroom` | 四季国际宴会厅 |
| 9 | `meeting_stairs` | 二楼会议区指引口 |
| 10 | `luggage` | 行李寄存处 |
| 11 | `charging_station` | 回充桩（仅运维端控制，不对客带路） |

标定步骤：
1. 将机器人遥控至 **`welcome_origin`**，锁定酒店工作图 `map_id` 并采录第 1 个点：
   ```powershell
   .\hotelctl.cmd bindings capture --poi welcome_origin --out runtime/bindings-hotel.json --reset-map
   ```
2. 依次将机器人遥控至其余 10 个点位，逐点采录（不加 `--reset-map`，强制校验同一张地图）：
   ```powershell
   .\hotelctl.cmd bindings capture --poi <poi_id> --out runtime/bindings-hotel.json
   ```
3. 全部 11 点采完后执行离线 + 在线一致性校验：
   ```powershell
   .\hotelctl.cmd bindings validate runtime/bindings-hotel.json --bridge-url http://127.0.0.1:18739 --json
   ```
   必须返回 `"ok": true, "poi_count": 11` 且无 `uncalibrated_template` 或 `< 0.05m` 重合告警。

---

## 5. 现场监护分级验机（统一走 `一键总控台.cmd`）

双击根目录 [一键总控台.cmd](../一键总控台.cmd)（或运行 `.\hotelctl.cmd ops menu`）：
1. 选 **`3`** 跑 **6 项只读自检（`stack-check`）**，选 **`4`** 查看 **四端状态总览**，确认全绿；
2. 选 **`5`** / **`6`** / **`7`** 打开公网看板（`https://mozai.sparkrobot.cloud/hotel/`）、公网大堂大屏（`/hotel/screen`）与本机 OTA 屏；
3. 先停掉 `observe` 模式（选 **`8`**），再选 **`2`** 按提示确认现场有人监护、周围清场且可随时硬件急停后输入 `YES`，启动 `live` 模式（默认读取 `runtime/bindings-hotel.json`）。

分级验收顺序（**每级确认 0 告警后再进下一级**）：
- **L1 · 四语 `PlayTTS`**：抽测 `zh` / `en` / `ja` / `ko` 发音清晰度与音量（按大堂噪音微调）；
- **L2 · 礼仪动作 + `MotionCommandService`**：测试已签收 `hand_heart` / `wave_hands` / `bow_welcome`，以及新接入的 4 个 `mc:*.db`（`greet_wave` / `taiji_pose` / `shrug_apology` / `look_around`）；
- **L3 · 开阔位 2m 净空 + 5 支舞蹈（由短到长）**：先验证站近 `< 2m` 触发 `CLEARANCE_BLOCKED` 硬拦截；再清场依次测试 `simple_action_dance`（14.6s）→ `solo_dance_01`（20.5s）→ `wedding_celebration_01`（27.6s）→ `festival_dance_01`（40.5s）→ `welcome_dance_01`（45.7s）。**注意**：真机舞蹈仅支持遥控器硬件急停，务必全程有人看护；
- **L4 · 11 点位导航 + 交互闭环**：先跑近距 2–3 点往返，再全量遍历 11 点；实测二轮纯肯定确认、中途「取消带路」（停稳返航）、「停一下」（原地停稳）、到点说完再走 + 3s 停留 + 自动 OTA 二维码；
- **L5 · 挑战 3 楼层白名单同步与拦截**：在看板修改 `guest_floors` / `staff_floors` 确认同步至真机 A，验证越权楼层上报 `WHITELIST_BLOCKED`。

---

## 6. 酒店 Wi-Fi ↔ 5G 热点切网与应急处理

- **网络抖动 / 切网**：本机 `local-d` 已启用快速保活与僵尸隧道自动回收（`ServerAliveInterval=5`，`ServerAliveCountMax=2`），切网后约 **5–10 秒** 自动恢复且期间本地语音不受影响；`live-a` WSS 会在 1/2/4/8/10s 退避重连并输出明确中文断链原因（超时/DNS/TLS/网络/401/403）。
- **紧急接管**：本体出现任何异常运动或失联时，**第一时间按原厂遥控器硬件急停**，禁止用关网页、断 SSH 或杀进程代替急停。
- **异常退出遗留旧锁**：若控制机脚本异常退出导致 `live-a stop` 提示「托管锁已丢失」，先确认本地无存活控制器/隧道进程，再执行：
  ```powershell
  .\hotelctl.cmd live-a stop --clear-stale
  ```
- **撤场顺序**：确认机器人停稳 → `一键总控台.cmd` 选 **`9`**（停止 A-Live 控制器、隧道、本机 D 及远端 HDU 桥接）→ 关闭浏览器大屏与看板。

---

## 7. M13.5 现场实测补充（`nanhu_hotel` 9 点位 / SkillPilot `52893` `.mcap` 与分级净空）

- **地图与绑定**：酒店独立工作图 `nanhu_hotel`（`map_id=1798259668456`，基于官方原图克隆并保留 5 条虚拟墙 + `#16` 背后放宽 `0.40 m`），绑定 9 个逻辑点位 / 7 个物理点位（`luggage ↔ front_desk`、`restaurant ↔ elevator` 合法共位），直连原厂 `PlanningNaviToGoal`；切换 `live` 前务必确认已完成重定位且 `localization_ok: true`。
- **SkillPilot `52893` `.mcap` 到点指引动作**：
  - `POST http://10.42.10.12:52893/rpc/aimdk.protocol.MotionCommandService/SendMotionCommand`（白名单 `/agibot/data/resources/(default|custom)/motion/.../*.mcap`；取消发 `cmd_pause=true, cmd_reset=true`）。
  - `restroom` → `default/motion/guide_towards/wbc.mcap`（`7.48 s`）
  - `front_desk` / `luggage` / `self_checkin` / `elevator` / `restaurant` → `custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap`（`7.09 s`）
  - `ballroom` → `custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap`（`6.77 s`）
- **两级净空规则**（URDF 实算肩侧偏 `0.207 m` + 肩到腕 `0.516 m`，屈肘礼仪手势外探约 `0.55–0.68 m`）：
  - 舞蹈（`dance`）与常规/节目表演动作严格保持 **`2.0 m`** 净空；
  - 到点 `.mcap` 指引手势（`clearance_tier="arrival_gesture"`）允许 **`0.5 m`** 净空门槛，仍强制校验 `estop=false`、`charging=false`、`motion_free=true`、`stationary=true`、`alerts=[]`，不满足时静默跳过动作、正常完成四语语音播报。
