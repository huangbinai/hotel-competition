# Hub+C 发布记录与回退条件

## M8.32 · 2026-12-20 服务端屏蔽 PMS `#guide` 与带路页细节修正

北京时间 14:53:30，在 `modules/module_c_dashboard/backend/routes.py` 的 `_PMS_EMBED_BRIDGE` 首屏注入样式中新增隐藏 `#guide`（零入侵 B 源码），并修正「带路与安全」页离线状态提示、白名单离线徽章与 2 处点位备注。已原子同步 `routes.py` 与正式 `/hotel/` 前端 `dist`（9 个文件，权限 `0640`），仅平滑重启 `hotel-hub-c.service`。未改 B 源码、数据库、系统 Nginx、`x2-nginx.service`、`hotel-pms-server.service`、魔仔业务或 4090。

- 关键摘要：`routes.py` SHA-256 为 `ed0f864cb6b9f65a48592147495182447725048b300e63cc6b47e1c0c4ffd8ed`；`index.html` 为 `9ba4b7c7e64a14c08582600803c5e1a21bdcd74836f072ea5ee45eeffc8efe9c`；`index-4viTWyCm.js` 为 `f1a5c9a6bcbaa361485948b2625fecbc0918f56a13c6545443162aa2d537c439`；`index-BeT56338.css` 为 `9806ec2271846bd7ecc46484e3c6b9f64ecc243fc8fd8c9868e5b8cc06a3aae9`。
- 验证结果：本地专项 `pytest` **11/11**（含新增 `#guide` 断言）、前端单测 **49/49** 与正式构建（`check_hotel_build: 4`）全通过；云端 `routes.py` 与 `dist` 9/9 文件哈希一致，三项服务 `active`，健康接口正常，公网 `/hotel/pms/?embed=1` 响应 HTML 已确认含 `#top, #guide,` 首屏隐藏规则，公网 4 条路由与新版资源及魔仔 `/` 均返回 HTTP 200。
- 业务提醒：北京时间 14:56:26 已按负责人授权通过 `HubDatabase.update_floor_whitelist` 将云端 `floor_whitelist` 从 `v2`（宾客 `[1, 2, 12]`、员工 `[1, 2, 12, 18]`）原子更新至 `v3`（宾客 `[1, 2, 12, 13]`、员工 `[1, 2, 12, 13, 18]`，`synced_to_robot=0`，已清空旧回执 `cmd_534d68547c5b`）。`PRAGMA integrity_check` 为 `ok`，三项服务 `active`，健康接口 HTTP 200；待机器人上线后再确认 `v3` 同步回执。

## M8.32 · 2026-12-20 切页防闪、隐藏 PMS 引导与移除公屏入口

北京时间 14:46:49，按负责人反馈修复公网切页闪烁与状态重置、房态页初次加载闪出 `http://127.0.0.1:8082/` 的问题，并从管理端顶栏、演出页与登录页移除「大堂公屏」入口按钮（静默保留底层 `/screen` 路由）。直接构建至仓库 `modules/module_c_dashboard/frontend/dist`（`VITE_BASE_PATH=/hotel/`，`check_hotel_build: 4`），零中断上传 9 个文件（权限 `0640`，原子替换 `index.html`）。未重启服务，未修改 B 核心源码、后端源码、系统 Nginx、`x2-nginx.service`、`hotel-pms-server.service`、魔仔业务、数据库、私有环境或 4090。

