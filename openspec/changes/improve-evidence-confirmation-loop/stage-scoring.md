# G0 阶段评分契约

评分入口为 `sre_agent.evaluation.stages.score_stages`，版本 `evidence-stages-v1`。评分调用方必须单独构造 `IsolatedSupport`：`applicability` 为 `applicable`、`not_applicable` 或 `unknown`；`alternatives` 列出各组可互换的完整来源键 `(source, source_record_id)`；`verified_records` 保存从隔离原始材料核对的完整记录；`expected_services`、`allowed_granularities` 和 `required_edges` 由独立审核给出。这些字段不能放进运行输入、提示或工具结果，运行反馈不能充当答案。

每阶段输出 `{status, reason, evidence_ids}`，状态为 `satisfied`、`not_satisfied`、`not_applicable`、`unknown` 或 `not_recorded`。旧运行缺少新字段时保留 `not_recorded`，不补判成成功或失败。

| 阶段 | 判定依据 |
| --- | --- |
| `source_support_applicability` | 只看隔离审核给出的规则适用性与等效支持集合。 |
| `tool_preparation` | 保存的 trace／metric 准备状态；缺字段为 `not_recorded`。 |
| `model_dispatched` | 实际模型尝试数；零请求为未满足，不算模型主动未决。 |
| `support_acquired` | 任意真实工具的返回引用与隔离原始记录逐条一致，并取得一个完整等效支持集合；专用工具不被漏计。 |
| `support_in_context` | 一个实际模型请求中可见一个完整等效集合的记录内容。仅保留 ID、被省略或索引化的记录不计为已送达；没有模型输入事件为 `not_recorded`。 |
| `candidate_support_complete` | 原始候选自身引用完整等效集合，所需传播边在该候选内也引用正确方向和完整记录。 |
| `published_valid_confirmation` | 同一正式 finding 的服务、粒度、真实引用、等效支持和边引用全部满足；不同 finding 不能拼接。 |

`publication_review.service_label_blocked` 表示服务标签命中的支持性原候选没有成为同服务正式结论。`semantic_false_rejection` 仅在隔离审核规则适用、原候选引用充分、服务和粒度正确且仍被拦截时为 `true`；规则不适用时为 `null`。`legacy_correct_rejected` 原样透传旧值，旧评分函数及旧报告数值不改写。

`InvestigationRunner(record_model_inputs=True)` 在实际模型调用前生成 `model_input` 事件，只保存可见证据 ID 和输入／schema 的 SHA-256 摘要，不保存密钥或完整私有请求。默认关闭；新显式运行配置接线属于后续任务 8。协议修复再次发出请求时会有独立事件。输入构造失败或预算拒绝不生成该事件。

组统计入口为 `aggregate_group_scores`，版本 `group-stats-v1`。调用方传入同一方法的所有预定位置，字段为 `group`、`case`、`variant`、`state`、`applicable`、`published`、`valid_confirmation`，可选 `cost_usd`。失败和缺跑位置留在分母；先平均同案例重复，再平均同组案例，最后组间等权。`position_confirmation_rate` 和 `case_confirmation_rate` 另列以保留旧口径的可比性。完整、删减输入分别输出；同时记录预定位置、失败、缺跑、案例、全部组、适用组、确认组、发布和有效确认数量。零发布时 `confirmed_accuracy=null`，零适用组时适用组确认率为 `null`，零有效确认时每有效确认成本为 `null`。

冻结观测与隔离答案已从 `repro/frozen-evaluation-inputs/` 校验并恢复。历史轨迹均无 `model_input` 事件，因此 `support_in_context` 必须保持 `not_recorded`，不能从候选或引用反推已送达。外部 `source-audit.json` 已恢复，但只列出 `external-201/202` 的审核；`external-204/205` 的独立支持集合仍需核对或重新审核。在该工作完成前，不能声称外部案例的完整证据漏斗已经独立重算。历史结果仅供开发回归，不是本次新策略的真实成绩。
