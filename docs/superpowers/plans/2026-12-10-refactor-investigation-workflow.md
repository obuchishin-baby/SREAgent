# 业务调查工作流重构 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在保留旧运行路径的前提下，建立可验证的证据分析与送达契约，并用同一个 Agent 支持通用初查、专项指南和跨领域补查。

**Architecture:** 账本保存已授权取得的事实及查询证明，Analyzer 产生带版本的证据关系和保护要求，ContextBuilder 只装配输入与记录实际送达。新 `business-investigation-v1` 配置串联指南、调度、复核和发布；旧 B1/B2 路径保持独立。效果验收使用冻结的离线契约和独立事故组。

**Tech Stack:** Python 3.12+、Pydantic 2、pytest 9、PostgreSQL 16、现有 FastAPI/worker；离线测试使用 `uv run --locked pytest`。

**Spec:** [设计](../../../openspec/changes/refactor-investigation-workflow/design.md)、[实施任务](../../../openspec/changes/refactor-investigation-workflow/tasks.md)、[三份能力规格](../../../openspec/changes/refactor-investigation-workflow/specs/)。

## Global Constraints

- P0–P2 可以离线推进；P3 真实模型批次须另行冻结运行位置、重复数、费用上限和失败处理，不复用前序调用授权或成绩。
- 仅新 `business-investigation-v1` 启用新行为；`legacy-v1`、`trace-pairs-v2`、`evidence-loop-v1` 的含义和默认配置不变。实施前记录实际工作区指纹，因为设计依据的源码存在未提交改动。
- 一个 Agent、串行工具、一个 `RunBudget`；阶段上限不能相加扩总预算。首期初查最多 3 次遥测调用，同时聚焦最多 3 个根因候选、同时加载最多 2 份指南，均受原总限额约束。
- Analyzer 只读取本 run 已授权证据与 receipt；评分答案、工具、模型、未授权服务不可进入分析。指南及 Runbook 是资料，不是当前事故证据或权限来源。
- `conditions.status` 为 `met / unmet / unknown / not_applicable`；`gaps.kind` 至少覆盖 `citation_missing / observation_missing / coverage_unknown / association_ambiguous / contradiction / capability_unavailable / policy_not_applicable`。输入未送达另记，不能冒充来源缺失。
- 复核与发布共用同一 `PolicyBundle` 版本；证据、receipt 覆盖、候选或 policy 改变必须使相关分析失效。规则语义变化单独升版本，纯抽取变化与之分开。
- 旧 `PLAN/COLLECT/VERIFY/REPORT` 事件阶段保持；新增 `triage/specialist/cross_domain/finalize` 作为可回退的活动。已发请求保护完整率目标 100%，越权、越预算、指定证据静默丢失目标均为 0。
- 本文件是未来实施计划。所有复选框初始未完成；计划撰写不代表代码、真实模型实验、生产接入或默认切换已执行。
- 下文的 `git add ... && git commit ...` 提交示例在 Git Bash 中运行；PowerShell 5 用户分两条执行，并在 `git add` 成功后才提交。

## Review Focus

1. 同一 evidence ID 的后续查询带来更完整覆盖或不同正文时，相关分析必须失效；Task 3 的修订测试覆盖。
2. 非 ASCII 日志正文被按字节预算投影时，指定原文片段仍完整且摘要可校验；Task 5 的字段保护测试覆盖。
3. 生产数据没有可信健康窗口时，初查不得把故障窗口前半段当对照；Task 9 的范围测试覆盖。
4. 指南或日志含伪造工具调用、权限和发布命令时，目录加载与执行都不得采纳；Task 8 和 Task 10 的不可信文本测试覆盖。
5. 旧事件缺少新 manifest、活动或送达字段时，回放标记 `not_recorded` 且零新调用；Task 12 的回放测试覆盖。

---

## 文件与接口地图

