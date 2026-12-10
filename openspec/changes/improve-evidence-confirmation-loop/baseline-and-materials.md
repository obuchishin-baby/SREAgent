# G0 基线与材料核对

核对日期：2026-12-08；仓库 `main`，基准提交 `8366767cfe05711c0cae74782c27abf9411cc337`。本变更开始前后的工作区修改只涉及当前实施源码、测试及新增的 `improve-evidence-confirmation-loop` 目录；`docs/reports/`、`evaluation/`、其他 OpenSpec 变更和主规格没有工作区改动。既有任务勾选和已发表数字未被重写。

## 冻结基线配置

| 用途 | 清单及当前 SHA-256 | 保留的行为 |
| --- | --- | --- |
| 本地连接开发 | `evaluation/ops_lite/candidate_evidence_review_dev_v4.json`；`3925eaee0a34221b4f4537dd80247a9eb6a587aa45c202e0dfe47a3dca15323f` | `local-lab-101/102`，B2，显式复核，DeepSeek Flash，`local-lab-v1`；两位置、一个独立组。 |
| 外部 auth 所在新组基线 | `evaluation/ops_lite/candidate_review_holdout_baseline_v3.json`；`4b3898a4077589b173c599def19633002948675b7f427d5b5f27ff3df0ee1864` | `external-201/203/204/205`，B2-coverage，复核关闭，DeepSeek Flash，`ops-lite-v2`；四位置，包含完整及删减输入。 |
| worker 默认 | `src/sre_agent/settings.py` | B2、脚本模型、知识关闭；新 receipt 与 `external-error-path-v2` 尚未改变默认选择。 |

两份冻结清单的单次预算相同：12 次模型请求、16 次工具尝试、24,000 输入、1,500 输出、60,000 总 tokens、180 秒调查、5 秒收尾、3 秒工具和 30 秒模型超时、20 条工具记录。清单中的旧源码摘要属于冻结运行版本，不能拿当前已修改工作区与之比较后宣称旧运行材料被篡改。

## 主规格与前序未归档变更

主规格 `openspec/specs/` 描述基础提交、授权、只读工具、预算、证据和评测行为；下列前序变更的增量要求仍未归档入主规格。实施与最终归档需要按这些增量及当前源码核对，不能仅按主规格回退实现。

| 前序变更 | 本轮依赖的增量 |
| --- | --- |
| `expand-rca-evidence-and-validation` | 跨服务调用关系取证与外部传播评分。 |
| `improve-b2-localization` | 异常排名、定向查询和独立检查覆盖。 |
| `refine-b2-evidence-followup` | 多延迟候选及同一服务多指标补查。 |
| `improve-rca-investigation-flow` | 候选推进、指标语义、调用链对照及外部发布规则。 |
| `reduce-investigation-context-overflow` | 收尾判断及上下文省略与来源覆盖分开表达。 |
| `validate-model-connection-lifecycle` | 本地连接案例的决定性证据及配对验证。 |
| `improve-candidate-evidence-review` | 有界复核、原始候选保留、主动未决与发布拦截分开评价。 |

## 新字段兼容表

| 新字段或入口 | 旧数据读取 | 当前写入与判定 |
| --- | --- | --- |
| `Evidence.content_digest` | 缺失可读，值为 `null`；不倒填旧记录。 | 新原始记录按规范 JSON 计算 SHA-256；同来源键不同内容保留两个引用和冲突。 |
| `Evidence.source_sampled`、`ToolResult.source_sampled` | 缺失默认为 `false`；旧 `truncated` 保持原值。 | 新来源采样单独标记，同时保留既有 `truncated` 展示；`v2` 完整性同时检查两者。 |
| `QueryReceipt.schema_version`、`query_receipts` 检查事件 | 旧事件没有 receipt 时，仅按旧证据首次覆盖字段生成版本 1 兼容 receipt；未知附加字段忽略。 | 新事件版本 2 增量保存参数、状态、窗口、覆盖、采样、截断、耗时和返回引用；空查询也留 receipt。 |
| `RunSettings.evidence_event_version` | 缺失默认为 `1`，旧 worker 事件格式继续可读。 | 显式设为 `2` 才在 worker 持久化 receipt 与模型输入摘要；回退为 `1` 不改写存量事件。 |
| `external-error-path-v2` | 旧 `v1` 按首次记录截断状态判定。 | `v2` 独立入口检查 receipt 对声明窗口和服务过滤的适用性；默认入口仍为 `v1`。 |
| 查询历史长过滤值 | 旧短参数结构原样可见。 | 超过 96 字符的值用前缀加 SHA-256 摘要区分，完整参数保留于检查事件／receipt。 |

