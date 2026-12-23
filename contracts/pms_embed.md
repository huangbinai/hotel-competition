# 前台嵌入与共享站路径

| 场景 | 前端构建 `VITE_BASE_PATH` | `PMS_PUBLIC_VIEW_URL` 的路径 | B 前台 Cookie Path |
|---|---|---|---|
| 独立站 | `/` | `/pms/` | `/pms/api` |
| 共享站 | `/hotel/` | `/hotel/pms/` | `/hotel/pms/api` |

入口必须同源。共享站对外使用 HTTPS 和 WSS，`HUB_CORS_ORIGINS` 只写来源，不能包含路径。已有酒店代理只剥离一次 `/hotel`，保留查询串、原始 Host、外部协议与 WebSocket 升级，SSE 关闭缓冲。C 收到 `/pms/`，通过 Hub 访问 B。不得再叠加直达 B、响应内容替换或 Cookie 路径改写。页面、动态请求和重定向只采用上表中的本地路径，不能把转发头拼进 HTML。

共享站的 `PUBLIC_BASE_URL` 和 `PUBLIC_WS_URL` 分别以 `https://<同一域名>/hotel`、`wss://<同一域名>/hotel` 为基址，末尾不加 `/`。A 的完整地址仍需单独核对 `/hotel/ws/robot`。浏览器写入只允许前台和沙盒业务路径，任务领取和确认只由 Hub 执行。

前台请求有 Origin 时须校验同源，跨站请求不得转换为受信上游请求。只转发 B 的 `hotel_b_staff` 会话，不能跨浏览器共享或带入轮询。登录和退出使用相同路径，保留 HttpOnly、SameSite，HTTPS 下使用 Secure。上游服务仍负责员工认证。

`?embed=1` 时只允许实际父窗口和嵌入窗口在同源下相互通信。父页发送 `pms:nav` 的 `hash` 仅限 `#lobby`、`#rooms`、`#tasks`、`#supplies`，`pms:click` 的 `id` 仅限 `settings`、`account`、`nearby`。子页发送 `pms:status`，包含布尔值 `loggedIn` 与以上四种 `hash` 之一。父页自行生成登录标签，不传递姓名、账号文本或凭据。独立打开的前台不参与消息同步。

## 接待对账与数据范围

仅 Hub 通过 B 原有 HTTP 任务表按匿名任务号核对接单、撤单和时效。ACK 前预记，执行前后强制刷新，导航期间按配置节流。启动核对本机未结任务及当日已接单且本机无终态的接待，忽略其他部门。动作和播报不补发。房源来源是 `connected` 或 `unknown` 时，逐单、逐房和任务视图须由 B 校验本浏览器员工会话。沙箱只能使用合成数据。
