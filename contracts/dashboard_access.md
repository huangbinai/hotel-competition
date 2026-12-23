# 共享站看板访问

`PUBLIC_BASE_URL` 的路径为 `/hotel` 时启用。前缀只在代理剥离一次。店长登录、PMS 员工登录、机器人设备认证和内部上报分别校验。浏览器管理令牌不写入 URL、日志或 Cookie。

- `POST /api/auth/login` 沿用原有店长登录。管理 API 的读写均使用 `Authorization` 请求头中的 Bearer 令牌。无效、过期或非当前店长的令牌返回 401。匿名 `GET /api/health` 只提供健康状态、部署模式、模拟器开关、时间、数据库及机器人和 PMS 在线布尔值。完整健康详情需店长身份。
- `/ws/dashboard` 只接受本站 Origin。连接后 5 秒内首帧发送 JSON 对象，`type` 为 `dashboard.auth`，`token` 为登录返回的店长令牌。校验通过后才订阅并发送 `dashboard.snapshot`。失败或过期以 1008 关闭，重连重新认证。`refresh` 和后续事件格式不变。
- 大堂 `GET /api/screen/state` 和 `GET /api/screen/stream` 只提供屏幕内容。前台沿用 [PMS 独立员工会话](pms_embed.md)。不向公网开放 D 的 `/api/hub/events` 上报路径。机器人接入继续遵守[设备协议](robot_ws_protocol.md)。

## 酒店资料、房态与派发

- `GET /api/dashboard/content` 在所有部署模式下均需要店长身份。返回 `version`、`published_at`、`items`。仅提供当前已审核且未过期的中文速查条目，含 `kind/title/body/floor/source/conditions`，未发布时版本为 null、列表为空。酒店资料不授权移动，不提供原文件、房号、客人信息、草稿或管理写接口。
- `pms_summary.inventory_source` 为 `sandbox/connected/unknown`。`occupancy_state` 和 `replenishment_state` 各自为 `missing/stale/current`。必须已同步、有完整数据、在线、同步时间为酒店当地当日、房态日期为今天、三日预测起始日为明天且不超过三倍同步周期（最短 30 秒）才显示当前。`vip_welcome_count` 为累计去重的指定迎宾任务，包含未完成，不代表会员数量。
- `guide_stats` 按语音申请统计 `requested/accepted/arrived/failed`。D 的 `dispatch_requested=true` 计申请，Hub 的 `reason=guide_accepted` 记录明确受理，A 报告目标到达计到达，拒绝、取消及无效申请计失败。回程不重复计到达。旧事件缺受理凭据时不推断。
- `poi_catalog.json` 的 `voice_triggers` 仅供候选提示。D 只对 `guide_targets` 中唯一的明确目标允许申请。缺字段、目的地含糊、未知地点和运维点均不得通过语音直接派发。楼层介绍与 1F 导引终点分开，实时梯控权限以 A 的当前版本回执及本机拦截为准。
- `guide_name_zh`、`guide_name_en` 是跨楼层场所的实际导引终点名称。D 的受控申请和 Hub 的默认引导播报使用该名称。其余点位沿用 `name_zh` 和 `name_en`。
- `SHOW_OTA_QR` 为兼容事件名，无已核实评价链接时显示原预订平台操作说明，不承诺奖励、不指定星级。`/screen` 仅为可选活动展示。

## 入住与接待的管理接口

- 所有写入、入住会话和接待履历查询均需店长身份。`POST /api/checkin/sessions` 与 `/{session_id}/transition` 依照 [入住契约](checkin_fsm.schema.json) 提交必填项。开始可选 `guest_salutation`、已完成到机接待的 `pms_task_id`。到机接待号只可关联一次。仅 `PMS_INVENTORY_SOURCE=sandbox` 接受模拟到达和模拟机具，模拟机具须对应模拟到达。推进可选语言和受控原因。无效输入 422 且不回显原值。冲突 409 带最新 `session`。`/cancel` 只结束引导，`/handoff` 另建人工待办。重启、断线或抢占不恢复旧动作。
- `GET /api/reception/runs` 仅返回匿名执行记录。`POST /api/reception/runs/{pms_task_id}/cancel` 与 `/api/robot/cancel-nav` 共用单次停发逻辑。等待设备同号终态，超时转待核。`POST /api/alerts/{alert_id}/ack` 只记首次接手，`/resolve` 需先接手并提交契约内 `resolution_code`，两者分别持久化。
- 摘要保留原 KPI，增加 `as_of`、`data_integrity`、`checkin_breakdown` 和 `reception_breakdown`。按累计结束业务及待核对计分母，单纯接单不计。入住仅 `completed_verified` 进入分子，旧版 DONE 保留但不推断验证成功。坏事件跳过并公布数量。分项 `degraded_count` 与待核对可重合，不将两项相加作为分母。`completion_breakdown` 提供综合 KPI 的分子、分母。`pms_summary.bridge.occupancy_consistent` 为假时隐藏未核实的入住率。