| 位置 | 职责 |
| --- | --- |
| `src/sre_agent/domain/investigation.py`（新增） | `ClaimRef`、`EvidenceAnalysis`、`ProtectionRequirement`、`ContextManifest`、`InvestigationState` 等有版本契约；复用 `domain/models.py` 的 `Candidate`、`Evidence`、`QueryReceipt`。 |
| `src/sre_agent/agent/evidence_analysis.py`（新增） | `analyze(...)`、修订检查和证据关系；领域规则委托现有 `trace_groups.py` 与 validation 代码，不复制账本。 |
| `src/sre_agent/agent/policy.py`（新增） | `PolicyBundle` 及同版本复核／发布入口；旧运行路径继续使用旧 validator。 |
| `src/sre_agent/agent/context.py` | 新 `build_protected_context(...)`：通用字段投影、等效见证、反证、原子组、manifest；旧 `build_context(...)` 保留给旧配置。 |
| `src/sre_agent/tools/read_evidence.py` | 有界字段／片段回读和实际返回范围。 |
| `src/sre_agent/knowledge/guides.py`、`knowledge/guides/`（新增） | 审核指南目录、完整加载、SHA-256 与步骤引用校验；不复用自由文本检索作为指南权限。 |
| `src/sre_agent/agent/workflow.py`（新增） | 活动选择、缺口优先检查、语义去重、无增益停止；输出建议而不直接执行工具。 |
| `src/sre_agent/agent/runner.py`、`runtime.py`、`strategies.py` | 新 profile 的循环与状态；旧分支保留；统一预算和事件。 |
| `src/sre_agent/agent/report.py`、`domain/models.py` | 新报告的 observations / investigation_limits 和同版发布校验；旧报告可读。 |
| `src/sre_agent/storage/runs.py`、`worker.py`、`evaluation/public_batch.py` | 事件／输入重建及 worker、评测共用运行构建。 |
| `src/sre_agent/evaluation/workflow_acceptance.py`（新增） | 契约门槛、独立事故组与配对统计；不参与运行时诊断。 |

接口约定：新增类型使用 Pydantic `Contract`；`scope` 暂复用 `RunContext`，`ClaimRef` 包装原 `Candidate` 与稳定 ID/修订号。后续任务只能消费前序任务定义的接口；若实施时需改名，同一提交同步调用方、测试与本文。新接口返回 `ContextPackage | ContextBlocked`，旧 `build_context` 返回值不改。测试可复用 `tests/m2/test_trace_groups.py::split_results`、`test_runtime_profile.py::external_runtime` 和 `test_evidence_followup.py::trace_case`；新增匿名用例写在本任务的测试文件，不能读取评分标签。

## P0：冻结现状和契约

### Task 1: 冻结基线并建立差异回放

**Files:** Create `tests/m2/test_workflow_baseline.py`, `docs/reports/investigation-workflow-baseline.md`; read `src/sre_agent/agent/context.py`, `trace_groups.py`, `review.py`, `public_validation.py`, `validation.py`, `report.py`.

**Interfaces:** Consumes: 现有 `assemble_trace_groups(...)`、`build_context(...)`、`review_external_candidate(...)` 和 validator。Produces: 固定匿名输入、期望输出及源码/规则/预算指纹，供 Task 2–12 回放。

- [ ] **Step 1: 写失败的基线差异测试。** 在 `test_workflow_baseline.py` 用 `split_results()` 同时运行 `_trace_core` 与 `assemble_trace_groups`，断言正常/异常角色、歧义、等效支持、反证、告警关联分别被记录；断言 B1/B2 和三个旧 profile 的配置指纹可独立加载。测试失败条件是缺少指纹或差异记录，不把既有差异硬改为相等。
- [ ] **Step 2: 确认红灯。** 运行 `uv run --locked pytest tests/m2/test_workflow_baseline.py -q`；预期因冻结清单缺失失败。
- [ ] **Step 3: 记录基线。** 在报告中写入 `git status --short`、`git rev-parse HEAD`、源码/提示/工具/规则/预算 SHA-256、前序 `improve-evidence-confirmation-loop` 的依赖与未完成验收；将匿名回放输入与预期差异放进测试，分开“纯抽取”与“规则修正”。
- [ ] **Step 4: 确认绿灯。** 运行上一步 pytest 和现有 `tests/m2/test_trace_groups.py tests/m2/test_runtime_profile.py`；预期全部通过，报告指纹与当前待实施基线一致。
- [ ] **Step 5: 提交。** `git add tests/m2/test_workflow_baseline.py docs/reports/investigation-workflow-baseline.md && git commit -m "test: freeze investigation workflow baseline"`。

### Task 2: 定义有版本的声明、分析和状态类型

**Files:** Create `src/sre_agent/domain/investigation.py`, `tests/m2/test_investigation_contracts.py`.

**Interfaces:** Produces: `ClaimRef(claim_id: str, revision: int, candidate: Candidate)`；`AnalysisRevision(evidence_revision: str, claim_revision: str, policy_version: str)`；`EvidenceAnalysis(revision, claims, groups, requirements, completeness)`；`ProtectionRequirement(evidence_id, required_fields, receipt_refs, atomic_group_id, content_digest)`；`InvestigationState(scope, activity, active_claims, deferred_claims, guide_progress, checks, analysis_ref, pending_deliveries, budget_ref)`；`ContextManifest` 的 delivered/omitted 与版本字段；`CapabilityCatalog` 的可信能力、工具绑定、版本、实体/窗口限制；`GuideSpec` 的版本、适用范围、能力、完整步骤、分支、停止条件及 SHA-256。枚举值按 Global Constraints。

