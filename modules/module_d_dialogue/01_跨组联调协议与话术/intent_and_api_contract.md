# 角色 D 跨模块联调接口契约（云端预对齐版）

> **目的**：在无真机阶段，提前与 **A（导航运控）**、**B（PMS业务适配）**、**C（看板与编排）** 对齐数据结构与枚举值，待真机到达与 LinkSoul 二开接入时直接对接，避免返工。

---

## 1. D → A（导航定位与运动控制）：大堂带路意图下发

当 D 识别到客人有带路需求时，解析 `[ACTION:goto(<poi_id>)]` 并调用 A 暴露的 `goto(poi)` 状态机接口。

### 1.1 统一 POI 枚举表（须与 A 的建图标定点位一致）

| `poi_id` | 中文点位名 | 常见用户口语触发词 | 备注 |
|---|---|---|---|
| `welcome_origin` | 迎宾原点 | 回原点、归位 | A 到达后自动返航 |
| `front_desk` | 前台 | 前台、总台、办入住、开发票、退房 | 1 楼核心区 |
| `self_checkin` | 自助入住机 | 自助机、自助入住、刷身份证机、房卡机 | 到达后衔接挑战任务 2 |
| `elevator` | 电梯口 | 电梯、上楼、去客房、去12楼/13楼/18楼 | 衔接挑战任务 3 |
| `restroom` | 洗手间 | 洗手间、厕所、卫生间、WC | 1 楼公共洗手间 |
| `luggage` | 行李寄存 | 行李寄存、存包、放行李 | 1 楼寄存区 |
| `lobby_bar` | 曜大堂吧 | 大堂吧、喝咖啡、下午茶 | 1 楼 |
| `ballroom` | 四季国际宴会厅 | 宴会厅、四季厅、年代厅、婚宴、开会 | 1 楼会宴区 |
| `meeting_stairs` | 二楼会议区指引口 | 2楼会议室、中兴厅、科创厅、集贤厅、科圣厅、智慧厅、菱舟厅 | 引导至扶梯/电梯口 |

### 1.2 回调状态订阅（A → D，触发对应语音播报）
```json
{
  "event": "nav_status",
  "poi_id": "self_checkin",
  "status": "STARTED | AVOIDING_OBSTACLE | CANCELLED | ARRIVED | FAILED",
  "timestamp": "2026-12-15T11:30:00+08:00"
}
```

---

## 2. B → D（PMS / 房态系统适配）：脱敏业务事件推送

B 的 PMS 适配层仅推送**脱敏后**字段，D 严禁在日志或语音中拼接输出敏感明文。

```json
{
  "event": "pms_vip_arrival",
  "guest_surname": "陈",
  "salutation": "先生",
  "vip_tier": "VIP",
  "room_ready": true,
  "timestamp": "2026-12-15T14:05:00+08:00"
}
```

---

## 3. D ↔ 全员联调：自助入住机状态机事件（挑战任务 2）

```json
{
  "event": "checkin_fsm_state",
  "session_id": "chk_20261215_001",
  "state": "ARRIVED | WAIT_ID | WAIT_FACE | PAY_NOTICE | ISSUE_CARD | DONE | ERR_RETRY | ERR_CARD_EMPTY | ERR_ESCALATE_HUMAN",
  "retry_count": 1,
  "lang": "zh"
}
```
- D 收到状态变更后，立即查表播报《04_特殊场景话术库_入住引导_梯控_OTA.md》中对应的语种话术与手势指令；当 `state == ERR_ESCALATE_HUMAN` 或 `ERR_CARD_EMPTY` 时，D 播报安抚语并触发前台人工接手通知。

---

## 4. D → C（店长端服务看板 & 大屏交互）：事件埋点与 OTA 联动

### 4.1 对话与迎宾事件上报（支撑 C 看板统计平均响应时间、任务完成率、TOP 需求）
```json
{
  "event": "dialogue_turn_metrics",
  "session_id": "dlg_20261215_042",
  "timestamp": "2026-12-15T15:12:08+08:00",
  "trigger_type": "proactive_vision | wake_word | multi_turn",
  "lang": "zh | en | ja | ko",
  "wakeup_to_first_audio_ms": 1180,
  "route": "fast_faq | rag_llm | nav_action | checkin_fsm | guardrail",
  "demand_category": "餐饮时间 | 楼层包厢 | 周边游玩 | 入住政策 | 大堂带路 | 设施借用 | 会议婚宴 | 其他",
  "resolved": true,
  "escalated_to_human": false
}
```

### 4.2 大屏联动指令（D → C，支撑加分 P3 OTA 激励展示）
```json
{
  "event": "ui_screen_action",
  "action": "SHOW_OTA_QR",
  "lang": "zh | en | ja | ko",
  "duration_sec": 30,
  "timestamp": "2026-12-15T15:12:45+08:00"
}
```