- 关键改动：新增 `WorkspaceLayout.vue` 持久化布局壳并重构 `useHotelWorkspace.ts` 为共享工作台，主业务 4 页改为同步路由挂载（`LobbyOpsView` 启用 `KeepAlive`），切换导航栏时仅建立 1 次 WebSocket 且 `RuntimeStatus` 不再重置；`html` 增加 `scrollbar-gutter: stable` 消除横移抖动；`RuntimeStatus.vue` 优先响应 `observeOnly`；`LobbyOpsView.vue` 移除离线提示中的 `base_url`（IP:端口），并在 iframe 加载时立即注入 `#guide { display: none !important; }` 且待 PMS 内容就绪后再平滑淡入显示。
- 关键摘要：入口 `index.html` SHA-256 为 `aad0994ec2f350250221fc41359096e29c41303ca40cb6485d24a36a0361c952`，`index-BA_XpLd3.js` 为 `83a330be305284029c8f66c4461088940fca483bb9e05a51eca4d7ee1c8a506b`，`index-BeT56338.css` 为 `9806ec2271846bd7ecc46484e3c6b9f64ecc243fc8fd8c9868e5b8cc06a3aae9`。
- 验证结果：前端单测 **49/49** 通过（含切页单 WebSocket + 状态稳定 + PMS `#guide`/端口屏蔽新增用例），`vue-tsc --noEmit` 与正式构建通过，修复前的 `hotelctl.py test` 中 Python 1191 项、对话 32/32、回调与 6/6 彩排均通过（仅 `LobbyOpsView.vue` 一处 TS 空值窄化已修复并复跑测试与构建）。云端磁盘 9/9 文件哈希一致，三项服务 `active`，回环 `8080`、代理 `18767`（带 `Host`）、公网 `/hotel/`、`/hotel/lobby`、`/hotel/dispatch`、`/hotel/programs` 及新版入口资源均返回 HTTP 200（入口含 `Cache-Control: no-store`）；魔仔 `/` 返回 HTTP 200。
- 边界说明：本次未重新跑 `hotelctl.py test` 的 Python 阶段（未改动 Python 文件）；尚未在公网真实浏览器逐页点击验证视觉效果。

## M8.32 · 2026-12-20 酒店官方资料对齐与公网同步

北京时间 14:32:20，根据 `knowledge/` 官方资料完成契约、前端资料库、大堂公屏文旅轮播、演出模板与 D 话术收齐（未改 B 核心源码），并直接构建至仓库 `modules/module_c_dashboard/frontend/dist`（`VITE_BASE_PATH=/hotel/`，`check_hotel_build: 2`），零中断上传至云主机 `/opt/white-dew/hotel-competition/modules/module_c_dashboard/frontend/dist`（权限 `0640`，原子替换 `index.html`）。未重启服务，未改动系统 Nginx、`x2-nginx.service`、`hotel-pms-server.service`、魔仔业务、数据库、私有环境或 4090。

- 关键改动：`contracts/poi_catalog.json` 与模块 A 副本同步补齐餐饮/宴会/会议触发词并修正楼层指示（`restaurant` `1F → 13F`、`meeting_stairs` `1F → 2F`）；`hotelCatalog.ts` 修正「云顶健身房」误标为「13F 健身房」并补齐 6 项核心设施、交通速查与 6 条官方游玩路线；`/screen` 待机页新增文旅路线轮播（每 8s）与交通停车速查卡；`programTemplates.ts` 新增「户外草坪庆典迎宾」「科技城会务论坛迎宾」2 套模板；模块 D `zh-CN.json`、`ota_manager.py`、`hub_bridge.py` 统一收齐 OTA 礼遇口径为“详情咨询大堂前台”；`docs/09-CLOUD-AND-AI.md` 补充 4090 RAGFlow 建库数据避坑说明。
- 关键摘要：入口 `index.html` SHA-256 为 `aa121c7a87344d7cc3c293b7761818bdee4475667ec6feeeb9efa750dd93cc25`，`index-zIUKSyYT.js` 为 `c857b9ed57c77dbf7b577f01f3d967d9dea98fecd6a60daa7d06850371e63e4c`，`index-DZ-6M8U4.css` 为 `c55ecb11dbc97ce78dac97ab2f6c6c9c86f7782a1ecf5e5c51eb8328a675810a`。
- 验证结果：本地 `hotelctl.py test` 全量通过（1191 项 Python、32/32 对话演练、回调演练、6/6 彩排、47/47 前端单测含 `screen.spec.ts` 与三份构建）；云端磁盘 22/22 文件哈希一致，三项服务 `active`，回环 `8080`、代理 `18767`（带 `Host`）、公网 `/hotel/`、`/hotel/screen`、`/hotel/programs`、`/hotel/dispatch` 及 5 项关键资源均返回 HTTP 200（入口含 `Cache-Control: no-store`）；魔仔 `/` 返回 HTTP 200。
- 边界说明：本次仅更新前端产物与本地源码/文档；模块 D 话术与契约改动尚未部署至 4090/A 端；早餐周末延长口径与模块 B 沙箱楼层段（`0801–1010` vs 真实 `14–22F`）仍待分别与酒店方及 B 队友确认。

