# C 看板四语唤醒首音

`dialogue_stats.asr2llm_by_lang` 按中英日韩分别累计 `trigger_type=asr2llm` 的平台文本对话轮次。`audio2llm_by_lang` 单独保留旧音频轮次供兼容，二者不混算。语言由 D 根据文本推断，不能据此判定平台识别正确率。`resolved_turns` 表示成功输出正文，用于有效回复率。人工核验正确率和实测声学首音单独采集，缺样本不补零。

`GET /api/dashboard/summary` 的 `dialogue_stats.first_audio` 含 `overall` 及 `by_lang` 下固定的 `zh`、`en`、`ja`、`ko` 四组。各组累计统计 `trigger_type = wake_word` 的 D 上报事件。既有 `kpis.avg_response_ms` 继续统计全部触发类型。不得把 D 上报当作现场声学签收。

| 字段 | 口径 |
| --- | --- |
| `turns` | 组内全部唤醒词轮次 |
| `samples`、`missing_or_invalid` | 有限且非负的 `wakeup_to_first_audio_ms` 数值个数，以及其余轮次 |
| `coverage_pct` | 有效样本占全部轮次的百分比 |
| `mean_ms`、`p95_ms` | 有效样本均值和最近秩第 95 百分位，秩从 1 开始向上取整 |
| `within_2s` | 有效样本中不超过 2000 毫秒的个数 |
| `within_2s_pct`、`within_2s_all_turns_pct` | 两秒内个数分别占有效样本和全部轮次的百分比 |

均值和百分比保留两位小数。空组计数为 0，分母为 0 的比率及无样本的均值、百分位为 `null`。不以整轮耗时、模型首字或请求受理时间补值。
