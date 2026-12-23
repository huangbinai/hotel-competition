# 20 · 酒店资料维护与回退

本项目由一人负责开发、复核和部署。日常更新从仓库根目录的 `hotelctl.cmd` 进入。店长登录后，在「房态与业务 → 酒店速查」查楼层、厅名、营业时间、包厢、景点和路线。关闭速查后保留当前 PMS 页面。

本页记录 M8.33 的本地工作。共享站仍为 M8.32。导出文件未上传至灵心平台，酒店也未签收本地核对结果。

## 赛题范围

依据负责人提供的官方赛题 3 截图第 3.1 至 3.3 节。历史分工稿及 M5 设计只用于解释代码来源。

| 任务 | 保留的功能和验收口径 |
|---|---|
| 基础迎宾与带路 | 官方目标为唤醒响应不超过 2 秒、应答准确率至少 90%、到达准确率至少 95%。现场声学记录、人工评分和到达证据分别保留 |
| 挑战 1、4 | PMS 读取脱敏业务信息并按房态派单。店长看板展示响应时长、任务完成率及客房需求排行。题目未要求会员身份识别 |
| 加分 1、2 | 可选 `/screen` 配合多语种评价、活动字幕、合影倒计时与净空提醒。无独立公屏要求。移除待机宣传轮播，攻略供速查与问答使用。评价激励内容待酒店确认 |
| 加分 3 | 耗材预警与建议补货分别统计。数据不完整、过期或中断时不作库存充足判断 |

`asr2llm` 平台文本对话与 `wake_word` 首音样本分列。成功输出正文计入有效回复率。人工核验按[120 题评测](archive/18-QA-WINDOW.md)和[比赛报告](archive/08-COMPETITION-REPORT.md)计算，声学数据按[首音实测](archive/16-AUDIO-EVIDENCE.md)采集。没有样本就留空。

## 01–10 审核对照

| 编号 | 本地实现 | 复核位置 |
|---|---|---|
| 01 | 区分可申请带达的点位与仅答位置的场所，含糊地点先澄清 | [点位契约](../contracts/poi_catalog.json) |
| 02 | 四语评价引导回到原预订平台，无礼品承诺。酒店信息图标明用途 | [活动展示页面](../modules/module_c_dashboard/frontend/src/views/ScreenView.vue) |
| 03 | 房态与预测独立区分缺失、过期、当前。关注项可建议补货 0 件 | [摘要统计](../modules/module_c_dashboard/backend/analytics.py) |
| 04 | 展示一楼引导终点和目的楼层，保存前展示权限差异及离线影响 | [调度](../modules/module_c_dashboard/frontend/src/views/DispatchView.vue) |
| 05 | 早餐采用共同口径，逐间核对包厢，禾小馆单列 | 酒店速查的「营业时间」与「酒店设施」 |
| 06 | 六条路线及近程散步建议移入速查与语音资料。取消独立宣传轮播 | 酒店速查的「周边景点」与「推荐路线」 |
| 07 | 酒店规模和沙箱库存分开，20 间在住、30 间房源显示 66.7% | 运营总览的客房与耗材摘要 |
| 08 | 分列位置问询、带路申请、受理、到达、失败或取消。指定迎宾按任务累计去重 | [统计口径](../contracts/dashboard_access.md) |
| 09 | 对话量、唤醒首音、有效回复率、人工核验各自保留分母 | [首音契约](../contracts/dashboard_audio.md)与比赛报告 |
| 10 | 独立资料库保存版本、来源、用途、条件、期限和审核记录，支持回退 | [内容管理命令](../deploy/scripts/hotel_content.py) |

## 资料与运行数据

| 来源 | 用途 | 维护边界 |
|---|---|---|
| `knowledge/` 里的 FAQ、酒店概况、攻略 | 从 FAQ 的 `Sheet1` 第 3 行开始，保留 85 条。另提取概况 8 条、景点 12 组、路线 6 条。共 111 条中文速查资料 | 跳过模板行。来源使用 Excel 行号或 Word 段落序号。原稿不入 Git |
| D 四语生成源 | 同一中文问句优先采用上述资料，保留额外说法与其他语种。当前导出中、英、日、韩分别有 163、29、23、23 条 | 原始备份仍有旧话术，只作追溯。`runtime/kb-preview/` 仅供开发预览 |
| `runtime/hotel_content.sqlite3` | `releases` 存来源摘要和审核记录，`entries` 存版本化条目，`activations` 记录启用、回退的时间和操作者 | 仅本机工具写入。C 按版本只读，无新增常驻服务。`desk` 只供速查，`voice` 只供导出，`both` 供两者使用。速查只显示中文 |
| B 与 `runtime/hub_c.sqlite3` | 订单、房态、预测、任务、告警和机器人状态 | 沿用现有业务库。不得把业务库路径用作资料库，不从客房总量推算房号 |
| `contracts/poi_catalog.json` | 11 个标准点位，区分语音提示词、可申请的目标及只答位置的场所 | 资料发布不会改变导航、楼层权限、2 米净空与急停。现场标定和机器人本机校验独立进行 |