## M8.32 · 2026-12-20 前端商业化重构公网同步

北京时间 14:12:09，按负责人授权将前端商业化重构产物直接构建到仓库 `modules/module_c_dashboard/frontend/dist`（`VITE_BASE_PATH=/hotel/`，`check_hotel_build: 2`），并通过零中断方式上传至云主机 `/opt/white-dew/hotel-competition/modules/module_c_dashboard/frontend/dist`（先上传 21 个静态资源，再以 `index.html.new` 原子替换 `index.html`，权限统一 `0640`）。保留过渡期旧哈希资源以兼容已打开的标签页。本次未重启任何服务，未修改后端代码、系统 Nginx、`x2-nginx.service`、`hotel-pms-server.service`、魔仔业务、数据库、私有环境或 4090。

- 主要变化：顶栏收拢为单行商业布局，将「运行环境」改造为可展开状态胶囊浮层，分离「安全只读模式」与急停红条（真实急停/非只读 P0 锁仍触发强警示）；统一右下角悬浮 Toast 与店长账号下拉菜单；「四语语音响应」改为 4 格摘要卡 + 默认折叠的 9 列完整明细表；整合「今日接待趋势」并去工程化文案；修复房态页 iframe 视口自适应高度；带路页去掉重复软急停并增加调度状态引导卡；演出页增加只读观察温和提示；清理 5 个零引用历史文件。
- 关键摘要：入口 `index.html` SHA-256 为 `53a33b8c583323e00d4b95107291a49dc57a71b48ad74292bda34bf45fb2df2b`，入口 JS `index-DLrqgkv_.js` 为 `fd88d311b138713521e0353b4c5eda53b74d46a06c80f45c07d65afb06a8bb0f`，入口 CSS `index-DUdkYvtt.css` 为 `f4aacd741498a129fb42e6a6dd89e0572808a4e092308bcb97763de80a56845f`。
- 三层验收：云端磁盘 22/22 文件 SHA-256 与本机构建逐字节一致；`hotel-hub-c.service`、`hotel-pms-server.service`、`x2-nginx.service` 均为 `active`；回环 `127.0.0.1:8080`、健康接口（`db_ok=true`、`pms.online=true`、`robot.online=false`、`mock_robot_enabled=false`）、项目代理 `127.0.0.1:18767/hotel/`（带 `Host: mozai.sparkrobot.cloud`）与公网 HTTPS `/hotel/`、`/hotel/dispatch`、`/hotel/programs`、`/hotel/lobby`、`/hotel/screen` 全部返回 HTTP 200、`Cache-Control: no-store` 且 HTML 哈希一致；两项新版入口资源公网返回 HTTP 200 且哈希一致；魔仔根路径 `/` 返回 HTTP 200。
- 边界说明：发布前本机 `hotelctl.py test` 已全量通过（1191 项 Python、47 项前端单测、6 线彩排与三份构建），`shared_site_browser.cjs` 已同步文案并通过语法检查；尚未在公网浏览器逐页点击登录态业务动作。

## M8.32 · 2026-12-20 店长入口缓存修复

北京时间 12:58:41，`hotel-hub-c.service` 已加载新版 `modules/module_c_dashboard/backend/main.py`，SHA-256 为 `d0038e2eeadf5883bb90c5ac250b3465031784bb8b2eca1d6ce5971a90e23c8f`。这是下方 11:55 发布后的单文件修复，旧发布包不含此次修改。同期完成店长口令轮换，私有环境文件保持 `0600`。PMS 和项目代理主进程未变化。

