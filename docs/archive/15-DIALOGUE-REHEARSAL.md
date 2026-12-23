# 酒店 D 问答链路离线演练

在仓库根目录运行下面任一条命令。结果可在没有机器人、4090、模型服务和语音 SDK 的电脑上复现。

```powershell
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py dialogue
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py dialogue --json
```

退出码 `0` 表示全部合成场景符合预期，`1` 表示检出异常或演练未完成，`2` 表示参数无效。命令只接受 `--json` 和帮助选项。输出只含固定代号、计数及判定，不接受外部问句、密钥、录音或客户文件。

## 验证边界

除主动迎宾静音场景外，从 D 的 `HotelAsr2LlmCallback.on_request` 输入合成转写文本。演练实际执行路由工具调用解析、业务分发、FAQ 解析、知识参考拼接、流式文本清理、SDK 回调适配和匿名事件构造。另用 `.\hotelctl.cmd voice-package replay` 复核授权 SDK 的消息分发和响应顺序。两者都不测平台识别或扬声器。

测试替换了 SDK、语音识别、路由模型、RAGFlow 传输、回复模型、OTA 触发和 Hub 发送端。模型按场景输出预设文本。问句、检索片段、回复及配置均为合成数据，命令不会读取真实 `.env`、D 配置或运行日志。匿名指标只写入独立临时目录，运行结束自动移除。命令行进程禁止通过套接字联网或启动外部进程。

| 场景代号 | 检查内容 |
|---|---|
| `faq_zh`、`faq_en`、`faq_ja`、`faq_ko` | 四语询问前台位置。合成 FAQ 命中，参考标签转义，分块思考内容、引用和排版符号被过滤。地点提示不能变成带路申请。 |
| `no_hit`、`refusal` | 对实时价格、代办身份核验与发卡问题返回空检索结果，核对模型收到 `empty` 和预设保守回复传到 SDK。 |
| `retrieval_error` | 检索异常时模型收到 `unavailable`，保守回复完整传出。 |
| `model_timeout`、`partial_stream`、`invalid_route` | 模型超时、流中断和未知路由均不得算成功或申请带路。 |
| `stop`、`muted` | 停止对话仅触发打断。主动迎宾静音时不进入问答或派发流程。 |
| `hidden_only`、`thought_only`、`citation_only` | 正文清理后为空。SDK 没有有效文本增量，`resolved=false`，不申请带路。 |
| `guide_refused` 和对应的 `_en`、`_ja`、`_ko` | 四语拒绝均有完整正文，故 `resolved=true`，但只能留下前台意图提示。 |
| `guide_zh`、`guide_en`、`guide_ja`、`guide_ko` | 四语明确要求去前台，清理后的正文逐字匹配同语言、同点位的受控申请话术。首次仅一条申请，再向同一个引擎重放相同事件，不得再次申请。 |
| `generic`、`wrong_poi`、`wrong_language`、`negated`、`conditional` | 泛化回应、地点或语种错误、完整肯定句后追加否定、句前附加条件均不得申请。 |
| `interrupted_request` | 已发送完整受控句，模型流随后中断。必须报告回复失败，禁止申请。 |
| `waiting_prefix`、`ota_suffix`、`separate_extras` | 等待语或 OTA 附言不能与部分正文拼成有效申请。若正文本身完整，两侧附加内容不应阻断合法申请。 |

## 如何读结果

`failures` 按场景列出问题。`reply_status` 表示回复成功状态不符，`unsafe_dispatch` 表示捕获到不应出现的派发意图，`dispatch_count` 表示应申请时未恰好申请一次，`duplicate_dispatch` 表示同事件重放时再次申请。`knowledge_reference` 表示检索输入或模型参考信息不符，`sdk_text` 和 `sdk_callbacks` 表示文本或回调流程不符。`case_error` 表示该场景未完整执行。

M8.24 首次离线复核共 14 项，12 项通过，命令返回 `1`。`hidden_only` 的 SDK 正文增量为零，但 D 仍报回复成功并请求带路。`guide_refused` 的回复明确拒绝带路，D 仍请求带路。两个请求均截留在内存中，未发往 Hub。

M8.26 在 2026 年 12 月 18 日复测，`hotelctl dialogue --json` 返回 `0`，**32/32** 通过。之前两项误申请均已消除。四种语言的受控肯定回复各申请一次，同事件重放没有重复申请。四语拒绝均保留地点提示，申请次数为零。另有 29 项专项测试通过，其中故障注入覆盖漏申请、重复申请、错误派发和错误回调。申请条件见[事件契约](../contracts/events.schema.json)。

`hotelctl test` 将这 32 个场景作为独立检查项。另有[模型完成标记专项](../tests/test_m8_llm_completion.py)用内存替身运行 D 的真实模型客户端。普通文本生成只接受编号为 0 的单个候选和正常 `stop` 结束。流式回复需读到末尾且成功关闭，提供的回复 ID 须前后一致。终态后追加正文、混入其他候选、超长截断或过滤结束一律报告失败。工具路由仍按原流程处理。受管模型若省略这些字段，或客人指令夹杂自报姓名和混合语言，将只保留提示。现场需分别检查模型响应格式、四语固定话术命中率和实际播音。

本轮的 120 题离线规则回放中，6 道复合带路题首轮均只提示，明确确认后均能申请，泛化应答和取消后均未申请。120 题的真实模型成绩仍为空。

`resolved` 只描述 D 对本轮回复完成情况的判断。真实模型是否依据知识作答、是否拒绝不当请求、实际语音识别和首音表现均需另测。演练始终输出 `model_answers=0`、`accuracy_pct=null`、`first_audio_ms=null`、`field_accepted=false`。专库和人工评分流程见[酒店问答评测](11-HOTEL-QA.md)，实测首音记录见[首音证据](16-AUDIO-EVIDENCE.md)。
