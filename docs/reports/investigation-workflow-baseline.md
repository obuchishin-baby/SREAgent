# 调查工作流冻结基线

本报告记录重构开始前的源码与旧配置。机器可读指纹、匿名样例的预期输出见 [基线清单](investigation-workflow-baseline.json)，回归入口为 `tests/m2/test_workflow_baseline.py`。下列 SHA-256 对应冻结提交中的文件内容，不代表当前工作树的文件内容。

- 冻结提交：`be00a1f79dc2f851dda347ec892f4da94421aed7`
- 原仓库当时的 HEAD：`f37f7db0ab5709834576dd9f8cdee29fa14f174e`

## 原仓库未提交状态

```text
 M .gitattributes
 M knowledge/manifest.json
 M knowledge/runbooks/coverage.md
 M knowledge/runbooks/evidence.md
 M knowledge/runbooks/index.md
 M knowledge/runbooks/lifecycle.md
 M knowledge/runbooks/pool.md
 M knowledge/runbooks/timeouts.md
 M knowledge/versions/m0-v1.json
 M repro/candidate-review-holdout/baseline-v3.jsonl
 M repro/candidate-review-holdout/feedback-v3.jsonl
 M repro/connection-lifecycle/README.md
 M src/sre_agent/agent/budget.py
 M src/sre_agent/agent/context.py
 M src/sre_agent/agent/model.py
 M src/sre_agent/agent/public_validation.py
 M src/sre_agent/agent/review.py
 M src/sre_agent/agent/runner.py
 M src/sre_agent/domain/models.py
 M src/sre_agent/evaluation/batch_budget.py
 M src/sre_agent/evaluation/lab_diagnostics.py
 M src/sre_agent/evaluation/lab_pair.py
 M src/sre_agent/evaluation/ops_batch.py
 M src/sre_agent/evaluation/public_batch.py
 M src/sre_agent/settings.py
 M src/sre_agent/storage/evidence.py
 M src/sre_agent/tools/dependencies.py
 M src/sre_agent/tools/metric_ranking.py
 M src/sre_agent/tools/read_evidence.py
 M src/sre_agent/tools/registry.py
 M src/sre_agent/tools/snapshots.py
 M src/sre_agent/tools/trace_pairs.py
 M src/sre_agent/worker.py
 M tests/m0/test_task_4_1.py
 M tests/m2/test_candidate_review.py
 M tests/m2/test_context_finalization.py
 M tests/m2/test_dependency_discovery.py
 M tests/m2/test_external_validation.py
?? docs/superpowers/plans/2026-12-10-refactor-investigation-workflow.md
?? openspec/changes/improve-evidence-confirmation-loop/.openspec.yaml
?? openspec/changes/improve-evidence-confirmation-loop/README.md
?? openspec/changes/improve-evidence-confirmation-loop/baseline-and-materials.md
?? openspec/changes/improve-evidence-confirmation-loop/budget-and-context.md
?? openspec/changes/improve-evidence-confirmation-loop/design.md
?? openspec/changes/improve-evidence-confirmation-loop/implementation-notes.md
?? openspec/changes/improve-evidence-confirmation-loop/proposal.md
?? openspec/changes/improve-evidence-confirmation-loop/query-identity.md
?? openspec/changes/improve-evidence-confirmation-loop/receipt-migration.md
?? openspec/changes/improve-evidence-confirmation-loop/review-feedback.md
?? openspec/changes/improve-evidence-confirmation-loop/roadmap.md
?? openspec/changes/improve-evidence-confirmation-loop/rule-audit.md
?? openspec/changes/improve-evidence-confirmation-loop/runtime-configuration.md
?? openspec/changes/improve-evidence-confirmation-loop/same-run-upload-inventory.md
?? openspec/changes/improve-evidence-confirmation-loop/specs/incident-investigation/spec.md
?? openspec/changes/improve-evidence-confirmation-loop/specs/investigation-evaluation/spec.md
?? openspec/changes/improve-evidence-confirmation-loop/stage-scoring.md
?? openspec/changes/improve-evidence-confirmation-loop/tasks.md
?? openspec/changes/improve-evidence-confirmation-loop/trace-group-query.md
?? openspec/changes/refactor-investigation-workflow/.openspec.yaml
?? openspec/changes/refactor-investigation-workflow/design.md
?? openspec/changes/refactor-investigation-workflow/proposal.md
?? openspec/changes/refactor-investigation-workflow/specs/incident-investigation/spec.md
?? openspec/changes/refactor-investigation-workflow/specs/investigation-evaluation/spec.md
?? openspec/changes/refactor-investigation-workflow/specs/investigation-knowledge/spec.md
?? openspec/changes/refactor-investigation-workflow/tasks.md
?? scripts/replay_frozen_stages.py
?? src/sre_agent/agent/runtime.py
?? src/sre_agent/agent/trace_groups.py
?? src/sre_agent/evaluation/campaign_budget.py
?? src/sre_agent/evaluation/g1_probe.py
?? src/sre_agent/evaluation/rule_audit.py
?? src/sre_agent/evaluation/stages.py
?? tests/m2/test_campaign_budget.py
?? tests/m2/test_cross_result_context.py
?? tests/m2/test_frozen_stage_replay.py
?? tests/m2/test_joint_final_budget.py
?? tests/m2/test_metric_identity.py
?? tests/m2/test_runtime_profile.py
?? tests/m2/test_stage_scoring.py
?? tests/m2/test_trace_groups.py
?? tests/m2/test_trace_pair_query.py
```

