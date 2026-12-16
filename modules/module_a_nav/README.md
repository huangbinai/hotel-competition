# Module A · 导航定位、运动控制与梯控（`da2df29` 真机部署包 + Mock A）

本目录包含 **A 模块**（基于智元 A3-Ultra V3.3.x ROS 2 / AimDK）两部分资产：

1. **`nanhu_nav/`**（来自交付包 `A3-Ultra-导航新机部署包-da2df29`）：
   - `nanhu/navigation/hub/`：严格实现 `contracts/robot_ws_protocol.md` v1.0 的出站 WSS 客户端（`Controller`、`Simulation`、`Observer`、`Journal`、`protocol.py`、`client.py`）；
   - `nanhu/navigation/poi_catalog.json`：与 [contracts/poi_catalog.json](../../contracts/poi_catalog.json) 完全一致的 11 点位注册表；
   - `hdu/{readonly,mapdesk,trial}/`：HDU 侧只读遥测、地图管理、受控试行二进制包（`.pyz` 与 `SHA256SUMS` 原样保留，**严禁改动**以免校验失败）。
2. **`mock_robot.py`**：轻量纯软件 Mock A 仿真客户端，供 CI 自动化回归测试与无地图文件离线演示使用。

---

## 协议与硬件红线

1. **只通过主动出站 WSS 对接云端 Hub**：
   - 协议规范全文：[contracts/robot_ws_protocol.md](../../contracts/robot_ws_protocol.md)
   - 生产连接地址：`wss://<PUBLIC_DOMAIN>/ws/robot?device_id=a3u-nanhu-01`
   - 鉴权请求头：`Authorization: Bearer <ROBOT_DEVICE_TOKEN>`
2. **必须对齐的 11 个标准 POI 点位**：
   - 清单文件：[contracts/poi_catalog.json](../../contracts/poi_catalog.json)
   - SLAM 建图、绑定与 `goto(poi)` 必须使用上述 `poi_id`。
3. **三条本机安全闭环红线**：
   - 心跳超时（5s 无有效递增 `hub.pong`）本机安全中止舞蹈与非紧急远程动作；
   - 收到 `cmd.check_clearance_2m` 或 `cmd.play_dance` 前，本机校验半径 `2.0m` 净空；
   - 缓存 Hub 下发的 `cmd.sync_floor_whitelist` 客人/员工楼层白名单，乘梯前在本机做硬拦截。
4. **严禁修改机器人 HDU / MDU / ADU 系统配置**或向 MDU 部署二开程序；禁止将 `.env`、真实地图底图、`*.sqlite*` 或机器人凭据提交至 Git。

---

## 运行 `nanhu.navigation.hub` 联调

在 `modules/module_a_nav/nanhu_nav` 目录下执行（需提前导出工作地图快照至 `.local/navigation/map.json` 并注入环境变量 `ROBOT_DEVICE_ID` / `ROBOT_DEVICE_TOKEN`）：

- **本机模拟模式（连接本机调试 Hub）**：

```bash
python -X utf8 -B -m nanhu.navigation.hub --mode simulation --base ws://127.0.0.1:8080 --map .local/navigation/map.json
```

- **现场只读遥测模式（对接云端 HTTPS/WSS 域名 + 本机 HDU 18734 只读采集器）**：

```bash
python -X utf8 -B -m nanhu.navigation.hub --mode observe --base "$ROBOT_HUB_BASE" --map .local/navigation/map.json
```

> **HDU 现场部署注意**：
> - `nanhu.navigation.hub.client` 强制仅允许本机 `ws://127.0.0.1` 或外部 `wss://`。在现场 `lan_fallback` 模式下，请通过受控 SSH 本地端口转发（`ssh -N -L 127.0.0.1:18080:127.0.0.1:8080 <hub_host>`）以 `ws://127.0.0.1:18080` 接入，避免暴露无加密局域网端口。
> - 实测测试机 HDU 上若同时运行了 `mozai-telepresence`（占用 `127.0.0.1:8080`），切勿与 Hub 本机端口冲突；在 HDU 上请通过公网 `wss://` 域名或独立转发端口（如 `18080`）连接 Hub。