此前浏览器仍有旧标题「智能迎宾与运维看板」，公网新请求返回「礼宾与智控中枢」。入口 HTML 原先没有显式缓存策略。现在首页、`index.html` 和各页面直达路径均返回 `Cache-Control: no-store`，带内容摘要的资源保持原策略。已打开的旧标签页需先保存草稿，再用 `Ctrl+F5` 重新载入一次。新版桌面导航为「运营总览」「房态与业务」「带路与安全」「节目演出」。

复查通过应用回环、项目代理和公网 HTTPS。公网入口及另外 8 个请求的 HTML 摘要与缓存策略一致，23 个前端文件与本机构建逐字节一致。店长登录和身份查询通过，匿名身份查询返回 401。机器人离线，模拟器关闭，PMS 在线，切换前后未发现进行中节目、入住会话和待领或已领任务。未做真实业务操作。`hotelctl.py test` 离线检查通过，含 1191 项 Python 测试、47 项前端测试和三份构建。本机双层代理浏览器专项断言通过，重复刷新测试时 Windows 回环代理偶发连接关闭异常，浏览器未报告请求失败。

## M8.32 · 2026-12-20 酒店共享站发布

**北京时间 11:55:20，`hotel-hub-c.service` 已加载新版。** [酒店管理平台](https://mozai.sparkrobot.cloud/hotel/)保持原入口。前台经 C 和 Hub 转到 B。项目代理仅替换酒店路径片段，通过完整配置检查后平滑重载一次。系统 Nginx、原 `/ws/robot` 别名、魔仔应用、PMS 服务和 4090 均保持原状。

| 对照项 | 发布证据 |
|---|---|
| 工作区 | `main` 的 `f3181c0` 加 6 个未提交输入。包括 `hub/a_ws_gateway.py`、C 后端 `auth.py`、`main.py`、`routes.py`、前端 `useDashboardSocket.ts` 和 `services/api.ts`。仅检出该提交不能重现本次发布 |
| ZIP SHA-256 | `73ce3b16fb2481bacb1cf588635bbe0bfd1acf14e82b0e15e24604aa4939595b` |
| 清单 SHA-256 | `60cb687e73efd57c502185a02946db1f1f669ccfe16d14fba82de259b3ed6fc5`。本机两次构建一致，云主机运行清单 47/47 对应 |
| 发布明细 | 相对旧版，运行源码和契约 10 项内容不变、12 项更新、2 项新增。`mock_robot.py` 仅为导入依赖，模拟器关闭。新建 22 个带摘要的前端资源后替换入口，保留两个旧资源供已打开的页面使用。旧页需刷新以启用新版鉴权 |
| 公网前端 | 23/23 文件与本机逐字节相同。入口 `index-WzL_UL6d.js`、`index-IQw2_KXe.css`，HTML SHA-256 为 `dcfdfde98f83fe9bd5eb7b44cc2254b33c87598407f2e8b46a493fa216e6aa19` |
| 配置 | 仅将 `PUBLIC_WS_URL` 基址补齐 `/hotel`，私有环境文件仍为 `0600`。项目代理配置 SHA-256 从 `5cdb0725a07a10232a5d5cd682d28be5404ff43e7ef289e0c042b7aecad3fd82` 变为 `93255bb1f0cffce122c0a0c8e64d45d80223ca73fe3cef1196422a1f808ed4fe`。下一次必须重新核对并保留其他业务的后续变更 |

### 验证结果

- **生产切换前。** 旧 Hub 离线保护生效，B 无待领或已领任务，无运行中节目和入住会话。对照现库建表定义一致，切换前逐表比对快照。云端在独立临时目录以合成身份和临时库验证新包，关闭外部轮询与调度。应用重启请求至回环就绪实测约 0.65 秒，此数值未测公网中断时长。
- **应用、项目代理和 HTTPS。** 店长登录后核对身份、看板、告警、事件、楼层、节目、演出记录和入住会话，8 项匿名请求返回 401。外部上报路径返回 403。前台员工独立登录、另一客户端保持匿名、退出后旧会话失效。检查 `Secure`、`HttpOnly`、`SameSite=Strict` 和 `/hotel/pms/api` 路径。仅创建并结束测试用员工会话，未操作订单、派单、急停或节目。凭据留在云主机内存，未写入日志或交付材料。
- **公网浏览器和长连接。** Chromium 实测管理深链接转登录、旧安全入口转调度、刷新、窄屏、独立前台登录框和大屏渲染。两个补斜杠跳转保留查询串。嵌入页四项消息标记齐全。公网 WSS 无效首帧关闭码 1008，认证后可收初始与刷新快照。WSS 与 SSE 同时持续 105 秒，收到 3 次 `hub.ping` 和 7 次 SSE 保活。未向公网注入测试事件。
- **本机浏览器和代理。** 用临时账号在双层回环代理完成登录后页面操作，包含前台四页签、独立前台、调度与节目单的受保护读取及刷新、看板统计和大屏合成事件。独立 Windows Nginx 测试中，16,384 字节的合成节目单通过，16,385 字节被拒，模拟机器人重连仅确认新命令，90 秒静默超时后健康恢复。历史[代理评审稿](10-SHARED-ROUTE-REVIEW.md)仅供隔离测试，严禁直接安装。
- **运行状态。** 复查时 Hub 的 8 张表仍与切换前快照一致。PMS 在线、A 离线、P0 只读保护生效、无领取。Hub 无自动重启。可查日志未检出后台异常或 5xx。魔仔首页摘要与健康检查正常，应用、B 与项目代理主进程未变。未逐项操作其他业务。

### 恢复材料和限制

云端 `/opt/white-dew/hotel-competition/runtime/recovery-20261220-115420/` 仅限部署账号访问。`previous/` 含旧版本 22 个运行文件及 3 个页面文件，另含酒店路由变更前后片段、部署清单、`recovery.json` 与 `hub_c.before.sqlite3`。未备份私有环境文件、凭据或其他业务。B 的数据库与服务未替换。已验证旧应用在合成空库隔离启动，Hub 快照恢复到内存后完整性通过。没有在生产执行回退。

**`43d1050` 的可写回退仍受下方 M8.19 的四项问题阻断。** 若出现异常，先限制酒店操作、保留 P0 与新增数据，复核在途任务和白名单。按实际差异修复或采用经验证的兼容版本，勿直接恢复旧写进程、覆盖当前数据库或整站代理。酒店沿用两份既有 SQLite，未进行数据库迁移。公司 PostgreSQL 分配与迁移需另立任务。实际机器人动作、独立 D、正式前台业务和真人现场签收仍待安排。

## 生成与复核

在可信的本机工作区根目录执行。需要本地 Git 中已有推测基线、Python 运行依赖和已安装的前端依赖。选择全新本地目录，仓库内限 `runtime/reports/`。工具不会覆盖已有输出。使用同一工作区和工具链复核。

```powershell
$candidate = "runtime/reports/hotel-candidate-01"
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py release build --out-dir $candidate
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py release verify $candidate
```

核对移交材料时可给 `verify` 追加 `--sha256` 和独立留存的 ZIP 摘要。`verify` 从可信本机源码重建，比较目录项、ZIP、清单和校验文件的全部字节。不会解包或执行待核 ZIP。对工作区、构建工具链或压缩库的修改都可能导致差异。退出码 0 表示本机核对通过，1 表示生成或核对失败，2 表示参数有误。SHA-256 只能核对内容一致性，来源和签收另验。

| 文件 | 核对重点 |
|---|---|
| `hotel-hub-c.zip` | 仅含 4 个运行契约、13 个 Hub 模块、5 个 C 后端模块、2 个 A 模拟导入依赖及 `/hotel/` 运行产物。C 的 `main.py` 顶层导入 `MockRobotClient`，生产必须保持 `MOCK_ROBOT_ENABLED=false`。无 A 真机实现、B、D、部署脚本、代理片段、服务单元、数据库或环境文件 |
| `manifest.json` | 记录本机 HEAD、推测基线、ZIP 摘要、每项当前与两个提交的 SHA-256、大小和差异。`files` 为包内文件，`build_inputs_not_shipped` 为前端源码和构建输入。`differs_from_head` 标出未提交差异。生成物标为 `build_uncompared`，没有已核实的历史构建可作比较 |
| `SHA256SUMS` | 独立列出 ZIP 和清单的摘要。三项保持在同一目录，复核时不接受额外文件、链接或缺项 |

构建使用现有 `npm.cmd run build`，指定 `VITE_BASE_PATH=/hotel/` 和全新临时目录。前端有本地环境文件、`public/`、私有二维码或意外输出时停止。生成包不依赖原有 `dist`。保留仓库已有的展示素材，真实酒店评价码和其授权另核。仅用可信工作区构建，工具不会检查每段源码或资源内是否混入敏感内容。

## 2026 年 12 月 18 日第四轮的本机结果

本轮以 `3b4b999` 的工作区为输入。按[现网只读记录](09-CLOUD-AND-AI.md)，`43d1050` 与 236 个可比文件匹配。它只用于源码对照，不能证明线上实际加载版本、构建参数或可恢复版本。

| 核对项 | 结果 |
|---|---|
| 包内 47 项 | 对照推测基线，24 个运行源码和契约中 11 个相同、11 个修改、2 个新增。新增为 `hub/navigation.py` 和 `hub/reception.py`。其余 23 项为新构建的入口和静态资源 |
| 工作区与 HEAD | 4 个运行源码和契约、7 个前端构建输入有未提交差异。仅检出 HEAD 无法复现本次候选 |
| 两次独立构建 | ZIP、清单和校验文件逐字节一致。ZIP SHA-256 为 `f31b9f393fa5c9e41388de51c31df9c4edb221dbe1fadf584f1d814132ebb538` |
| 隔离启动探测 | 在新临时目录仅写入拟打包文件，子进程使用本机 Python 依赖并核验应用导入路径。进程内 ASGI 的健康接口、模拟器关闭、11 点目录、首页、前台、大屏、全部静态文件和未知 API 的 404 均通过。关闭后台任务，未接入真实上游 |
| 合成旧库 | 从固定提交的 `hub/db.py` 静态提取并核对建表字符串摘要，不运行历史 Python 代码。仅对新建临时 SQLite 写合成记录。旧白名单、回执及历史首音读回一致。模拟时钟回退后新策略时间仍前进，旧版迟到回执失效，同版回执生效，缺测首音保持空值，重开后完整性检查通过 |

### M8.16 · 节目回执修复后的本机候选

第五轮在独立目录重新构建和复核，保留原候选不动。新 ZIP 的 SHA-256 为 `1f04fc8d0cb73b03114e88bfb988d93ee6447dfa4fbea752040e02a351b11c1c`。两次构建的 ZIP、清单、校验文件逐字节一致。新旧两包都有 47 项，逐项比较仅 `hub/program_runner.py` 内容改变。新包内共 5 个运行源码或契约文件与本机 HEAD 不同。配套 [D 回执约定](../contracts/robot_ws_protocol.md) 和 `.env.example` 属于说明材料，不在运行包里。

旧包仍有[不完整回执误报成功](09-CLOUD-AND-AI.md)的问题。新包未部署。替换前先在隔离环境核对酒店回调是否明确返回节目编号和静音状态，未完成确认时保留现状。

## M8.19 · 新旧数据库代码双向读写

**暂停将 `43d1050` 用作可写回退版本。** 2026 年 12 月 18 日在临时 SQLite 上复现了白名单误确认和首音误记。未核实线上实际加载的版本、库结构和数据，不据此断言线上已发生同样问题。

```powershell
.\hotelctl.cmd release rollback-check
```

此命令独立于 `build` 和 `verify`。它不接收数据库路径、外部程序或版本参数。[独立子进程](../deploy/scripts/hotel_rollback_probe.py)只从本地 Git 固定提交提取 `hub/db.py`、`hub/config.py`，逐文件核对已审阅 SHA-256 和建表语句摘要，加载这两个历史模块与工作区的对应模块。只使用全新临时目录和模拟 A 的 [Journal](../modules/module_a_nav/nanhu_nav/nanhu/navigation/hub/journal.py)，不启动应用或连接设备。`build` 和 `verify` 仍只静态提取历史建表语句。

演练将两版时钟固定在同一秒内同一瞬间。旧版创建第 1 版白名单，新版更新到第 2 版并取得模拟 A 的确认。此时通过 SQLite 备份接口另存快照。旧版重新打开同一库，改成第 3 版，再以旧命令编号模拟迟到确认。两版都能读写这些表，数据库完整性和外键检查通过，业务判定却产生以下差异。

| 退出码 `1` 对应的阻断项 | 合成实验结果 |
|---|---|
| `previous_ack_retained` | 第 3 版标成待同步后，旧版数据库层仍保留第 2 版的命令编号和确认时间 |
| `policy_time_regressed` | 旧版只写到秒，丢失前一版的小数秒。模拟 A 返回 `STALE_WHITELIST`，继续执行第 2 版 |
| `late_ack_confirmed_wrong_policy` | 向旧版数据库层送入迟到的第 2 版确认，库中第 3 版变为已同步，实际仍与模拟 A 不一致。未模拟完整旧网关的网络时序 |
| `elapsed_substituted_for_first_audio` | 同样缺测首音、整轮 1789 毫秒的输入，新版保留空值，旧版写成 1789 毫秒。新版再次打开也不会自动纠正该历史值 |

**恢复演练分两种情况。** 将快照恢复到另一全新临时库，保留原库供比对。快照包含两条指标，恢复后缺少快照之后写入的第三条。模拟 A 仍持有相同策略时，清除旧确认、拒绝错版确认并取得同版新回执后，两侧一致。模拟 A 已持有更新策略时，恢复的旧策略被拒绝，Hub 维持待同步。不得清空 A 本机策略、篡改时间或强制写入已同步标记。须重新核准最新权限和在途任务，并核对快照后的数据差异。

本轮 `rollback-check` 返回 `1` 并输出上述四项，属于检出兼容性问题。若命令执行失败且没有完整 JSON，则没有形成回退判断。`production_rollback_verified` 始终为 `false`。本轮另用 `verify` 重建并逐字节复核 M8.16 候选包，ZIP 摘要未变。

## 生产前置项与回退

1. **核实版本和恢复材料。** 固定经审查的源码、构建依赖、旧静态资源及缓存策略、Hub+C、非机密环境基址、用户服务和两层酒店路由的配套版本。确认现有恢复材料的可用性。没有可信的恢复版本时保留现状。不得直接覆盖现网目录或整站回滚。
2. **核实数据与任务。** 按公司规范先明确 PostgreSQL 要求、当前 SQLite 数据归属及变更授权。双向演练只覆盖指定数据库模块和合成样本。生产库、旧版整套应用、历史数据迁移和实际恢复仍待验证。回退前须核对在途任务终态、白名单内容、版本和时间顺序。不得重放运动或重复领单。
3. **在隔离副本验证共享入口。** 按[双层路由核对单](10-SHARED-ROUTE-REVIEW.md)检查两层实际配置、证书、来源和身份隔离、前台会话、请求体、长连接及邻站基线。新路径由 C 处理前台，旧路径直达 B，两套改写不能叠加。候选包不带代理配置，单独替换前端会造成嵌入消息不匹配。
4. **演练成套恢复。** 任何会话串用、邻站退化、任务异常或长连接失效都应停止扩大流量。由获准负责人限制酒店入口，确认 A 本机安全停稳，核对 B 的领取归属、D 唯一实例和静音状态。仅在已授权窗口按配套版本恢复酒店应用、静态资源、环境和酒店路由，核对相同的业务与邻站基线。记录实耗与签收人。未获授权前不实施。
