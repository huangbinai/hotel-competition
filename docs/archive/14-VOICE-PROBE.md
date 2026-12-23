# M8.23 · A3U 语音与表情只读核查

`hotelctl voice` 只回答三个问题。语音开关报告了什么值，本次临时查询号在 TTS 队列中是什么状态，表情资源列表有多少项。**即使三项都读到，也没有听测结果或运动授权。**

## 2026 年 12 月 22 日现场记录

经负责人确认监护、运动未使能并授权本轮只读核查。北京时间 10:36:13 至 10:36:15，`voice` 完整返回 `PASSIVE / RUNNING`、告警 0 条、`voice_enabled=false`、本次查询号 `TTSStatusType_NOTInQue`、表情资源 25 项。10:36:34 至 10:36:35，`tts` 默认只读检查通过，交互模式 `normal`，语音开关仍为关闭，`attempted=false`。10:36:52 至 10:37:06，独立 `observe` 窗口前后均为被动运行、告警 0 条，采样 20 对。以上三项均返回 0，窗口已结束。

检查当时尚未绑定「嘉兴雷迪森酒店SDK_新」。负责人随后确认已绑定，之前的开关读数不代表绑定后的状态。本轮没有调整语音开关、播放音频、采集麦克风或切换应用。声学首音、真实酒店问答和急停解除均未确认。12 月 18 日的单句听测只对应当时的原生 TTS。

## 2026 年 12 月 18 日现场记录

北京时间 17:34:50 至 17:34:51，主会话完成一次授权只读核查，退出码 `0`。前置运控为 `PASSIVE / RUNNING`，告警列表 0 条。`voice_enabled=false`，本次随机查询号返回 `TTSStatusType_NOTInQue`，表情列表共 25 项。没有打开语音、播报或播放表情，首音时延未知。此窗口已结束。

## 现场执行

仅在已获现场授权、有人监护、运动未使能时执行。使用已核实主机指纹的本地 SSH 别名。不要把账号、IP、密钥或其他连接参数当成别名传入。出现报警、设备状态变化或无法确认现场条件时，暂停检查并交给现场负责人。

从仓库根目录运行一次。`$env:HDU_ALIAS` 应已指向获准的别名。去掉 `--json` 可改为文字输出。

```powershell
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py voice --ssh-alias "$env:HDU_ALIAS" --json
```

1. 先串行查询 `GetAction` 和 `GetAlertList`。只有明确读到 `PASSIVE / RUNNING` 及空告警列表才继续。告警缺失、格式异常或非空都会终止后续查询。这里只检查查询前的状态，不能证明整个窗口安全或物理急停已解除。
2. 依次查询 `GetVoiceEnable`、`GetAudioStatus` 和 `GetResourceList`。音频请求使用一次性随机跟踪号，不查询业务会话。资源请求限定为表情类型 2。
3. 远端只在内存处理响应，返回前置状态、开关、音频枚举与列表项数。本机再检查字段和类型。工具不保存原始回包，不展示跟踪号、资源名称、路径、告警详情和 SSH 诊断。

工具不切换模式，不调整音量，不播放音频或表情，不录音、不订阅话题、不接管 LinkSoul，不安装程序或修改机上配置。远端运行限时 15 秒，超时再给 3 秒退出，本机 SSH 最长等待 30 秒。每个 RPC 的连接和读取超时为 1.5 秒。

## 结果怎么读

| 字段 | 含义与限制 |
|---|---|
| `before.passive_running`、`before.alerts` | 前置状态是否确认，以及当前告警数。告警数为 `null` 表示未知。 |
| `voice_enabled` | 仅接受明确布尔值。`false` 代表接口报告开关关闭，无法判断扬声器能否发声，也不能判断酒店 D 是否按节目要求静音。 |
| `audio_status` | 仅代表本次查询。`TTSStatusType_NOTInQue` 允许设备省略跟踪号或返回空串，不能据此推断全局空闲或实际播音。其他已知状态需匹配本次跟踪号。错号或未知枚举记为 `null`。 |
| `expression_count` | 只计返回列表中类型均为表情的条目。空列表记为 `0`，缺列表或混入其他类型记为 `null`。数量无法证明资源可播放或已绑定节目。 |
| `start`、`end` | 本机执行窗口时间，包含本地时区偏移。两者之差不能当成语音响应时延。 |
| `capture_complete`、`issues` | 前置通过并读全三项时为 `true` 和空列表。关闭开关或空列表仍属于读数完整。 |
| `playback_verified`、`motion_authorized`、`field_accepted`、`first_audio_ms` | 前三项固定为 `false`，首音固定为 `null`。 |

退出码 `0` 表示读数完整，`1` 表示未完成，`2` 表示命令行参数错误。连接失败或结果格式异常时没有可用读数，按 `issues` 判断原因。

| `issues` 中的值 | 后续处理 |
|---|---|
| `busy` | 与 `hotelctl observe` 共用本机互斥和冷却。有效摘要返回后保留 5.1 秒间隔。传输中断或摘要无效时保留从窗口开始计算的 55 秒保护。不要删除锁文件或换别名绕过限制。 |
| `before` | 由现场负责人核查运控和告警。工具不清除告警，不自动重试。 |
| `voice_enabled`、`audio_status`、`expression_count` | 对应读数未知。保留其他可用读数，按本体版本核对厂商协议。 |
| `transport`、`invalid` | 检查已核准的本地 SSH 环境、连接和主机身份，或核对别名格式、摘要格式。不要关闭主机指纹检查。 |

## 离线验证与现场签收

下列测试使用合成回包与临时文件，禁止真实 HTTP 和 SSH 调用。

```powershell
D:/esp/python.exe -X utf8 -B -m pytest -q tests/test_m8_voice_probe.py tests/test_m8_robot_observe.py tests/test_m8_observation_dashboard.py
```

现场摘要单独记入[任务板](04-TASK-BOARD.md)，历史结果见[机器人只读记录](07-ROBOT-READINESS.md)。实际唤醒、声学首音、播报可懂度、表情播放、节目静音与恢复均须另行验证。首音记录按[首音证据说明](16-AUDIO-EVIDENCE.md)核查。
