# 新事故评测：数据来源与运行记录

这份目录供其他人核对最新一轮新事故评测。公开数据可直接从 [OpenRCA 2.0 / ops-lite](https://huggingface.co/datasets/anon-ops/ops-lite/tree/581eba39d0bfd2d397eded6cd7cbe3303255521a) 下载；实验使用固定版本 `581eba39d0bfd2d397eded6cd7cbe3303255521a`。不要用不断变化的 `main` 代替这个版本。

| 本项目案例 | 公开数据中的案例 | 输入 |
| --- | --- | --- |
| `external-201` | `ts1-ts-auth-service-response-replace-code-xn6gk2` | 完整 |
| `external-203` | 同上 | 删减 |
| `external-204` | `ts3-ts-preserve-service-response-replace-code-dtlxgb` | 完整 |
| `external-205` | 同上 | 删减 |

[source-metadata.json](source-metadata.json) 列出这两个公开案例用到的 22 个原始文件、固定版本下载地址、字节数和 SHA-256。每个案例有正常／故障阶段的日志、指标、追踪文件以及评分用的 `label.json`。评分标签不可提供给被测模型。

本目录另含：

- `baseline-v3.jsonl`：不启用证据复核的四次调查记录。
- `feedback-v3.jsonl`：启用证据复核的四次调查记录。
- `frozen-runtime-v3.zip`：这轮运行使用的源码快照。三份文件的 SHA-256 也在元数据中。

这两个 JSONL 是保存的运行结果，包括工具事件、候选结论、验证与用量；它们不是模型内部思维过程，也不包含完整的原始 HTTP 请求。公开数据集只能下载原始观测，**不能直接得到本项目的删减输入或这三份运行产物**。删减规则和结果分析见[评测报告](../../docs/reports/candidate-evidence-review.md)。这轮 v3 是发现环境和上下文问题后的开发复跑，不能算新的盲测；两种方法在两个完整案例上的正式证据确认都是 `0/2`。