- [ ] **Step 1: 写类型验证测试。** 测试 `ClaimRef` 同一 ID 可递增修订，`AnalysisRevision` 三项缺一拒绝，`InvestigationState.activity` 只接受四个值，`ProtectionRequirement` 必须有具体字段或原文范围及摘要；序列化再读取保持值相同。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_investigation_contracts.py -q`；预期导入新类型失败。
- [ ] **Step 3: 实现类型。** 使用现有 `Contract`、`Candidate`、`QueryReceipt`，不复制原始证据正文；`conditions.status` 和 `gaps.kind` 定义为字面量或枚举，保留 `analysis_complete`、`unexamined_scope`、`limit_reason`。
- [ ] **Step 4: 确认绿灯。** 运行该文件；预期通过。
- [ ] **Step 5: 提交。** `git add src/sre_agent/domain/investigation.py tests/m2/test_investigation_contracts.py && git commit -m "feat: define versioned investigation contracts"`。

## P1：证据分析、保护和送达

### Task 3: 提取可失效的证据分析

**Files:** Create `src/sre_agent/agent/evidence_analysis.py`, `tests/m2/test_evidence_analysis.py`; modify `src/sre_agent/agent/trace_groups.py` only for pure extraction or separately versioned rule fixes.

**Interfaces:** Consumes: Task 2 types、`EvidenceLedger.read/all_receipts`、现有 `assemble_trace_groups`。Produces: `analyze(scope: RunContext, claims: tuple[ClaimRef, ...], ledger: EvidenceLedger, *, policy_version: str) -> EvidenceAnalysis` 和 `analysis_is_current(analysis: EvidenceAnalysis, *, evidence_revision: str, claim_revision: str, policy_version: str) -> bool`。Task 4 的 bundle 传入其 `version`；分析层按该版本选择现有条件规则，未知版本拒绝。

- [ ] **Step 1: 写分析测试。** 使用 `split_results()` 验证跨查询正常/异常父子组的四种角色与 receipt、必要字段、等效见证；打乱顺序结果不变。补测已得反证仍出现、单个 trace 关联歧义为 `association_ambiguous`、缺记录为 `unknown`、分析上限达到时 `analysis_complete=False`。模拟同 ID 新 receipt 补足覆盖或正文改变，断言旧 revision 不再 current。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_evidence_analysis.py -q`；预期缺少 `analyze`。
- [ ] **Step 3: 实现接口。** 仅扫描本 run 账本与 receipt，按 `(evidence_revision, claim_revision, policy_version)` 生成结果；数据库条件复用现有校验含义，未覆盖机制返回 `policy_not_applicable`。不得导入评分器、ToolRegistry 或模型。对同一 ID 的内容冲突及覆盖变化纳入修订指纹。
- [ ] **Step 4: 确认绿灯。** 运行本测试及 `tests/m2/test_trace_groups.py tests/m2/test_external_validation.py`；预期全部通过；旧路径回放差异仅为 Task 1 已登记项。
- [ ] **Step 5: 提交。** `git add src/sre_agent/agent/evidence_analysis.py src/sre_agent/agent/trace_groups.py tests/m2/test_evidence_analysis.py && git commit -m "feat: analyze acquired evidence by claim"`。

### Task 4: 统一新路径的复核与发布规则

**Files:** Create `src/sre_agent/agent/policy.py`, `tests/m2/test_policy_bundle.py`; modify `src/sre_agent/agent/review.py`, `report.py`, `runtime.py`.

**Interfaces:** Produces: `build_policy_bundle(version: str) -> PolicyBundle` 和 `review_with_policy(context: RunContext, claim: ClaimRef, analysis: EvidenceAnalysis, policy: PolicyBundle) -> dict`。`PolicyBundle` 固定 `version`、适用范围、条件选择器和 `validator`；新 profile 的 `ReportPublisher` 从相同 bundle 重验最终候选、原始引用、所有适用反证。Task 3 的 `analyze` 消费其版本。

