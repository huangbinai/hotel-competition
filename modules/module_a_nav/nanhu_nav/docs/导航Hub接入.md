# 导航控制台与 Hub 联调

适用 `robot_ws_protocol` v1.0 和 [POI 注册表](../nanhu/navigation/poi_catalog.json) v1.0.0。编辑器、出站客户端和只读采集器独立运行。打开编辑器不会连接 Hub。

## 绑定工作地图

1. 在导航控制台核对地图、机器人位置和箭头朝向。点位库可选遥控器原图点，也可以在图上拖出方向，或在定位稳定时选择「定位标点」。先保存草稿。
2. 打开「标准点位 → 地图设置」，核实迎宾原点和充电等待点。没有充电点时可留空。首次读取的默认原点需要现场复核。
3. 回到「标准点位」，按现场位置选择对应点，核对坐标、朝向与来源。可分批保存。每个图上点只能绑定一次。变更原点或充电等待点前，先解除相关绑定并保存。
4. 点击「保存绑定与草稿」，重开检查绑定数量。用「导出配置」或「导入导出 → 导出当前地图与路线」保存 JSON 到本机私有目录。试行单不包含 Hub 绑定。
5. 绑定随本机地图版本保存，不写回遥控器。更换底图或原图点后重新核对。客户端启动时读取导出的快照，修改后需重新导出并在空闲时重启客户端。不同编辑存档之间不会自动同步。

全部 11 个目标位于 1F，包括二楼会议区指引口。没有按名称、序号或语音触发词自动配对。前台等普通目的地不得占用原点或充电等待点。自助入住机、电梯口和充电桩的后续流程来自注册表，抵达电梯口不会自动乘梯。

本轮独立只读编辑器使用 `8736` 端口。需要重新打开同一份存档时，在本工作树根目录执行

```powershell
rtk proxy python -X utf8 -B -m nanhu.navigation --mode field --port 8736 --db .local/navigation/hub-editor.sqlite --open
```

原 `8734` 页面保留独立草稿。请固定在同一个编辑器中继续标点。

## 本机验证

从独立工作树根目录运行，使用安装了 `requirements.txt` 和测试依赖的 Python。以下测试动态申请回环端口，不占用 HDU 只读转发端口，不需要现场地图、密钥或外部 Hub。

```powershell
rtk proxy python -X utf8 -B -m pytest -q tests/test_navigation_poi.py tests/test_navigation_hub.py tests/test_navigation_ui.py
```

已在本机运行调试 Hub 时，可在当前进程环境注入专用测试值 `ROBOT_DEVICE_ID`、`ROBOT_DEVICE_TOKEN`。不要把密钥放进命令行、URL、配置导出或 Git。将上述导出文件放在 `.local/navigation/map.json` 后运行

```powershell
rtk proxy python -X utf8 -B -m nanhu.navigation.hub --mode simulation --base ws://127.0.0.1:8080 --map .local/navigation/map.json
```

模拟仅连接本机回环。心跳带 `SIMULATION` 告警。距离默认未知，仅模拟可追加 `--clearance-m 1.99` 或 `--clearance-m 2.0` 比较边界。两次请求必须使用不同的 `cmd_id`。模拟软急停会持久锁定该演练存档。协议没有解除指令，需另建独立演练环境再测。

## 现场只读接入

需先核实 HDU 只读采集器、授权的回环转发和地图一致。使用只读环境独立设备凭据，并将经确认的 `wss://域名` 根地址放入 `ROBOT_HUB_BASE`。仅当允许向该域名发送定位数据时运行

```powershell
rtk proxy python -X utf8 -B -m nanhu.navigation.hub --mode observe --base $env:ROBOT_HUB_BASE --map .local/navigation/map.json
```

客户端主动连接 `/ws/robot?device_id=…`，使用 Bearer 请求头，不接受重定向或 URL 密钥，外部连接强制 WSS。每秒发送一次全量心跳，Hub 应在 0.5 秒内回带时区的 `hub.pong`。超过 5 秒无有效响应或断连时，模拟端中止远程表演，保留本机避障暂停和回充。重连等待 1、2、4、8、10 秒，之后保持 10 秒。每次连接先发全量心跳，再发送待发事件。

只读模式从现有采集链路获取状态，可以接收楼层策略。拒绝导航、语音、表情、动作、舞蹈、手势和软急停执行。没有可用的实测净空时拒绝扫描请求，返回 `CLEARANCE_UNAVAILABLE`。现场紧急处置仍须使用原厂手段。当前没有接入真实动作、安全姿态、净空扫描、梯控或提示语音驱动，未验证公网 Hub 和真机运动。

## 消息验收

| 请求或场景 | 检查结果 |
| --- | --- |
| `cmd.goto_poi` | 必须已绑定目的地，自动返程还需已绑定原点。先 ACK 和 STARTED，匹配任务与票号后才报告 ARRIVED。返程单列 RETURNING_ORIGIN 和原点 ARRIVED。充电桩的到达只表示到桩。 |
| `cmd.cancel_task`、`cmd.estop` | 核对当前任务，拒绝跨任务取消和取消保护性回充。模拟软急停终止活动并锁定。 |
| `cmd.check_clearance_2m`、`cmd.play_dance` | 每次新舞蹈指令重新测量，距离小于 2 米回报 CLEARANCE_BLOCKED。无读数不填正常值。 |
| `cmd.play_tts`、`cmd.set_expression`、`cmd.play_action`、`cmd.play_dance`、`cmd.checkin_gesture` | 模拟动作互斥，按 STARTED 和 COMPLETED、FAILED 或 ABORTED 上报。模拟语速范围为 0.1 到 10。 |
| `cmd.sync_floor_whitelist` | 按 updated_at 拒绝旧版本。每次本地调用 `Controller.elevator` 都重查角色和楼层，不授权时上报 WHITELIST_BLOCKED，模拟提示语音。协议没有远程发起乘梯指令。 |
| 重复或重启 | 同一 cmd_id 同内容重发原 ACK 及已记录的最后结果，异内容拒绝。重复 task_id 不再派单。未完成导航重启报 FAILED，未完成表演报 ABORTED。 |

设备和模式隔离的 SQLite 存档位于 `.local/navigation/hub/`。包含指令摘要、回执、待发事件和楼层策略，不保存设备令牌或播报原文。Hub 需按 `msg_id` 去重。协议没有事件确认帧，成功写入连接后移除待发记录，不能证明服务端已入库。

待与 Hub 核定的约定包括朝向用弧度，未知电量、充电、急停和无效位置使用 `null` 并附告警，缺失关键读数时用 `FAULT`。手势回执暂用 `session_id` 作为 `program_id`，序号为 0。楼层同步和空闲软急停仅回 ACK。正式接入前需核实这些字段、Hub 域名和设备授权。