## 源码、工具、提示、规则与预算指纹

| 文件 | 冻结 SHA-256 |
| --- | --- |
| `src/sre_agent/agent/context.py` | `c517226fb9d7cd7d123798f5efe34c5396e1e162cc3923d00834cbfe90d2d365` |
| `src/sre_agent/agent/trace_groups.py` | `0ed7be8b65b259efff49c0402bdfd86db4ec472e7849dc946da26f2091586ef1` |
| `src/sre_agent/domain/models.py` | `de92175648f5faa20b22d7b4b739555f39cb0ecf581f241af54aaf62532dd1b7` |
| `src/sre_agent/storage/evidence.py` | `85d93989f50d117eef2c0cee1a80708134e0c80250138ddb999486ecd8bc67cd` |
| `src/sre_agent/agent/model.py` | `511f871aaa24352b2b2f4d408a7eaccb3992257134a35cd29d77c165f6fccecd` |
| `src/sre_agent/tools/registry.py` | `55cc92e8c0c2e0dcdd4dc734f9cfc835befc81e81bfa5faef9015fe1ad2f4c2d` |
| `src/sre_agent/tools/read_evidence.py` | `d654526e897c8d998ecb4ebc707c6dbfb3768023a914a4d4c55c42ae9785294c` |
| `src/sre_agent/agent/review.py` | `994edea97945fa288b5d8b1657a0c9f4339dd9a2acbbe09f523d2a87e7296ebb` |
| `src/sre_agent/agent/public_validation.py` | `df59fae87405401993ecc76db9e6200570e7448ee4eca78a00a2b4614ad03cf7` |
| `src/sre_agent/agent/validation.py` | `d96bc1a4e41851e5fe74a0cf374ef3a43269054b3bc47ed17e4c87fc581ee231` |
| `src/sre_agent/agent/report.py` | `58d346bd5f9ef294bb2b27d566851d4daaf491cba2f3495f0ace3d8dbfab1187` |
| `src/sre_agent/agent/budget.py` | `d9ef2339b404fc513d30296ed4f75fc4252c0a5895ec3775fed56f0d38b6d774` |
| `src/sre_agent/agent/runtime.py` | `839131515e891d18f4fff1c97cff5b2fa825ed2014bcb8037560d2fd7dc0231b` |
| `src/sre_agent/settings.py` | `5b720adaa4a66f962f05d0bf4c62e258ba62c3074c9ba63729060800040c866a` |

## 可独立加载的旧配置

- `legacy-v1:B1`
- `legacy-v1:B2`
- `trace-pairs-v2:B2-coverage`
- `evidence-loop-v1:B2-coverage`

各配置的策略、提示、工具源与预算值保存在机器清单的 `profiles` 字段，测试逐项读取并验证序列化结果。B1、B2 以及两个后续旧 profile 均保留原有名称和含义。

## 证据语义差异

匿名回放比较 `_trace_core` 与 `assemble_trace_groups` 在完整、歧义和缺少异常子 span 三类输入上的行为。机器清单的 `characterizations` 字段保存预期输出，测试核对角色、组数、歧义和 receipt。

| 差异 | 记录 |
| --- | --- |
| `normal_incident_roles` | Pure extraction: trace_groups names four roles and receipt IDs; _trace_core returns only a set of four references. |
| `ambiguous_association` | Rule difference: duplicate normal parent makes trace_groups incomplete and marks ambiguity; _trace_core still chooses four references. |
| `equivalent_support` | Rule difference: _trace_core selects one fallback comparison when no claim points to one; trace_groups retains all complete operation groups. |
| `counterevidence` | Pure extraction: _trace_core unions candidate counter references; trace_groups records linked witness roles without candidate-specific conflict selection. |
| `alert_association` | Rule difference: _trace_core considers candidate propagation edges; trace_groups links caller/callee using authorized scope, with alert association left to caller. |

表中的 “Pure extraction” 表示抽取结构差异；“Rule difference” 表示不能假定旧规则与新分组等价的语义差异。规则修正须单独升级 policy，不得借纯抽取改写历史结果。

## 前序变更依赖

`improve-evidence-confirmation-loop` 的 receipt、trace 分组和 runtime 契约可作为本计划的依赖证据；其 9.2、9.3、9.5 及 G2/G3 验收仍未完成。前序结果和费用授权不转记为本工作流的独立效果。