`GET /api/dashboard/content` 需要店长登录，响应禁止缓存。未启用任何版本时显示暂无资料。有效期按上海日期判断，含最后一天。重新打开速查会重新查询。已生成的表格不会自动过期，正式导入前应重新导出并核对。

## 日常更新

`doctor` 会提示可选导入依赖 `openpyxl` 与 `python-docx`。默认源目录各保留一份名称含 `FAQ` 的 `.xlsx`、含 `概况` 和 `攻略` 的 `.docx`。原稿版式变化时先核对解析规则。无需改原稿或手工编辑 SQLite。

```powershell
.\hotelctl.cmd doctor
.\hotelctl.cmd content stage
.\hotelctl.cmd content list
.\hotelctl.cmd content inspect <草稿版本>
```

用实际版本号替换尖括号部分。`stage` 根据来源与条目计算版本，相同输入重复导入会复用原版本。草稿不进入速查。菜单 `19` 等价于 `content list`。核对来源、楼层、条件、语种、适用对象和过期日后，按下列步骤启用并导出。

```powershell
.\hotelctl.cmd content publish <草稿版本> --reviewer "本人 · 复核依据及日期"
.\hotelctl.cmd content export
```

默认输出在 `runtime/hotel-exports/<版本号>/`，含四份双列 `FAQ_*.xlsx` 和核对清单 `hotel.json`。先用 `list` 确认当前版本，不按文件夹时间挑选。`publish` 只切换本地资料库；更新模块 D 知识内容时需同步修订 `modules/module_d_dialogue/03_hotel_agent_sdk/config/hotel_knowledge_full.md` 并重启本机 `local-d`。

如需修正某一条，在本机 `knowledge/overrides.json` 中用 `inspect` 返回的条目键指定改动。以下是合成示例，不能作为营业信息使用。

```json
{
  "faq-55": {
    "body": "演练时段以现场通知为准。",
    "conditions": "仅用于离线演练",
    "source": "演练通知第 1 条",
    "expires": "2027-01-31"
  }
}
```

仅可修订 `body`、`conditions`、`floor`、`source`、`expires`，每条须注明来源。楼层填整数，有效期填 `YYYY-MM-DD` 或 `null`。条目键与原稿行号相关，换版后重新核对标题。同一事实涉及多种问法和语种时须逐条复核，单条修订不会自动翻译。涉及地点时另核对点位契约和镜像。完成后重新 `stage`、`inspect`、`publish` 和 `export`。

### 回退

```powershell
.\hotelctl.cmd content list
.\hotelctl.cmd content rollback <先前已审核版本> --reviewer "本人 · 回退原因"
.\hotelctl.cmd content export
```

回退只允许切换到已审核版本，保留历次操作记录。重新打开速查验证版本及关键条目。已导入外部系统的资料需按各系统的版本单独恢复。备份时保留私有原稿、修订文件和一致的资料库副本，避免只保存生成表格。

工具固定使用仓库的 `runtime/hotel_content.sqlite3`，不加载私有 `.env`。如果 C 配置了其他 `HOTEL_CONTENT_DB_PATH`，每次在动作名前显式指定同一路径，例如 `.\hotelctl.cmd content --db D:/hotel-local/content.sqlite3 list`。可用 `stage --source <目录>`、`export --output <目录>` 指定其他本机目录。

## 现场待核与已知差异

- **早餐延时**在 FAQ 第 55 行写作周末及节假日，概况第 19 段写作周五、周六。暂用 13 楼嘉·咖啡西餐厅 07:00 起、建议 10:00 前到店，延时以当日公告为准。自助晚餐按 FAQ 第 62 行单列周五、周六 17:30 至 20:30。
- **禾小馆**位于 12 楼，依据是 FAQ 第 74 行。第 56 行给出云禾中餐厅营业时间，不能套用到禾小馆。
- **VIP 包厢**见 FAQ 第 75 至 87 行。1 至 3、5 至 11 号在 12 楼，12 号由拳和 13 号禾兴在 13 楼，未列 4 号。B 沙箱的 `is_vip` 是模拟迎宾标记。累计指定迎宾任务包含失败和未完成任务，不代表会员人数。门店会员映射、权益和真实数据接口仍需单独确认。
- **攻略**补齐梅花洲路线，槜李湖另作近程推荐，8 分钟指车程。博物馆周一闭馆保留法定节假日例外。停车提示注明住店期间到前台领券。
- **客房规模**按酒店概况为 225 间，仿真仅有 30 间。`PMS_INVENTORY_SOURCE` 通过 `sandbox`、`connected`、`unknown` 标识来源，入住率按实际返回的房源数计算。13 楼餐厅或 18 楼洗衣房可供咨询，不能由此授予机器人通行权。