- [ ] **Step 1: 写版本一致性测试。** 新 profile reviewer 与 publisher 版本不同则 `build_runtime` 抛 `ValueError`；同一账本有利见证之外的适用冲突使最终 `supported` 失败；候选变更后旧分析拒绝复用；旧 `evidence-loop-v1` 的 v2 review/v3 publish 历史路径保持可回放，不追溯改写。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_policy_bundle.py -q`；预期新 bundle 不存在。
- [ ] **Step 3: 实现共享规则。** 把新 profile 的规则适用性、条件和版本放进同一个 `PolicyBundle`；复核负责可操作反馈，发布以最新账本重验。确需改变旧语义时只在新 policy 版本生效并记录差异。
- [ ] **Step 4: 确认绿灯。** 运行本测试、`tests/m2/test_candidate_review.py tests/m2/test_external_validation.py tests/m2/test_runtime_profile.py`；预期全部通过。
- [ ] **Step 5: 提交。** `git add src/sre_agent/agent/policy.py src/sre_agent/agent/review.py src/sre_agent/agent/report.py src/sre_agent/agent/runtime.py tests/m2/test_policy_bundle.py && git commit -m "feat: share policy across review and publication"`。

### Task 5: 保护字段级证据并返回实际送达 manifest

**Files:** Modify `src/sre_agent/agent/context.py`; create `tests/m2/test_protected_context.py`.

**Interfaces:** Consumes: `EvidenceAnalysis`、`ProtectionRequirement`、`InvestigationState`。Produces: `build_protected_context(state: InvestigationState, analysis: EvidenceAnalysis, evidence_reader: EvidenceLedger, delivery_plan: tuple[ProtectionRequirement, ...], *, schemas: list[dict], limit: int) -> ContextPackage | ContextBlocked`；`ContextPackage.messages/manifest/estimated_usage`，`ContextBlocked.reason/unsatisfied_requirements/suggested_scope`。

- [ ] **Step 1: 写保护测试。** 跨查询组、日志反证原文、非 ASCII 片段、指标维度、诊断字段和 receipt 必须在真实序列化消息中保留原值和摘要；等效支持选一完整组，所有适用反证保留。单组超限返回 `ContextBlocked`，不拆组、不越 `limit`；省略原因与来源采样、工具截断分别记录。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_protected_context.py -q`；预期新函数不存在。
- [ ] **Step 3: 实现新入口。** 上下文只按分析产物投影、去重与装配；先删非必要正文，再选较小等效见证，再返回 blocked。新入口不调用 `_trace_core`，旧 `build_context` 为历史 profile 保留。
- [ ] **Step 4: 确认绿灯。** 运行本测试、`tests/m2/test_cross_result_context.py tests/m2/test_context_finalization.py`；预期全部通过。检查 manifest 的 delivered 字段值，而非只检查 ID。
- [ ] **Step 5: 提交。** `git add src/sre_agent/agent/context.py tests/m2/test_protected_context.py && git commit -m "feat: protect evidence fields in model context"`。

### Task 6: 有界回读与下一成功请求送达

**Files:** Modify `src/sre_agent/tools/read_evidence.py`, `src/sre_agent/agent/runner.py`; create `tests/m2/test_pending_delivery.py`.

**Interfaces:** Consumes: Task 5 `build_protected_context`、Task 2 `InvestigationState.pending_deliveries`。Produces: `EvidenceQuery(evidence_id, field_paths=(), text_range=None, max_bytes=None)`，回读 `ToolResult` 明示实际范围与剩余定位；Runner 仅在模型请求成功提交后确认相应 manifest delivered。

- [ ] **Step 1: 写送达测试。** 指定同一 ID 的新字段回读计为进展；下一请求失败时 pending 保留，下一成功请求含原文后清除；已无预算时记 `delivery_unsatisfied`。大正文有界读取不声称返回全文；越权 ID 仍被拒绝。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_pending_delivery.py -q`；预期新字段或 pending 行为缺失。
- [ ] **Step 3: 实现回读与提交事务。** 在读取时验证字段路径、片段边界和字节上限；在 Runner 的请求成功边界提交送达状态，失败回滚；不凭 evidence ID 相同认定无增益。
- [ ] **Step 4: 确认绿灯。** 运行本测试、`tests/m2/test_evidence_followup.py`；预期全部通过。
- [ ] **Step 5: 提交。** `git add src/sre_agent/tools/read_evidence.py src/sre_agent/agent/runner.py tests/m2/test_pending_delivery.py && git commit -m "feat: verify bounded evidence reread delivery"`。

### Task 7: 保存实际输入与历史回放

**Files:** Modify `src/sre_agent/agent/runner.py`, `src/sre_agent/storage/runs.py`, `src/sre_agent/worker.py`; create `tests/m2/test_workflow_input_replay.py`.

**Interfaces:** Consumes: `ContextPackage.messages/manifest`。Produces: 有版本的模型输入事件，含 `request_id`、`payload_digest`、`analysis_revision`、`estimator_version`、实际 provider usage，以及上下文省略/工具截断/来源采样各自字段；`rebuild_model_input(events, evidence, request_id) -> tuple[list[dict], list[dict], ContextManifest]`。

- [ ] **Step 1: 写重建测试。** 从持久化事件和账本重建消息与 schema，断言 digest、指定日志原值和送达范围相等；provider usage 与估算值分开；旧事件无该信息时返回 `not_recorded` 而不补造。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_workflow_input_replay.py -q`；预期重建入口不存在。
- [ ] **Step 3: 实现增量事件。** 尽量保存引用与差量，保留精确重建所需正文或不可变引用；保持 `runs / run_events / run_evidence` 向后兼容，不在回放发模型或工具请求。
- [ ] **Step 4: 确认绿灯。** 运行本测试、`tests/m0/test_worker_runtime.py tests/m2/test_runtime_profile.py`；预期全部通过。执行 Task 1 历史候选/账本回放，解释每项差异后才进入 P2。
- [ ] **Step 5: 提交。** `git add src/sre_agent/agent/runner.py src/sre_agent/storage/runs.py src/sre_agent/worker.py tests/m2/test_workflow_input_replay.py && git commit -m "feat: persist reconstructable model inputs"`。

