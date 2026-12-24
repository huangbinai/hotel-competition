# 单人维护与部署入口

## Windows 控制机

双击仓库根目录的 [hotelctl.cmd](../../hotelctl.cmd) 或在 PowerShell 运行 `.\hotelctl.cmd <命令>`。它依次优先使用仓库 `.venv\Scripts\python.exe`、本机 `D:\esp\python.exe` 和 PATH 中的 `python`。指定解释器时用 `D:/esp/python.exe -B deploy/scripts/hotelctl.py <命令>`。准备 Python 3.11+、项目 Python 依赖、Git、Node.js 和前端依赖。入口不会在线安装依赖。

| 菜单 | 命令 | 用途 |
|---|---|---|
| 1 | `doctor` | 检查本机工具、常用依赖和契约 JSON。生产机密、设备和 Linux 服务另查 |
| 2 | `start` | 构建本轮独立看板，启动隔离仿真。菜单会自动打开浏览器，命令行打印地址 |
| 3 | `status` | 显示端口、数据库、PMS、模拟 A 心跳与急停、任务占用和口令文件路径 |
| 4 | `logs` | 查看最近 30 行仿真生命周期记录 |
| 5 | `rehearse` | 单独运行六条离线彩排，核对命令受理、对应终态和恢复 |
| 6 | `test` | 依次运行契约解析、pytest、四语问答与带路演练、酒店回调演练、六线彩排、前端单测、根目录、`/hotel/` 与独立观测看板三次临时构建、`git diff --check`，另查后台异常 |
| 7 | `report` | 生成评分模板及 Markdown 和 JSON 报告，详见[评测说明](../../docs/archive/08-COMPETITION-REPORT.md) |
| 8 | `robot` | 仅核验本机只读子包与 11 点契约，可回放脱敏导出。详见[只读盘点](../../docs/archive/07-ROBOT-READINESS.md) |
| 9 | `stop` | 仅请求本轮托管仿真正常退出，不按 PID 或端口终止其他服务 |
| 10 | `preflight` | 静态检查本机 Linux 部署副本。菜单默认以仓库根目录为副本，缺材料时报告阻断 |
| 11 | `qa` | 离线校验纯云端 CAG 全量知识文件与 120 题评测表，不调用模型 |
| 12 | `sdk` | 列出 [RK3588 环境及协议证据](../../docs/archive/12-SDK-EVIDENCE.md)缺项。无归档返回 1，不访问设备 |
| 13 | `release` | 菜单显示[候选包操作说明](../../docs/archive/13-HOTEL-RELEASE.md)。命令行可用 `build`、`verify`、`rollback-check`。最后一项只对临时合成库做双向回写，检出旧版风险返回 1 |
| 14 | `ai` | [纯云端 CAG 全量知识与四语回环钩子](../../docs/09-CLOUD-AND-AI.md)本机核对，不接入远程服务 |
| 15 | `dialogue` | [酒店 D 四语问答彩排](../../docs/archive/15-DIALOGUE-REHEARSAL.md)，用合成模型流检查文本、事件和带路申请。检测到误派申请返回 1 |
| 16 | `audio` | 查看[声学首音](../../docs/archive/16-AUDIO-EVIDENCE.md)缺项，未采样返回 1。`--template` 输出空表，`--input FILE` 核对仓库外的脱敏记录 |
| 17 | `callbacks` | 经内存 HTTP 传输核验[酒店回调候选](../../docs/archive/17-BRIDGE-CALLBACKS.md)的节目归属、主动迎宾门控、四语入住入队和 OTA 快照 |
| 18 | `qa-window` | 查看[120 题实测窗口](../../docs/archive/18-QA-WINDOW.md)缺项，按全量知识摘要与 `audio2llm` / `asr2llm` 统计识别、纠错与人工评分 |
| 19 | `content` | 查看本地资料版本，另有 `stage`、`inspect`、`publish`、`rollback`、`export`。详见[酒店资料维护](../../docs/20-HOTEL-CONTENT.md) |
| 20 | `local-d` | 管理本机 Windows 模块 D（纯云端 CAG + 可选双向云端 Hub SSH 隧道） |
| 25 | `ops` | 现场一键总控台（也可直接双击根目录 [一键总控台.cmd](../../一键总控台.cmd)）：联动 `local-d`、`live-a`、`stack-check`、公网看板/大屏与安全停机 |
| 0 | 退出菜单 | 已启动的仿真继续运行，可重新打开菜单停止 |

`start` 默认 `--profile simulation`，仅绑定 `127.0.0.1` 空闲端口。可用 `--port 18080` 指定回环端口。`--api-only` 跳过看板构建，重复启动复用现有实例，要更换端口或启用界面请先 `stop`。本机状态与日志位于 `runtime/hotelctl/`，独立构建在 `ui/<本轮编号>/`。店长账号 `manager` 与临时前台共用本轮随机口令，`status` 只显示文件路径。正常退出会释放本轮数据库、口令和构建目录。请勿分享口令或将运行目录提交到 Git。

### 两种本机演练

- `start` 在本机运行 Hub+C 和内置 Mock A。B 的原有 ASGI 应用使用临时 SQLite，经进程内 HTTP 适配器访问。D 使用模拟 HTTP 响应，不播音。看板的仿真标记仅反映内置模拟器配置，连接情况另看心跳。
- `rehearse` 使用独立的 B 回环 HTTP server、D 本机 HTTP 钩子、A 的导航仿真与 Hub+C。二者均使用临时数据，在测试进程隔离 B 的公开活动日历，禁止外部网络连接，不启动 B receiver、LinkSoul 或真机动作。`test` 会将日志和构建保存在新的系统临时目录。

