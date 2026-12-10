# 同次运行原件上传清单

核对日期：2026-12-08。目标是 M2 本地连接组的 `candidate-evidence-review-dev-v4`，两个位置为 `local-lab-101:B2:1`、`local-lab-102:B2:1`。冻结清单为 `evaluation/ops_lite/candidate_evidence_review_dev_v4.json`（文件 SHA-256：`3925eaee0a34221b4f4537dd80247a9eb6a587aa45c202e0dfe47a3dca15323f`）。`evaluation/public/run_manifest.json` 属于 M1 public test，不是本组清单。

| 原件 | 当前状态 | 同次运行核对要求 |
| --- | --- | --- |
| `artifacts/m2/candidate-evidence-review-v4-live/B2.jsonl` | 已恢复，41,426 字节；SHA-256：`df3bc033e52f45aa8c1f1050af62c452f26a90e78bc5b18d4e754eb228870d17`。两行的结果与本地组 SQLite 账本逐项一致 | 原文件名和两个位置均保留；这是 M2 本地组，不可换用其他 B2 版本。 |
| 本地组该次运行的冻结源码 ZIP | 未找到；原文件名、SHA-256、对应提交／版本及打包时间待原件核对 | 不得用当前工作目录或 `repro/candidate-review-holdout/frozen-runtime-v3.zip` 替代。 |
| 外部组答案引用的 `source-audit.json` | 已恢复至 `artifacts/m2/candidate-review-holdout/source-audit.json`，1,307 字节；SHA-256：`f866cb9ea5a6395c2cf869d111bc11b7219a57534e8b5ab23c57be74619704ec`。文件涵盖 `external-201/202`，没有文件路径引用 | 保留原件；`external-204/205` 的独立支持审核仍需核对是否存在对应材料。 |
| 本地组逐请求输入／输出日志 | 未找到 | 至少保留请求 ID 或 response ID、时间、case／方法／重复轮次、实际发送的消息及证据正文、响应与用量；上传前移除 API key、授权头等机密。 |

现有 `repro/evaluation-ledgers/connection-lifecycle-v4.sqlite`（SHA-256：`26312d201be6443b1e92dfd9b3674260a9be981f0dd04bd275c75e586a759c64`）保留两个位置的完整结果、`response_id` 和逐调用用量，但没有完整请求消息；它不是上述独立 `B2.jsonl` 或请求日志。当前 `record_model_inputs` 事件仅保存可见证据 ID 和摘要，不保存证据正文。若旧运行未记录完整请求，无法事后从账本补证；须先实现并验证脱敏的完整请求记录，再以新运行版本重跑，不能将新日志归为旧运行。

当前已有同次本地组 `B2.jsonl` 和账本，但仍没有该次运行的冻结源码 ZIP 及完整逐请求消息日志，因此不能称为完整可复现上传包。找到余下原件后先逐项核对来源、摘要和敏感字段，再整理归档。
