# 酒店语音实例的同进程回调候选

当前交付只涉及本地源码和离线演练。现有 4090 酒店语音实例、独立 Bridge、云端路由和机器人均未安装此适配器。现场接线前仍以[部署复核记录](09-CLOUD-AND-AI.md)为准。

## 运行离线演练

在仓库根目录执行任一命令。

```powershell
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py callbacks
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py callbacks --json
```

`0` 表示本机全部断言通过，`1` 表示演练失败，`2` 表示参数无效。命令只接受帮助与 `--json`，无需设备、模型、凭据或专库。脚本使用 Hub 的 `DDialogueClient`、HTTPX 内存 ASGI 传输和合成语音宿主，不监听端口，也不启动 SDK。`hotelctl ai` 仍单独检查既有 D 回环服务与脱敏路由清单。

| 结果 | 含义 |
|---|---|
| `hooks.mute_roundtrips=4` | 同节目静音两次，恢复两次。每次检查主动问候门控、控制状态、节目编号和静音代次。 |
| `hooks.checkin=40`、`accepted_cues=40` | 四语各覆盖 10 个入住状态，逐条核对受控话术及入队。 |
| `hooks.service_completed=8`、`hooks.ota_triggers=12` | 四语各验证两种服务完成事件。另有四次入住 `DONE` 引发快照更新。 |
| `rejections_checked=5` | 单独检查错节目恢复、抢占、数字冒充布尔值、门控不一致和入队被拒。故障注入所需的静音切换单列，不计入上面的四次。 |

演练始终保留 `remote_callbacks_verified=false`、`playback_verified=false`、`screen_verified=false`、`field_accepted=false` 和 `production_ready=false`。快照只表明本进程记录了展示请求，入队只能确认宿主接收了话术。

## 宿主接线条件

[适配器](../modules/module_d_dialogue/03_hotel_agent_sdk/hotel_callbacks.py)提供 `create_hotel_callbacks(runtime)`，返回 Starlette ASGI 路由。依赖宿主的 Starlette 和酒店 D 现有模块。宿主进程需要按[回调契约](../contracts/hotel_callbacks.md)提供以下同步、线程安全且快速返回的绑定。

| 绑定 | 要求 |
|---|---|
| `control_state` | 主动问候路径实际共享的 `DialogueControlState`。不能同时注册无回执的 `on_checkin_fsm` 投递回调，以免重复入队。 |
| `is_proactive_blocked()` | 读取主动问候入口实际使用的布尔开关。宿主无法观测该开关时不得伪造读数。 |
| `accept_checkin(record)` | 将经审定的四语提示交给现有语音队列。只有返回布尔 `True` 才确认接收。外部 `detail`、`spoken_text` 不进入队列、日志或回执。 |
| `ota_manager` | 现有 `OtaReviewManager`。核对返回值和再次读取的状态，包括来源、匿名会话、语言、动作、活动状态、计数和有效时长。沿用最短 5 秒限幅。 |

现有 `a3u-rag` 的 `LinkSoulAsrHandler` 和 HTTP 问答服务是不同入口。需要在拥有语音控制权的**同一进程**装配一次，确保同一状态只有一个写入入口。不能在独立问答进程另建一套控制状态来确认节目静音。已有实例专供酒店，设备绑定、实际门控和播音队列仍需逐项核实。如果宿主尚无这些能力，保留禁用状态。

候选只接受直连 `127.0.0.1`，检查来源、服务地址和 Host，拒绝浏览器 Origin 及转发头。仅支持 JSON 请求，正文上限 16 KiB。主机必须另外限制本机调用权限，不得将候选挂到公开反向代理。跨机鉴权和传输方式需独立设计与验收。此处未配置监听、代理或额外的 LinkSoul 实例。

## 失败处理与现场待核

- 节目归属检查、写入与回读串行执行。错节目请求返回 `409`。入队被拒、回执与实际门控不一致或宿主不可用返回 `503`。恢复时即使本地记录已解除静音，只要实际门控仍阻塞，下一个节目也不能接管。Hub 应保留 `D_RESTORE_UNCONFIRMED`，由现场人员核对门控。主动问候暂停不代表扬声器静音。
- 入住 `DONE` 和 `service_completed(checkin_done)` 按既有接口独立验证。当前 [Hub](../hub/checkin_fsm.py) 在 `DONE` 后还发送服务完成通知，并自行广播一次亮码。两个 D 回调都可能更新 OTA 快照，重复亮码、倒计时刷新和通知去重仍需联调。上表 12 次统计不能当作 12 次独立住客服务。
- 失败可能发生在队列接收后或 OTA 状态已经改变后，禁止据错误响应推断完全没有副作用。现有请求缺少每次投递的独立幂等编号，入队和亮码暂不承诺跨进程或跨重试去重。现场先核对原记录，避免无条件重发。
- 现场需分别验证设备绑定、单实例归属、实际主动迎宾暂停与恢复、四语提示确实可听、屏幕展示和网络隔离。真实声学首音采集另见[首音证据](16-AUDIO-EVIDENCE.md)。
