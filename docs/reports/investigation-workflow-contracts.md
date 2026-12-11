# 调查工作流离线契约审计

状态：**design 9.1 离线契约回归已通过；P3 独立效果验收未完成**。本文件不代表真实模型批次的效果结论。

`workflow_acceptance.score_contracts` 只读取冻结的 `RunArtifact`，不调用模型或工具。每个 artifact 保存来源、指纹、授权服务和工具、窗口、原始证据与查询 receipt、预算、事件、实际调用次数、token 与停止原因。`model_input` 事件保存实际发给模型的消息、schema、上下文 manifest 及其 `required` 硬保护组；DeepSeek 适配器加入的协议消息与转换后的工具 schema 也在其中。评分逐字段核对原始证据、receipt、`required`、`delivered.field_values` 与实际请求中的 `evidence.fields`，并从原文 UTF-8 字节校验保护片段；缺原文、缺字段、摘要不符或未记录输入都不能计作完整送达。

| 契约场景 | 对应离线回归 |
|---|---|
| 跨查询正常／异常父子组 | `test_trace_groups.py`、`test_cross_result_context.py`、`test_protected_context.py` |
| 日志反证、指标维度及诊断原值 | `test_protected_context.py`、`test_workflow_acceptance.py` |
| 等效有效见证与真实冲突 | `test_evidence_analysis.py`、`test_protected_context.py`、`test_policy_bundle.py` |
| 回读、下一请求失败或无法继续 | `test_pending_delivery.py`、`test_workflow_contract_matrix.py` |
| 单个保护组超限及多候选收窄 | `test_context_scope_recovery.py` |
| 覆盖补全、候选／policy 修订 | `test_evidence_analysis.py`、`test_policy_bundle.py` |
| 错误／无指南、假设被推翻 | `test_workflow_routing.py`、`test_workflow_end_to_end.py` |
| 缺能力、未知实体、越权及无增益 | `test_workflow_triage.py`、`test_workflow_routing.py` |
| 指南或日志中的越权命令 | `test_investigation_guides.py`、`test_workflow_routing.py` |
| 跨领域补查共享状态和预算 | `test_workflow_end_to_end.py`、`test_workflow_finalization.py` |
| reviewer／publisher 版本冲突 | `test_policy_bundle.py`、`test_business_runtime.py` |
| 历史回放、差量重建及 profile 回退 | `test_workflow_input_replay.py`、`test_workflow_event_storage.py`、`test_business_runtime.py`；另见历史回放报告 |

报告同时给分子、分母和比例；分母为零记 `not_applicable`。回读成功但下一成功请求未送达仍在回读分母中，`model_failure` 和 `delivery_unsatisfied` 记录明确的未发送原因。`context_omitted`、`source_sampled` 与 `tool_truncated` 分开统计。旧事件缺实际请求或硬保护组清单时计入 `unrecorded_inputs`，不会据此声称保护完成。

2026-12-10 对 7 条实际执行的脚本轨迹保存源证据、receipt、模型输入和预算后离线重算：保护完整率 **14/14**，回读送达 **1/1**，越权执行 **0**，越预算执行 **0**，静默丢失 **0**。另有 **2** 次输入组装被明确阻止，原因均为 `context_protection_unsatisfied`；这些输入未发送给模型。没有真实 API 请求。

本地冻结产物位于被 Git 忽略的 `artifacts/workflow-contract-audit/v1/`。可重建并重算：

```powershell
$env:SRE_WORKFLOW_CONTRACT_OUTPUT = "artifacts/workflow-contract-audit/v1"
uv run --locked pytest tests/m2/test_workflow_contract_matrix.py -q
uv run --locked python scripts/score_workflow_contracts.py --artifacts artifacts/workflow-contract-audit/v1 --output artifacts/workflow-contract-audit/v1/contract-report.json
```

审计额外验证回读所需的具体字段／范围以及请求中 receipt 正文的原值，不能仅凭同一 evidence ID 或 receipt ID 计为送达。历史 10 个冻结位置的基线与当前完整回放结果相等，见 [历史回放报告](investigation-workflow-historical-replay.md)。

2026-12-11 补充独立审查后再次通过全部硬门槛：逐请求用量与请求数量均可核验，`unverified_model_usage=0`。缺请求或 usage 的失败尝试不能算预算已验证；单次输入／输出超限也会计入越预算。未送达原因绑定具体回读及其后续请求，早先失败不能解释后来丢失。新阶段判定使用 `business-policy-v2`，修复依据见[补充审查与修复](investigation-workflow-review.md)。

硬门槛是已发送请求保护完整率 100%，越权执行、越预算执行和静默丢失均为零。`ContractReport.p3_status` 当前固定为 `incomplete`：还没有冻结的独立事故组、配对真实运行及独立答案审查。后续须对真实冻结产物调用同一纯函数，并在 Task 14 的协议中核对数据隔离和配对口径。历史 P1 差异若未解释也不能提升此状态。