## P2：指南与单 Agent 调查工作流

### Task 8: 审核指南目录与完整加载

**Files:** Create `src/sre_agent/knowledge/guides.py`, `knowledge/guides/manifest.json`, `knowledge/guides/database-latency.md`, `knowledge/guides/dependency-propagation.md`, `tests/m2/test_investigation_guides.py`; modify `src/sre_agent/tools/registry.py`.

**Interfaces:** Consumes: Task 2 的 `GuideSpec` 和 `CapabilityCatalog`。Produces: `GuideCatalog.match(scope: RunContext, capabilities: CapabilityCatalog) -> tuple[GuideSpec, ...]`、`GuideCatalog.load(guide_id: str, version: str) -> GuideSpec`；受控 `load_investigation_guide` 工具。`guide_mode` 独立于 `knowledge_mode`。

- [ ] **Step 1: 写目录测试。** 测试先匹配元数据再读完整正文；无匹配、不适用版本、缺必需能力、缺可选能力、摘要错误、步骤引用失效、正文超限分别给明确状态；普通 `search_runbooks` 片段和含伪造权限命令的文本不能成为指南或注册工具。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_investigation_guides.py -q`；预期目录不存在。
- [ ] **Step 3: 实现并整理两类指南。** 从已有审核 Runbook 提取数据库延迟/连接池与依赖传播流程，固定来源、正文摘要和适用范围；加载失败显式返回。指南只建议检查目的，Runner 仍校验实际动作。
- [ ] **Step 4: 确认绿灯。** 运行本测试、`tests/m1/test_m2_corpus.py`；预期全部通过，知识检索旧契约不变。
- [ ] **Step 5: 提交。** `git add src/sre_agent/knowledge/guides.py src/sre_agent/tools/registry.py knowledge/guides tests/m2/test_investigation_guides.py && git commit -m "feat: load reviewed investigation guides"`。

### Task 9: 状态、可信能力与有界初查

**Files:** Create `src/sre_agent/agent/workflow.py`, `tests/m2/test_workflow_triage.py`; modify `src/sre_agent/agent/runtime.py`, `src/sre_agent/tools/registry.py`.

**Interfaces:** Consumes: `InvestigationState`、`GuideCatalog`、现有 `ToolRegistry`。Produces: `CapabilityCatalog.from_runtime(context: RunContext, tools: ToolRegistry, reader) -> CapabilityCatalog` 和 `choose_triage_checks(state: InvestigationState, capabilities: CapabilityCatalog, *, max_telemetry_calls: int = 3) -> tuple[ToolAction, ...]`；每个能力记录数据源/工具版本、字段、实体/窗口和限制。

- [ ] **Step 1: 写初查测试。** 延迟告警只在授权实体和可信能力内选择最多 3 次定向遥测；缺变更工具直接记 `capability_unavailable`，不通过失败调用探测。生产健康窗口无可信依据时不使用中点基线；候选/指南上限分别为 3/2，必要传播边与候选共同保留或暂缓。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_workflow_triage.py -q`；预期能力目录或初查函数不存在。
- [ ] **Step 3: 实现状态入口。** 能力由可信运行构建而非模型文本生成；保留旧 phase，在新 state 中记录 `activity`、active/deferred claims、checks 和 guide_progress。已知缺失能力只记缺口。
- [ ] **Step 4: 确认绿灯。** 运行本测试、`tests/m2/test_dependency_discovery.py`；预期全部通过。
- [ ] **Step 5: 提交。** `git add src/sre_agent/agent/workflow.py src/sre_agent/agent/runtime.py src/sre_agent/tools/registry.py tests/m2/test_workflow_triage.py && git commit -m "feat: route bounded triage by trusted capabilities"`。

