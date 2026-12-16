# Module A · 导航定位、运动控制与梯控（待 A 队友接入）

本目录当前预留给 **A 模块**（基于智元 A3-Ultra ROS2 / AimDK）。

## 给 A 队友的快速接入清单

1. **只通过主动出站 WSS 对接云端 Hub**：
   - 协议规范全文：[contracts/robot_ws_protocol.md](../../contracts/robot_ws_protocol.md)
   - 生产连接地址：`wss://<PUBLIC_DOMAIN>/ws/robot?device_id=a3u-nanhu-01`
   - 鉴权请求头：`Authorization: Bearer <ROBOT_DEVICE_TOKEN>`
2. **必须对齐的 11 个标准 POI 点位**：
   - 清单文件：[contracts/poi_catalog.json](../../contracts/poi_catalog.json)
   - SLAM 建图与 `goto(poi)` 状态机必须使用上述 `poi_id`。
3. **三条本机安全闭环红线**：
   - 心跳超时（5s 无 `hub.pong`）本机安全中止舞蹈与非紧急远程动作；
   - 收到 `cmd.check_clearance_2m` 或 `cmd.play_dance` 前，本机传感器必须校验半径 `2.0m` 净空；
   - 缓存 Hub 下发的 `cmd.sync_floor_whitelist` 客人/员工楼层白名单，乘梯前在本机做硬拦截。
4. **严禁修改机器人 HDU / MDU / ADU 系统配置**或向 MDU 部署二开程序。

## 无真机联调（M1 起提供）

- `mock_robot.py`（将在 M1 创建）：严格按 `robot_ws_protocol.md` 实现的仿真 WebSocket 客户端，用于无真机全链路联调与 CI 测试。