### 共享入口复核

`hotelctl.cmd preflight --root "临时副本" --shared-entry "本轮 hotel 构建目录" --json` 核对共享站基址、前台路径、CORS、回环绑定和本地入口资源。另用 `D:/esp/python.exe -X utf8 -B deploy/scripts/shared_site_smoke.py "本轮 hotel 构建目录"` 运行本机双层代理与 Chromium 联调。所需离线依赖和测试范围见[共享站候选路径的离线复核](../../docs/03-DEPLOYMENT-AND-OPS.md)。两项均不检查生产环境。浏览器专项与默认的 `test` 分开运行。

加上 `--nginx "已验证的本机 nginx.exe 绝对路径"` 可在临时目录运行两层真实 Nginx。可选 `--long-lived` 会实际等待超过 90 秒，核对看板和大屏保活、静默超时及恢复。工具不安装程序或调用系统服务，详见[回环实测和限制](../../docs/archive/10-SHARED-ROUTE-REVIEW.md)。

### A3U 现场只读观测

现场授权仅限只读时，可单独运行 `.\hotelctl.cmd voice --ssh-alias "$env:HDU_ALIAS" --json`。这条命令与下方 `observe` 共用互斥和限频。只有在被动运行、告警列表为空时才读取语音开关、临时查询号状态和表情条数。详见[只读语音检查](../../docs/archive/14-VOICE-PROBE.md)。真机命令均不在菜单或自动回归中执行。

`.\hotelctl.cmd tts --ssh-alias "$env:HDU_ALIAS" --json` 默认只读核查前置条件、交互模式与语音开关。额外的单句听测选项会发出真实联网语音请求，必须逐次取得现场授权。操作边界、回执和实际听感见[单句听测](../../docs/archive/20-TTS-TRIAL.md)。

仅在已获现场授权、有人监护且保持未使能的 HDU 上使用 `.\hotelctl.cmd observe --ssh-alias "$env:HDU_ALIAS"`。请使用已验证的 SSH 别名。一次采集 20 对电池和急停消息后退出，加 `--json` 可输出脱敏摘要。不要并发调用。双槽分别显示电流方向、连接与充电状态，消息数组下标不代表实体槽号。结果不授权运动。见[运行条件与结果解释](../../docs/archive/07-ROBOT-READINESS.md)。

加 `--dashboard` 在相同的单次窗口查看双电池、定位信号、运控及告警。命令独立构建并打开本机只读看板，不启动仿真、业务网关、数据库、B 或 D。看板端口随窗口关闭。直接打开 `runtime/reports/observation/` 中的 HTML 可离线回看，无需重新连接设备。`test` 只构建和测试观测页面，不执行 SSH。

### 机器人离线查询摘要

`hotelctl.cmd robot --rpc D:/evidence/robot-observation.json --json` 只读取[脱敏摘要](../../docs/archive/07-ROBOT-READINESS.md)。运控、当前告警条数和工作图存在性均不能代替完整遥测。此模式预期返回 `1` 并列出未核实事项，不会连接设备。

`hotelctl.cmd robot --field-template` 输出空白首检表。`--field` 分别核对两槽、急停和报警，`--series` 对 20 帧按各路来源时间去重并检查冲突。只处理已有本地脱敏资料。

由 AimRT JSON 整理的首检表请用 `hotelctl.cmd robot --field FILE --now-ms MS --aimrt-json`。该解码器可给空消息补出未接、零电量、正常和未触发等值。此选项将这些值保留为未知，仍报告非零低电和已置位信号。`MS` 须来自原始采集时钟。详见[真机观测及空消息对照](../../docs/archive/07-ROBOT-READINESS.md)。

## Linux 业务主机

现有公司环境保留 `/hotel/` 前缀、共享代理和两项 `systemd --user` 服务。先读[现网与双机方案](../../docs/09-CLOUD-AND-AI.md)，不要在现网使用下方临时脚本接管进程。`hotelctl.cmd preflight --root "本地副本目录" --json` 只检查独立站模板格式，默认不读 D 的私有配置。`--cert` 只接受公有证书。成功、缺项或不符合要求、参数错误分别返回 `0`、`1`、`2`。预检不会登录服务器、执行副本内的程序或启停服务。

正式业务在 Linux 上用原服务管理器操作，Windows 通过授权的 HTTPS 看板访问。先按[部署说明](../../docs/03-DEPLOYMENT-AND-OPS.md)准备 `.env`、回环端口、依赖、Nginx 来源白名单及可信证书。`systemd` 与下面的临时脚本不能混管同一服务。临时启停脚本需要 Linux `/proc` 和 `pidfd`，从仓库根目录用 Bash 调用。

```bash
bash deploy/scripts/start_all.sh
bash deploy/scripts/health_check.sh
# 仅在已确认机器人安全停稳并正常断开后撤场
bash deploy/scripts/stop_all.sh
```

默认仅管理 B server 与 Hub+C（模块 D 已迁至本机 Windows，使用 `hotelctl.cmd local-d` 启停）。局域网切换示例为 `bash deploy/scripts/switch_mode.sh lan_fallback --domain hotel.lan`，该命令只更新 `.env`，跨机仍经 HTTPS/WSS。切换前后须由原管理器协调启停和核验。
