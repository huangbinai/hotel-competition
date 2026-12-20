# 11 · 酒店专库与 120 题离线评测准备

本工具核对专库清单、演练 D 的检索和重排协议，并将已脱敏的模型作答转换为比赛报告可读的评分表。全程在本机运行，不查询实际数据集、不调用模型、不连接 LinkSoul，也不发起导航或入住操作。4090 上既有语音入口按已占用处理，详见[双机核查记录](09-CLOUD-AND-AI.md)。

## 1. 建立可复现的基线

在仓库根目录执行。默认新建临时目录，最后一行打印目录路径。可用 `--out-dir` 指定仓库外尚不存在的新目录。`--json` 只改变终端摘要的格式。退出码 0 表示本地流程完成，1 表示材料或断言错误，2 表示参数错误。

```powershell
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py qa
```

| 输出文件 | 用途 |
|---|---|
| `qa_report.json` | 含原题集、D 检索器、本工具和专库声明的 SHA-256，以及逐题摘要、模拟分支、导入状态与人工成绩 |
| `scope.example.json` | 仅含合成摘要的专库清单示例。请复制后再填，禁止填入真实凭据、库 ID、服务地址或业务文本 |
| `answers_template.csv` | 空白作答表。按 ID 回查受控的原题，模板不复制问句或答案 |
| `grades.csv` | 供 `hotelctl report --grades` 导入。仅含题号、语种、类别、作答标记与人工 P/F |

[原始评测集](../modules/module_d_dialogue/02_云端知识库备份/eval_dataset_120.csv) 包含 105 道中文题，英、日、韩各 5 道。按原题号顺序遍历，逐题只把问句传给 D 的 [KnowledgeRetriever](../modules/module_d_dialogue/03_hotel_agent_sdk/knowledge_retriever.py)。原题要点和预期路径不进入检索请求。相同代码、题集和输入对应相同的四份输出内容。

工具在内存中替换传输层，复用 D 的 `ragflow_local` 请求组装、分库检索、切片解析、去重、重排与阈值过滤。每题分别核对两次 `/api/v1/retrieval` 的请求字段、库选择和合成 Bearer 头。有候选时再核对 `/v1/rerank` 的 `model`、`query`、`documents`、`top_n`，确保重排不携带检索凭据。四个模拟分支固定轮换，顺序与题目难度无关。

| 模拟分支 | 题数 | 断言 |
|---|---:|---|
| `faq_first` | 30 | FAQ 在前，文档在后，问答切片解析正确 |
| `document_first` | 30 | 重排后文档在前，FAQ 在后 |
| `below_threshold` | 30 | 两条模拟分数均低于演练阈值 0.5，候选全部剔除 |
| `empty` | 30 | 两库均无结果，跳过重排 |

合计 120 次 FAQ 请求、120 次文档请求和 90 次重排，均为内存调用。这些数字只说明协议分支得到执行。默认模型作答和人工评分均为 0，120 题待实测，全卷正确率与首音均留空。模拟不会验证真实命中率、FAQ 直出、事实正确性、语音、带路或服务容量。

## 2. 核对获批的酒店专库清单

授权方在受控环境内分别核实酒店 FAQ 库、酒店文档库、禁止复用的其他库，以及 D 实际拟选用的两类库。对每个库 ID 去掉首尾空白后，按原大小写的 UTF-8 字节计算 SHA-256，使用 64 位小写十六进制摘要。核准清单与拟选清单应由各自记录独立取得。请在仓库外复制 `scope.example.json`，改为以下内容。

| 字段 | 填写要求 |
|---|---|
| `project`、`provider` | 保留 `hotel-competition` 和 `ragflow_local` |
| `source` | 合成演练用 `synthetic`。核准清单用 `declaration`，替换全部示例摘要 |
| `approved.faq`、`approved.doc` | 经授权的两组专库摘要，组间不得重叠 |
| `excluded` | 已知禁用库的摘要，不得与任一核准库重叠。未拿到范围证明时保留合成模式 |
| `selected.RAGFLOW_FAQ_DATASET_IDS`、`selected.RAGFLOW_DOC_DATASET_IDS` | D 拟选库的摘要，必须分别属于相应授权组。现有 Bridge 的 `RAGFLOW_PDF_DATASET_IDS` 不能直接代入 |

每组填 1 至 100 个不重复的摘要。工具拒绝未知字段、重复键、原始 ID、混用两类库、未获准库、禁用库及占位清单冒充核准清单。禁止附加服务地址、API Key 或 SDK 配置。校验通过时，演练按所选库的数量生成合成标识，实际摘要不会传给检索器。`permissions_verified` 始终为 `false`。本地集合校验无法验证材料真实性或实际凭据权限。

```powershell
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py qa `
  --scope D:/evidence/hotel-scope.json --out-dir D:/evidence/qa-prep --json
```

## 3. 衔接真实模型作答与人工复核

经另行授权并确认专库权限后，由受控评测环境按原题号采集真实模型答复。单独保管模型版本、规则版本、知识库批次、采集时间和来源证明。使用独立会话，禁止把题目期望要点送入模型。保留现有唯一语音入口，不为评测启动第二个 D。对姓名、电话、证件、订单、密钥、内部资料及其他敏感内容先行脱敏，原始记录和明文回复不得入库或提交到 Git。

复制空白模板，保留原列和题目摘要。仅在实际作答行的 `来源` 栏填写 `model`，在 `实际回复(填)` 栏填脱敏答复。可填有限非负的 `响应耗时ms(填)`，该值不参与首音统计。人工逐题对照原题要点后填写大写 `P` 或 `F`。有回复、未判分的行保留待复核。未作答行的四个填写栏全部留空。也接受未改动原题六列的原始 CSV 副本。两种格式都可只保留部分题号，文件使用 UTF-8，须位于仓库外。

```powershell
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py qa `
  --scope D:/evidence/hotel-scope.json `
  --answers D:/evidence/reviewed-answers.csv --confirm-real `
  --out-dir D:/evidence/qa-reviewed
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py report `
  --grades D:/evidence/qa-reviewed/grades.csv
```

`--confirm-real` 由记录人声明材料来自真实模型，工具无法验证来源。未声明、明确标为模拟、重复题号、原题版本不匹配、无回复却填分或耗时均会阻止导入。不得将合成数据填入实测表。报告只保留作答状态和人工评分，不回显自由文本。导入时仍单列模拟回放，模拟不会增加已答题数。请使用 `grades.csv` 交给[比赛报告](08-COMPETITION-REPORT.md)，避免原始答复进入共享材料。

人工评审应覆盖 FAQ 直出与冲突、无资料时转人工、酒店政策、四语回答、模糊带路仅提示、入住和 OTA 边界。逐题文本判断、实际声学首音、真实设备回执和物理到达分别留证。仅在 120 题全部有人工评分后展示全卷正确率。
