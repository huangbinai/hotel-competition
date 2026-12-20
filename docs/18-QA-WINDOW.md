# 18 · 酒店专库与 120 题实测窗口

[`qa-window`](../deploy/scripts/qa_window.py)核对一批人工声明的模型作答和评分。工具读取仓库内的标准题集和指定的本地脱敏清单，不访问 RAGFlow、模型、LinkSoul、机器人或客户库。输入无需提供答复原文。题集、选库、版本和来源声明通过核对后，仍需现场留证和人工签收。

## 先查看缺项

```powershell
.\hotelctl.cmd qa-window --json
.\hotelctl.cmd qa-window --template
```

没有材料时，第一条命令返回 1，显示已答 0/120、未提供专库声明、全卷正确率和目标结论均为空。第二条只输出空白 JSON，返回 0。它不会默认选择知识库。未绑定专库的模板可用于熟悉格式，实际记录前请重新生成带有专库摘要的模板。

## 绑定专库和题集

1. 按[专库清单说明](11-HOTEL-QA.md)在仓库外准备 `scope.json`，`source` 使用 `declaration`。保留核准的 FAQ 和文档库、排除范围、D 实际选库的独立摘要。不得使用合成示例。
2. 从 Bridge 的独立记录取得 `bridge-selection.json`。该对象恰有 `RAGFLOW_FAQ_DATASET_IDS` 和 `RAGFLOW_PDF_DATASET_IDS` 两个键，值分别为 FAQ 和文档库 ID 的 SHA-256 摘要数组，必须与 D 的 FAQ 和 `RAGFLOW_DOC_DATASET_IDS` 各自匹配。每个 ID 去首尾空白、保留大小写，按 UTF-8 计算 64 位小写十六进制摘要。不要复制 D 声明代替独立核查。酒店专用 LinkSoul 实例的归属无法证明选库范围和访问权限。
3. 在仓库根目录运行以下命令。示例假定 `D:/evidence` 已存在。仅在命令成功后保存到新的仓库外文件。只接受本机未链接的普通 UTF-8 JSON 文件，每份不超过 4,000,000 字节。禁止附加问答正文、人员信息、真实库 ID、设备或会话标识、服务地址、凭据和备注。

```powershell
$selection = @('--scope', 'D:/evidence/scope.json', '--bridge-selection', 'D:/evidence/bridge-selection.json')
$blank = .\hotelctl.cmd qa-window @selection --template
if ($LASTEXITCODE -eq 0) {
    $blank | Out-File -Encoding utf8 -NoClobber D:/evidence/window-01.json
}
```

模板沿用 [`qa`](11-HOTEL-QA.md) 的原题文件摘要、逐题摘要和专库声明摘要。固定题号为 `EVAL-001` 至 `EVAL-120`，中文 105 题，英、日、韩各 5 题。版本、题号、语种和逐题摘要须保留模板原值。每次评测单独保存模板和声明。更换模型、提示规则、专库批次、题集或评测窗口后另建文件。

## 记录实测和人工评分

获得专库与模型评测授权后，在受控环境按题号独立提问，不把参考要点提交给模型，不启动第二个 D。将原始来源、模型及规则版本、知识批次、采集时间和人工复核记录留在受控环境。这个工具不执行提问，也不接收上述原始记录。

| 字段 | 填写方法 |
|---|---|
| `source` | 模板为 `blank`。仅在确认本批为实际模型评测后改为 `field_declaration`。 |
| `window_id` | 为该次评测分配 1 至 100000 的本地整数编号。已尝试的各题按各自来源记录同一编号。禁止复用其他窗口的结果。 |
| `model_revision_sha256`、`knowledge_revision_sha256` | 对受控环境中的模型与提示规则版本记录、酒店知识批次记录分别计算 SHA-256，填 64 位小写十六进制。不能用空内容摘要或重复单字符占位。 |
| `records[].answer_sha256` | 有完整有效回复时，对逐题脱敏答复去首尾空白后按 UTF-8 计算 SHA-256。无有效回复填 `null`。保留可供人工复核的脱敏原件。 |
| `records[].grade` | `untested` 表示未测，逐题 `window_id` 和答复摘要均为 `null`。`no_response` 表示本次已问但没有有效回复，须有窗口编号。已有有效回复、尚未判分填 `review`，人工判对填 `pass`，判错填 `fail`。后三种均须有同一窗口编号和答复摘要。 |

等待语、无正文、失败兜底、流中断等应保留为未取得有效回复。对照题意正确拒绝或转人工的完整答复仍需按要点评分。单独的 `resolved` 事件、合成检索通过和服务在线均不能证明作答正确。允许只填部分题目，缺行不会缩小分母。重复题号、错误语种、跨窗口、版本不一致、未知字段、重复 JSON 键或评分与答复矛盾将阻止整批导入。

## 查缺和导出

```powershell
$batch = $selection + @('--input', 'D:/evidence/window-01.json')
.\hotelctl.cmd qa-window @batch --json
$grades = .\hotelctl.cmd qa-window @batch --grades
if ($LASTEXITCODE -eq 0) {
    $grades | Out-File -Encoding utf8 -NoClobber -ErrorAction Stop D:/evidence/window-01-grades.csv
    .\hotelctl.cmd report --grades D:/evidence/window-01-grades.csv
}
```

- `gap_ids` 分列缺行、未测、无有效回复、待判分和错答题号。`languages` 按原题四语分别计算。前三类均计入既有报告的 `untested`，`review` 算已答未判，`fail` 算已判错误。`graded_accuracy_pct` 仅描述已判分子集。全卷 120 题都有人工判分时才给出 `full_accuracy_pct` 和目标结论。项目参考目标为 ≥90%，即至少 108 题正确，官方评分规则另行确认。
- 普通报告在完整且达到项目参考目标时返回 0。缺测、未判完或低于目标返回 1，材料或参数错误返回 2。`--grades` 要求 120 题全部通过格式核对并完成人工评分。满足时输出题号、语种、作答标记和 P/F，返回 0，低于目标的完整成绩也可以如实导出。未完成时不输出 CSV，返回 2。
- 表格可直接交给[比赛报告](08-COMPETITION-REPORT.md)，原批次声明应在受控环境另行保留。只需整理脱敏答复 CSV 时可继续使用[原有评测工具](11-HOTEL-QA.md)。本工具不能证明摘要来源、模型身份、实际权限或评分真实性，`permissions_verified`、`provenance_verified` 和 `field_accepted` 始终为 `false`。
