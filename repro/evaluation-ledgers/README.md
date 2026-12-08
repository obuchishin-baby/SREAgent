# 评测 SQLite 账本

这里保留三份**原始** `batch.sqlite` 账本，文件名注明了所属实验。每份只有 `manifest` 和 `attempts` 两张表：前者保存冻结清单的哈希，后者保存每个评测位置的预算、实际费用和完整运行结果。运行结果中包括工具事件、候选结论与验证记录。

| 文件 | 大小 | 评测记录 |
| --- | ---: | ---: |
| `holdout-baseline-v3.sqlite` | 528,384 字节 | 4 |
| `holdout-feedback-v3.sqlite` | 540,672 字节 | 4 |
| `connection-lifecycle-v4.sqlite` | 61,440 字节 | 2 |

总计 **1,130,496 字节**（约 1.08 MiB）。[metadata.json](metadata.json) 记录各文件的 SHA-256、评测位置和对应的 JSONL 轨迹。两个 holdout 账本对应[新事故评测资料](../candidate-review-holdout/README.md)；本地连接组账本对应[证据复核报告](../../docs/reports/candidate-evidence-review.md)。

这些账本按原文件复制，未做字段脱敏。发布前检查了 SQLite 完整性、账本结果与 JSONL 轨迹的一致性，并扫描了常见凭据、私钥、数据库连接串和本机用户路径；这三份文件没有检出相应内容。扫描结果不代表其他 `artifacts/` 文件也可直接上传。
