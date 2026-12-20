# 酒店 D 同进程回调候选

适用于 M8.27 候选适配器。沿用 `DDialogueClient` 请求和[节目回执](robot_ws_protocol.md)规则。既有实例尚需接线验证。只允许受控直连回环，拒绝转发头。不得自行创建 SDK 客户端、启用新监听或替换宿主。所有必需宿主能力必须显式注入。

- `POST /api/control/proactive-mute` 接收非空 `program_id`、严格布尔 `muted` 及对应 `reason`。以宿主 `control_state` 读回节目编号和静音状态，并核对实际主动问候门控 `is_proactive_blocked()` 的布尔值。仅全部一致返回 `ok=true`、`program_id` 和 `proactive_muted`。同一节目可重复静音或恢复，静音中拒绝其他节目抢占或恢复，未静音仅可重放已确认归属的恢复。检查与更新须串行。`GET /api/control/proactive-mute` 只读。回执不代表扬声器静音。
- `POST /api/event/checkin_fsm` 要求非空 `session_id`、[有效状态](checkin_fsm.schema.json)、非负整数 `retry_count` 和 `lang`。仅按受控话术构建记录，`accept_checkin(record)` 必须明确返回布尔 `true` 才确认入队。入队不代表听到。`DONE` 后的服务完成由 Hub 另行通知。
- `POST /api/event/service_completed` 要求非空 `session_id`、`event` 为 `checkin_done` 或 `nav_arrived` 及 `lang`。若提供 `duration_sec` 须为正整数。须确认宿主 `ota_manager` 对应快照才返回成功。不得将本地快照等同于屏幕已亮码。
- 语言限定 `zh/en/ja/ko`。`detail`、`spoken_text` 兼容接收后丢弃。禁止转述外部正文或异常原文。参数无效、宿主失败、状态缺失或不匹配均不得确认成功。