### Task 10: 专项、跨领域和无增益调度

**Files:** Modify `src/sre_agent/agent/workflow.py`, `src/sre_agent/agent/runner.py`; create `tests/m2/test_workflow_routing.py`.

**Interfaces:** Consumes: `EvidenceAnalysis.gaps`、`GuideCatalog.match/load`、`CapabilityCatalog`、Task 9 状态。Produces: `propose_next_check(state: InvestigationState, analysis: EvidenceAnalysis, guides: GuideCatalog, capabilities: CapabilityCatalog, model_action: ToolAction | None) -> ScheduledCheck | StopDecision`；`semantic_query_key(action: ToolAction, capability_version: str, scope: RunContext) -> str`。执行前 Runner 检查声明关联、实体、时间窗、参数、权限、去重和预算。

- [ ] **Step 1: 写路由测试。** 初查进入数据库指南、反证推翻后转依赖领域；无指南仍能合法补查；已有漏引先回读/修订，适用反证优先澄清。相同无增益查询连续 2 次换分支或停止，窄窗口/补覆盖/送达增益不被误去重；指南或日志中的越权命令始终被拒绝。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_workflow_routing.py -q`；预期新调度接口不存在。
- [ ] **Step 3: 实现调度。** 查询键包含工具、能力/来源版本、环境、实体、维度/操作、时间窗及影响语义参数；步骤跳过和指南切换留事件。模型可以提指南外检查，但不能扩大可信范围；没有独立信息增益分数。
- [ ] **Step 4: 确认绿灯。** 运行本测试、`tests/m2/test_investigation_flow.py tests/m2/test_trace_pair_query.py`；预期全部通过。
- [ ] **Step 5: 提交。** `git add src/sre_agent/agent/workflow.py src/sre_agent/agent/runner.py tests/m2/test_workflow_routing.py && git commit -m "feat: schedule bounded cross-domain investigation"`。

### Task 11: 总预算与有边界的最终报告

**Files:** Modify `src/sre_agent/agent/budget.py`, `runner.py`, `report.py`, `src/sre_agent/domain/models.py`; create `tests/m2/test_workflow_finalization.py`.

**Interfaces:** Consumes: Task 10 `StopDecision`、Task 4 `PolicyBundle`、Task 5 `ContextBlocked`。Produces: 新 profile 的 `FinalReport.observations`（带原始引用的事实）和 `investigation_limits`（能力、覆盖、预算、未完成范围）；旧 `findings.status=supported` 含义不变。

- [ ] **Step 1: 写终局测试。** 初查、指南、回读、复核、终局共用一份预算；动作前联合预留终局请求/输入/输出/时间。单组超限或无预算如实收尾，不能拆组或扩大限额；无适用机制 policy 时事实可展示、精确机制保持未决；提前确认和假设被推翻均有正确报告。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_workflow_finalization.py -q`；预期新字段或终局语义缺失。
- [ ] **Step 3: 实现预算与报告。** 复用现有 `RunBudget` 和 `ReportPublisher`，不建阶段预算；新报告外层字段使用有版本 schema。旧报告缺字段读取时标为 `not_recorded`，不能假设“没有限制”。
- [ ] **Step 4: 确认绿灯。** 运行本测试、`tests/m2/test_joint_final_budget.py tests/m2/test_context_finalization.py`；预期全部通过。
- [ ] **Step 5: 提交。** `git add src/sre_agent/agent/budget.py src/sre_agent/agent/runner.py src/sre_agent/agent/report.py src/sre_agent/domain/models.py tests/m2/test_workflow_finalization.py && git commit -m "feat: finalize investigations within one budget"`。

### Task 12: 显式 profile、worker/评测一致性与回退

**Files:** Modify `src/sre_agent/agent/runtime.py`, `src/sre_agent/settings.py`, `src/sre_agent/worker.py`, `src/sre_agent/evaluation/public_batch.py`, `README.md`; create `tests/m2/test_business_runtime.py`.

**Interfaces:** Produces: `RuntimeConfig.version="business-investigation-v1"` 的显式构建，固定能力、指南、policy、提示、`utf8-envelope-upper-bound-v1` 估算器和原预算；`build_runtime(...)` 为 worker/评测唯一构建入口。旧三 profile 与默认值保持原样。

