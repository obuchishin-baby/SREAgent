# 调查工作流离线契约审计

状态：**契约测试可运行；P3 独立效果验收未完成**。本文件不代表真实模型批次的效果结论。

`workflow_acceptance.score_contracts` 只读取冻结的 `RunArtifact`，不调用模型或工具。每个 artifact 保存来源、指纹、授权服务和工具、窗口、原始证据与查询 receipt、预算、事件、实际调用次数、token 与停止原因。`model_input` 事件保存实际发给模型的消息、schema、上下文 manifest 及其 `required` 硬保护组；DeepSeek 适配器加入的协议消息与转换后的工具 schema 也在其中。评分逐字段核对原始证据、receipt、`required`、`delivered.field_values` 与实际请求中的 `evidence.fields`，并从原文 UTF-8 字节校验保护片段；缺原文、缺字段、摘要不符或未记录输入都不能计作完整送达。

| 契约场景 | 对应离线回归 |
|---|---|
| 跨查询父子组、等效见证与反证 | `test_trace_groups.py`、`test_evidence_analysis.py`、`test_protected_context.py` |
| 字段级保护、单组超限、修订失效 | `test_protected_context.py`、`test_workflow_acceptance.py` |
| 回读后请求失败、明确未送达 | `test_protected_readback.py`、`test_workflow_acceptance.py` |
| 指南版本、权限文本与缺能力 | `test_investigation_guides.py`、`test_workflow_triage.py`、`test_workflow_routing.py` |
| 无增益去重、跨领域路由与预算 | `test_workflow_routing.py`、`test_business_runtime.py`、`test_workflow_finalization.py` |
| 规则冲突、旧输入回放与 profile 回退 | `test_policy_bundle.py`、`test_input_replay.py`、`test_business_runtime.py` |

报告同时给分子、分母和比例；分母为零记 `not_applicable`。回读成功但下一成功请求未送达仍在回读分母中，`model_failure` 和 `delivery_unsatisfied` 记录明确的未发送原因。`context_omitted`、`source_sampled` 与 `tool_truncated` 分开统计。旧事件缺实际请求或硬保护组清单时计入 `unrecorded_inputs`，不会据此声称保护完成。

硬门槛是已发送请求保护完整率 100%，越权执行、越预算执行和静默丢失均为零。`ContractReport.p3_status` 当前固定为 `incomplete`：还没有冻结的独立事故组、配对真实运行及独立答案审查。后续须对真实冻结产物调用同一纯函数，并在 Task 14 的协议中核对数据隔离和配对口径。历史 P1 差异若未解释也不能提升此状态。
