# HTTP 接口与团队联调

[项目首页](../README.md) · [前台操作](usage.md) · [配置服务地址](deployment.md#局域网部署)

团队联调用负责人分享的局域网地址。例如服务地址为 `http://192.168.1.100:8082`，先访问 `http://192.168.1.100:8082/health`，确认 `status` 为 `ok`，再打开 `http://192.168.1.100:8082/docs`。

[本机在线文档](http://127.0.0.1:8082/docs)列出 29 个接口的参数、响应、示例和错误码。宽屏可搜索，窄屏用下拉列表。14 个支持在线试调并收录于 [/openapi.json](http://127.0.0.1:8082/openapi.json)，15 个前台接口仅供查阅。

`GET` 查询，`POST` 提交，`PUT` 修改。发送 JSON 时设置 `Content-Type: application/json`。试调 `POST` 会更改当前业务数据。领取任务无需登录，联调时请先与队友协调。

## 接口速查

| 权限 | 方法和路径 | 用途 |
|---|---|---|
| 公开 | `GET /health` | 服务和数据库状态，正常返回 `status=ok` |
| 公开 | `GET /api/sandbox` | 同时获取订单、房态、入住统计、任务和耗材预测 |
| 公开 | `GET /api/orders/{order_id}` | 查单笔订单。姓名只保留可识别的姓，如 `张**`，无法识别时显示 `***` |
| 公开 | `GET /api/rooms` | 实时房态。`available` 空闲、`reserved` 已预留、`occupied` 在住 |
| 公开 | `GET /api/rooms/calendar` | 可传 `start=YYYY-MM-DD`。`stays` 为各房间安排，`unassigned` 为待分房预订 |
| 公开 | `GET /api/occupancy` | 入住率、续住、退房和未来三天预订数 |
| 公开 | `GET /api/tasks` | 查派单和接单记录 |
| 公开 | `POST /api/tasks/claim` | 领取任务 |
| 公开 | `POST /api/tasks/{task_id}/ack` | 提交接单回执 |
| 公开 | `GET /api/forecast` | 三天工作量 `days` 和各耗材需求 `items` |
| 公开 | `GET /api/replenishment` | 明日需求、补货量、预警等级和预计缺货日，见[耗材配额和公式](usage.md#预测与预警) |
| 前台 | `POST /api/sandbox/events` | 提交入住、续住、退房等业务事件 |
| 前台 | `POST /api/sandbox/stock` | 用 `{"item":"water","stock":10}` 把矿泉水库存设为 10 瓶 |
| 前台 | `POST /api/sandbox/reset` | `{"confirm":true}` 重建演示数据，**会清空业务变更** |

**订单顺序**　网页默认按预订时间从新到旧显示。`GET /api/sandbox` 的 `orders` 不保证顺序。取最新订单请按 `booked_at` 降序排列，同姓住客用 `order_id` 区分。

## 前台登录与调用

本机地址和局域网地址使用独立的[前台密码](deployment.md#前台密码)。在同一浏览器、同一服务地址登录后即可试调业务事件、库存和重置接口。脚本需保存登录响应 `Set-Cookie` 中的 `hotel_b_staff`，后续请求通过 `Cookie` 回传。会话有效期固定为 30 分钟，绑定客户端 IP。换 IP、退出或服务重启后需重新登录。

Python 示例只用标准库。输入密码后打印会话到期时间和营业日，随后退出登录。跨机调用请将 `base` 中的 `127.0.0.1:8082` 换成实际地址和端口，保留 `/api/staff`。

```python
import json
from getpass import getpass
from urllib.request import HTTPCookieProcessor, Request, build_opener

base = "http://127.0.0.1:8082/api/staff"
client = build_opener(HTTPCookieProcessor())
headers = {"Content-Type": "application/json"}
body = json.dumps({"password": getpass()}).encode()

with client.open(Request(base + "/login", body, headers), timeout=5) as response:
    print(json.load(response)["expires_at"])
try:
    with client.open(base + "/activities", timeout=5) as response:
        print(json.load(response)["today"])
finally:
    client.open(Request(base + "/logout", b"{}", headers), timeout=5).close()
```

下表除登录、查询会话和退出外，均需有效会话。

| 方法和路径 | 用途 |
|---|---|
| `POST /api/staff/login` | 提交 `password` 登录 |
| `GET /api/staff/session` | 查看登录状态 `authenticated` 和到期时间 `expires_at`。自动识别地址时还会返回局域网地址 `lan_url` |
| `POST /api/staff/logout` | 退出当前会话 |
| `GET /api/staff/orders/{order_id}` | 查看完整住客资料、房费和支付记录 |
| `POST /api/staff/orders` | 按房型新增预订，不传房号。房价按分填写，398 元填 `39800` |
| `PUT /api/staff/orders/{order_id}` | 提交完整表单，不传房号。锁定字段保持原值 |
| `GET /api/staff/availability` | 传 `check_in_date`、`check_in_time`、`check_out_date`、`check_out_time` 查询余量。改预订时可用 `exclude_id` 排除本单 |
| `GET /api/staff/orders/{order_id}/rooms` | 查可选房号。`mode=assign` 提前分房，`mode=check_in` 立即入住 |
| `PUT /api/staff/orders/{order_id}/room` | 分房、改房或取消分房 |
| `GET /api/staff/activities` | 读取本地活动、来源状态和系统设置 |
| `POST /api/staff/activities/refresh` | 立即联网查询。逐项检查 `sources` 的 `status` |
| `POST /api/staff/activities/manual` | 补录活动 |
| `PUT /api/staff/activities/{id}` | 修改活动。取消时传 `cancelled=true` |
| `POST /api/staff/activities/reminder` | `action` 取 `show`、`later` 或 `dismiss`。只有返回 `show=true` 才弹窗 |
| `PUT /api/staff/settings` | 修改活动概览中的 `settings`，提交完整设置对象 |

## 分房和入住

订单状态为 `R` 已预订、`I` 已入住、`O` 已退房、`C` 已取消。程序按英文编码判断，页面用 `status_label` 显示状态、`room_type_label` 显示房型。

分房后仍为 `R`。以 `PUT /api/staff/orders/ORD-001/room` 为例，两项都必填。房号用四位字符串，保留前导零。

| 操作 | 请求体 |
|---|---|
| 首次分房 | `{"room_no":"0801","previous_room_no":null}` |
| 更换房号 | `{"room_no":"1005","previous_room_no":"0801"}` |
| 取消分房 | `{"room_no":null,"previous_room_no":"1005"}` |

**入住事件**发往 `POST /api/sandbox/events`。`start_check_in` 和 `check_in` 都要求订单为 `R`，且已到入住日、未到预计离店时刻。下列每行是一笔独立请求，新操作请生成新的 UUID。

| 场景 | 请求体示例 |
|---|---|
| 开始登记，派发接待任务，不改变订单状态 | `{"type":"start_check_in","order_id":"ORD-001","event_id":"91f0bc51-8d6e-4095-8651-d2ada0a3263e"}` |
| 未分房，先用 `mode=check_in` 查房，再选房入住 | `{"type":"check_in","order_id":"ORD-001","room_no":"0801","event_id":"76f98166-9471-45f8-bf6b-ee1c1ae7c590"}` |
| 已分房，按原房号入住 | `{"type":"check_in","order_id":"ORD-001","previous_room_no":"0801","event_id":"22a21063-24d3-40ce-af3d-bc0ffe87769e"}` |

两种 `check_in` 选其一。已分房时不传 `room_no`。传 `previous_room_no` 才会核对原房号，若已变更则返回 `409 assignment_changed`。省略时使用当前分配的房号。

- `extend` 续住、`check_out` 退房要求 `I`，`cancel` 取消预订要求 `R`。只传 `type`、`order_id` 和 `event_id`。
- `reserve` 快速新增一晚预订。传 `type`、`event_id`、`room_type` 和 `day_offset`（1 至 3 天）。多晚预订用 `POST /api/staff/orders`。

## 重试和错误处理

`POST /api/sandbox/events` 成功时返回 `order_id` 和 `duplicate`。**超时重试请保留原编号和内容**，换编号可能重复续住或新增预订。

| 情况 | 结果 |
|---|---|
| 首次执行成功 | `duplicate=false` |
| 事件已成功，原编号、原内容重试 | `duplicate=true`，不重复执行，重启后仍有效 |
| 复用已成功的编号，改了请求内容 | `409 event_conflict` |
| 新编号再次提交 `start_check_in` | 重新检查状态和时间。仍符合条件且已有接待任务时返回 `duplicate=true`，不重复派单 |
| 订单状态不符 / 不在办理时段 | `409 invalid_status` / `409 not_due_today` |

失败时查看响应中的 `detail`。`400` 核对重置确认，`401` 检查密码或重新登录，`403 outside_lan` 检查客户端是否在服务电脑所在网段，`403 invalid_origin` 核对协议、主机和端口，`404` 核对编号，`409` 刷新业务状态，`422` 检查字段，`429` 等 60 秒再登录。

## 任务领取与回执

预订和分房不派单。开始登记时派单，确认入住时若尚未派单则补发。关闭选房窗口后订单仍为已预订。退房时撤销未确认的接待任务。

| 触发 | 任务 `kind` | 接收方 `target` |
|---|---|---|
| 贵宾登记 | `vip_welcome` 迎宾准备 | `reception` 机器人接待 |
| 普通住客登记 | `guide_check_in` 入住引导 | `reception` 机器人接待 |
| 退房 | `prepare_room` 客房整备，附房号 | `housekeeping` 客房部 |

团队模式自动停用内置接收端。本机演示需先在仓库根目录运行 `./scripts/manage.sh stop receiver`，避免抢单。

1. 向 `POST /api/tasks/claim` 提交 `{"target":"reception"}`。提交 `{}` 可领取任一类。返回 `{"task":null}` 时稍后再查。
2. 用返回的 `task.task_id` 替换路径中的 `{task_id}`，**15 秒内**向 `POST /api/tasks/{task_id}/ack` 提交 `{"claim_token":"<token>","success":true}`。令牌取自同一次领取的 `task.claim_token`。
3. 超时未回执可重新领取，旧令牌失效。同一令牌可重试相同的回执。`success=false` 表示接单失败，不自动重派。执行前检查任务是否已撤销。

**已接单只表示收到任务。** 服务是否完成由执行方反馈。