- [ ] **Step 1: 写配置与端到端脚本测试。** 对相同脚本响应和授权数据比较 worker/评测的活动、工具、预算、发布、停止；覆盖两领域跳转、提前确认、无指南、缺工具、低预算及假设推翻。旧记录回放缺新字段为 `not_recorded` 且零调用；关新 profile 后旧任务仍按原配置读出；不一致 policy 版本拒绝启动。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_business_runtime.py -q`；预期新 profile 尚不可用。
- [ ] **Step 3: 接入新构建。** 只在显式选择新 version 时启用 Task 3–11；旧策略、模型协议和默认环境变量不变。更新 README 的配置、回退及数据适用边界。
- [ ] **Step 4: 确认绿灯。** 运行本测试、`tests/m2/test_runtime_profile.py tests/m0/test_worker_runtime.py`，再运行 `uv run --locked pytest -q`；预期所有离线测试通过。运行 `openspec validate refactor-investigation-workflow --strict`；预期校验通过。
- [ ] **Step 5: 提交。** `git add src/sre_agent/agent/runtime.py src/sre_agent/settings.py src/sre_agent/worker.py src/sre_agent/evaluation/public_batch.py README.md tests/m2/test_business_runtime.py && git commit -m "feat: opt in to business investigation runtime"`。

## P3：离线契约和独立效果对照

### Task 13: 契约矩阵与离线可重算报告

**Files:** Create `src/sre_agent/evaluation/workflow_acceptance.py`, `tests/m2/test_workflow_acceptance.py`, `docs/reports/investigation-workflow-contracts.md`; modify `scripts/replay_frozen_stages.py` only if existing入口不能读取新事件。

**Interfaces:** Consumes: Task 5/7 的实际输入与 manifest、Task 12 的脚本运行产物。Produces: `RunArtifact`（事件、输入、manifest、预算、工具和停止原因）、`ContractReport`，以及 `score_contracts(runs: Sequence[RunArtifact]) -> ContractReport`；报告含已发请求保护完整率、未发送原因、回读送达分子/分母、越权/越预算/静默丢失数；零分母为 `not_applicable`。

- [ ] **Step 1: 写矩阵测试。** 覆盖 design 9.1 的跨查询组、反证/字段、等效见证、回读失败、超限、修订失效、错指南、缺能力/越权/去重、跨领域、规则冲突、旧回放；断言已发请求保护完整率 100%，越权、越预算和静默丢失为 0。未发送请求不得从分母抹去或算已送达。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_workflow_acceptance.py -q`；预期统计入口不存在。
- [ ] **Step 3: 实现统计与报告。** 保存逐 run 的来源、指纹、manifest、停止原因和契约判定；区分上下文省略、来源采样、工具截断。P1 历史差异未解释或硬门槛未通过时保持 P3 未完成。
- [ ] **Step 4: 确认绿灯。** 运行该测试和 `uv run --locked pytest tests/m2 -q`；预期全部通过，报告可从冻结产物离线重算。
- [ ] **Step 5: 提交。** `git add src/sre_agent/evaluation/workflow_acceptance.py tests/m2/test_workflow_acceptance.py docs/reports/investigation-workflow-contracts.md && git commit -m "test: audit investigation workflow contracts"`。

### Task 14: 冻结独立事故组与配对评测协议

**Files:** Create `docs/reports/investigation-workflow-evaluation-protocol.md`, `docs/reports/investigation-workflow-evaluation-protocol.json`, `tests/m2/test_workflow_evaluation_protocol.py`, `scripts/run_workflow_evaluation.py`; modify `src/sre_agent/evaluation/workflow_acceptance.py`.

**Interfaces:** Produces: `WorkflowProtocol`（开发/验收组、冻结配置、运行位置、重复数、费用、失败处理和独立审核引用）、`IndependentLabel`（独立事故组、可判性、正确机制、必要支持集和反证）、`validate_protocol(protocol: WorkflowProtocol) -> ProtocolCheck` 与 `score_paired_runs(protocol: WorkflowProtocol, runs: Sequence[RunArtifact], independent_labels: Mapping[str, IndependentLabel]) -> WorkflowEvaluation`。评分答案及必要支持集由独立审核提供，运行入口不得读取。