## 材料清单与缺口

| 材料 | 冻结清单列出 | 当前状态 |
| --- | ---: | --- |
| 本地连接观测及清单 | 7 个文件 | 原件已恢复至 `repro/frozen-evaluation-inputs/local/observations/`；逐文件大小、SHA-256 与冻结清单一致。`repro/connection-lifecycle/observations/` 仍是另行发布的脱敏版本。 |
| 本地连接答案及审核记录 | 9 个文件 | 原件已恢复至 `repro/frozen-evaluation-inputs/local/answers/`；逐文件大小、SHA-256 与冻结清单一致。答案只供评分端。 |
| 外部新组观测及清单 | 13 个文件 | 原件已恢复至 `repro/frozen-evaluation-inputs/holdout/` 的四个 ZIP 与独立清单；校验脚本逐条流式验证。已另解压至被 Git 忽略的 `artifacts/m2/frozen-inputs/holdout/observations/`，与答案分开。 |
| 外部新组答案及审核记录 | 9 个文件 | 原件已恢复至同一冻结包的四个 ZIP 与独立 `pair-audit.json`；逐文件摘要与清单一致。已另解压至 `artifacts/m2/frozen-inputs/holdout/answers/`，仅供评分端。 |
| 三份历史 SQLite 账本 | 10 个位置 | 已恢复至 `repro/evaluation-ledgers/`；文件大小及 SHA-256、SQLite 完整性、规范 JSON 清单指纹和位置列表均匹配。10 个位置均为 `completed`，未知用量次数为 0。 |
| 历史轨迹 JSONL 与外部冻结源码 ZIP | 4 个文件 | 两份外部 JSONL 与外部源码 ZIP 位于 `repro/candidate-review-holdout/`；本地连接组独立 `B2.jsonl` 位于 `artifacts/m2/candidate-evidence-review-v4-live/`。本地 JSONL 两行与其 SQLite 账本结果逐条一致；外部两份各 4 行也与对应账本一致。ZIP 内 65 个源码文件与两份外部清单摘要一致。本地组单独冻结源码 ZIP 仍缺失。 |
| 外部新组公开源文件 | 22 个文件，20,819,673 字节 | 已通过本机 7890 代理下载至 `artifacts/m2/candidate-review-holdout/source-files/`；22 个文件的大小和 SHA-256 均与 `source-metadata.json` 匹配。源目录包含 `label.json`，只能用于离线准备和评分，不得整体挂载给运行端。 |
| 冻结评测清单与历史文字报告 | 上述两份 JSON 和 `docs/reports/` | 存在；只能用于配置与历史结论核对，不能替代原始重评分。 |

本地连接账本的最终状态与 `recorded-outcome.json` 的两例摘录一致：`local-lab-101` 为证据不足且未发布，`local-lab-102` 为支持且发布。新冻结包的 16 个本地文件与 22 个外部文件不仅通过包内大小、SHA-256 校验，其摘要集合也与两份既有评测清单逐项完全一致。`repro/connection-lifecycle/verify.py` 属于已观察案例的离线开发回归，不证明模型重新运行的结果。本地组单独冻结源码 ZIP 仍未恢复，故任务 1.2 继续标记未完成；9.2 已完成部分离线重评分，逐请求上下文阶段因旧轨迹未保存输入仍不能补证。运行输入与隔离答案必须继续分开。
