# 08 · 比赛评测与证据留档

在仓库根目录运行下列命令。脚本只读项目内的题库和本地导出文件，使用 Python 标准库，不启动服务、不访问设备。无需 `.env`、模型或 LinkSoul 账号。

```powershell
D:/esp/python.exe deploy/scripts/hotelctl.py report
```

运行后终端按行输出三个绝对路径。`competition_report.md` 适合赛前复核，`competition_report.json` 含逐题状态和聚合值，`grades_template.csv` 可用表格软件填写。每次默认新建临时目录，需长期保存时用 `--out-dir` 指向本机新目录。已有同名文件时命令退出并保留旧文件。

## 第一步　核对离线基线

原始 [120 题评测集](../modules/module_d_dialogue/02_云端知识库备份/eval_dataset_120.csv) 包含中文 105 题，英文、日文、韩文各 5 题。脚本按题号和原题类别汇总，报告不展示问句、参考答案、作答原文、访客信息或设备标识。

脚本将题目原文同时作为原始输入和归一化输入，在业务路由回复成功的假设下，依次调用 D 的 `MetricsLogger.begin_guide` 和 `MetricsLogger.record`，在内存中捕获带路事件。使用 D 的带路专用回复，无专用回复时提供占位值。临时指标随本轮规则检查结束销毁。实际 ASR、知识库回答、声学首音和机器人受理均需独立证据。

原题单轮基线 `dataset.guide_rules` 保留 120 道题各自第一轮的结果。6 道 `nav_intent` 题的提示点位与 `ACTION:goto(...)` 预期一致，首轮 `dispatch_requested=true` 且点位正确的请求为 0 道。首轮只应提示，避免对复合问句直接派发。

### 单独核对第二轮确认

`dataset.confirmation` 对每道带路题建立三个互不相干的会话，各自重放原题，再在同一会话紧邻的下一轮、20 秒内给出一种回复。每轮分配独立事件 ID。报告列出逐题结果和各项通过数，分母均为带路题的数量。

| 检查 | 通过条件 |
|---|---|
| 首轮仅提示 | 三个分支均在回复中提示预期点位，发送一条正确点位的提示事件，无派发请求 |
| 明确确认 | 首轮符合要求，答复“确认去”加契约中的中文点位名后，只向对应点位申请一次，事件 ID 独立 |
| 仅说“好的” | 首轮符合要求，第二轮未申请派发 |
| 取消 | 首轮符合要求，第二轮说“取消”后未申请派发 |

第二轮结果不替代原题基线，也不计入人工答题分数、运行证据或导航完成率。请求即使被生成，也还需经过 Hub 鉴权、任务锁和 A 回执。

## 第二步　录入人工成绩

复制评分模板后按题号填写，另存为 UTF-8 CSV。`--grades` 也接受原始评测集的已填写副本。请勿修改原题库或提交含客人信息的文件。

| 已作答(Y/N) | 是否通过(P/F) | 计入状态 |
|---|---|---|
| 空白或 N | 空白 | 待实测 |
| Y | 空白 | 待人工复核 |
| Y 或空白 | P | 通过 |
| Y 或空白 | F | 失败 |

原题副本有回复、无评分时计入待人工复核。缺失的题号仍为待实测。重复题号、未知题号和无效评分会中止导入。已评题正确率按通过数除以已评数计算，全卷正确率需 120 题全部有评分。未完成的语种或类别同样保留未评分数量。仅凭规则命中、系统 `resolved` 或有回复无法判定答案正确。

```powershell
D:/esp/python.exe deploy/scripts/competition_report.py --grades D:/evidence/grades.csv
```

## 第三步　按来源添加运行证据

所有参数均可单独使用。下例中的文件须为已取得的本地导出。统一入口 `hotelctl report` 透传同名参数。

```powershell
D:/esp/python.exe deploy/scripts/competition_report.py `
  --grades D:/evidence/grades.csv `
  --simulation D:/evidence/sim-events.json `
  --readonly D:/evidence/readiness.json `
  --field D:/evidence/field-events.jsonl `
  --out-dir D:/reports/round-01
```

- `--simulation` 与 `--field` 分别接收一份仿真或现场证据。保留 Hub `/api/events` 的 `{"items":[...]}` 结构时按最新在前读取。普通 JSON 数组、`{"events":[...]}` 和 JSONL 按最早在前读取。建议包含完整任务周期，避免只截取最后一页。若标注顶层 `source`，应分别为 `simulation`、`field`，不可指向同一文件。文件归属由导出人核实。
- `--readonly` 接受 `robot_readiness.py --json` 的本机首检输出。基础摘要提取证据类型和软件、资料完整性、地图匹配三项布尔结果。传入[连续帧离线回放](07-ROBOT-READINESS.md)的首检输出时，另列回放范围、帧数、有效帧数、窗口检查、定位、遥测、同图文档和 11 点绑定。地图模式的完整遥测、未核对的文档与点位均留空。不会复制坐标、地图编号、底图、诊断原文或设备标识。只读摘要不能证明现场定位、运动或声学表现。
- `--field-hours` 仅填写有独立现场记录的驻场小时数。留空时显示 `—`，不会按首末事件间隔推算。该值属于人工声明，不能自动签收。

### 首音

支持 [Hub 标准事件](../contracts/events.schema.json) 和 D 的 `dialogue_metrics.jsonl`。按 `event_id` 去重，仅接收 `wakeup_to_first_audio_ms` 的有限非负数。整轮耗时和评分表的“响应耗时ms(填)”均不参与首音统计。历史版本若将整轮耗时复制到首音字段，导入前必须由记录人剔除，脚本无法辨明其来源。

P95 使用升序第 `ceil(0.95 × 有效样本数)` 个值。≤2 秒占比按不超过 2000 毫秒的有效样本数除以全部有效样本数计算。无有效样本时均值、P95 和比例留空。仿真计时仅列在仿真组。

### 导航

按 [机器人协议](../contracts/robot_ws_protocol.md) 和 `task_id` 归并任务。D 意图和请求不构成运动证据。C 或 A 的 `STARTED` 确定唯一目标，实际到达取 A 的 `ARRIVED`。开放状态、缺少目标、目标不符、缺返航策略或回执不全的任务均不计成功。失败与取消单列，迟到的到达回执不能改写结果。

| 指标 | 分子 | 分母 |
|---|---|---|
| 目的地到达率 | 中止前到达指定目标的任务 | 全部可归并任务 |
| 完整往返率 | 到达目标后又回到 `welcome_origin` 且未失败、取消的任务 | 需要返航的任务 |
| 任务完成率 | 明确单程且到达、直接回原点到达、完整往返的任务 | 全部可归并任务 |

`auto_return_origin=true` 或 `RETURNING_ORIGIN` 说明需要返航，直接回原点的任务除外。分母含未结束的任务，无分母时比例留空。现场运动、声学表现和驻场记录仍按[彩排签收清单](05-REHEARSAL-CHECKLIST.md)单独核验。