- [ ] **Step 1: 写协议测试。** 6 个开发组、8 个未调参验收组，每类“单领域、跨领域、证据不足/能力缺失、反证误导”各 2 组，至少两个系统；同事故多告警归同组。工具/数据/模型参数/Analyzer/ContextBuilder/policy/总预算一致才允许比较旧 B2 与新调度；指南开关另做消融，新适配器另列。缺组、历史接触或答案隔离证据时协议未完成。
- [ ] **Step 2: 确认红灯。** `uv run --locked pytest tests/m2/test_workflow_evaluation_protocol.py -q`；预期验证入口不存在。
- [ ] **Step 3: 实现协议校验与统计。** JSON 清单保存可机器读取的冻结配置，Markdown 文档记录审核依据。记录每个实际运行位置、重复数、费用上限、失败处理；失败/缺跑保留原分母。按独立事故组计算阶段证据漏斗、跨领域闭环、错误确认、合理未决、请求/工具/token/费用/耗时配对差值，零分母记 `not_applicable`。脚本 `run_workflow_evaluation.py --protocol <path> --output <dir>` 先验证协议与授权，再调用共同运行入口并写冻结产物。
- [ ] **Step 4: 确认绿灯。** 运行该测试；预期匿名协议用例通过。实际材料不足时只提交待填协议和准备状态，不标效果通过，也不执行真实模型批次。
- [ ] **Step 5: 提交。** `git add docs/reports/investigation-workflow-evaluation-protocol.md docs/reports/investigation-workflow-evaluation-protocol.json tests/m2/test_workflow_evaluation_protocol.py scripts/run_workflow_evaluation.py src/sre_agent/evaluation/workflow_acceptance.py && git commit -m "test: freeze independent workflow evaluation protocol"`。

### Task 15: 执行获授权批次并给出效果结论

**Files:** Create `docs/reports/investigation-workflow-effect.md`; add frozen run artifacts under `artifacts/workflow-evaluation/batch-v1/`; update `openspec/changes/refactor-investigation-workflow/tasks.md` only for实际完成的条目。

**Interfaces:** Consumes: Task 14 冻结协议与该批真实运行/费用授权。Produces: 可离线重算报告及逐项门槛判定；不自动改变默认 profile。

- [ ] **Step 1: 先验证批次清单。** 检查独立答案、运行环境、冻结指纹、实际位置/重复数/费用上限及本批执行授权齐备；不齐备则记录 `not_run` 并保留本任务未完成。
- [ ] **Step 2: 执行配对与指南消融。** 运行 `uv run --locked python scripts/run_workflow_evaluation.py --protocol docs/reports/investigation-workflow-evaluation-protocol.json --output artifacts/workflow-evaluation/batch-v1`；按冻结位置保存候选、证据、实际输入、缺口、停止原因、耗时、usage、费用和失败/缺跑；不得借用前序 G2/G3 的成绩或额度。
- [ ] **Step 3: 离线重算。** 用 `score_paired_runs(...)` 和 Task 13 契约统计生成报告；断言小批错误确认 0、基线正确组无回退、跨领域至少 1 组由未完成变有效完成、预定不可判组全部保留适用缺口、所有运行在共同预算内。
- [ ] **Step 4: 给出范围结论。** 分别写明实现完成、契约通过、效果是否通过和适用范围。无增量收益时保留默认配置，不能换题、扩预算或丢失败；小批通过只允许讨论 P4 隔离试点，不宣称生产准确率。
- [ ] **Step 5: 提交。** 先检查产物不含凭据和敏感原文，再 `git add docs/reports/investigation-workflow-effect.md artifacts/workflow-evaluation/batch-v1/ openspec/changes/refactor-investigation-workflow/tasks.md`，成功后 `git commit -m "docs: report independent workflow evaluation"`。

## P4 后续独立计划

P4 是选择一个尚未确定的真实业务能力并进行隔离只读接入，属于独立子项目。只有 Task 15 证明 P3 门槛已达到、并明确试点领域与真实环境后，才能写出可执行的适配器路径、字段契约和测试。届时另用 `writing-plans` 为 OpenSpec 8.1–8.3 编写专项计划：冻结授权对象、实体映射、故障/对照窗口和数据质量；增加适配器、审核指南、分析规则与独立事故组；测试超时、限流、采样、稳定 ID、脱敏和越权；单列新数据能力的增量效果。默认切换与回退是试点报告后的独立决定。

## 完成顺序与核对

Task 1–2 是 P0；Task 3–7 是 P1；Task 8–12 是 P2；Task 13–15 是 P3；P4 在条件齐备后另写计划。每个任务先红后绿、定向提交；每阶段结束核对 OpenSpec `tasks.md` 的真实状态。P1 前核对前序证据闭环规范重叠，P2 不切换默认值，P3 未有独立数据和批次条件时保持未完成，归档前再做规范同步与验收状态核对。
