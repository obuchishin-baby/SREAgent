# 可信运行配置与回退

`RuntimeConfig` 在评测和 worker 中共同构建工具、发布器、复核器及策略；它核对冻结来源版本、上下文提示版本和预算，模型输出不能修改此配置或扩大工具授权。`legacy-v1` 是默认值，B1/B2 仍使用旧工具和旧发布规则。评测中原有的显式 `trace_pairs_v2` 配置映射到过渡版本 `trace-pairs-v2`，保留 v2 规则。

新版实验必须显式选择 `evidence-loop-v1`、`B2-coverage`、`ops-lite-v2` 上下文、`ops-lite-telemetry-v1` 来源及事件版本 2。该版本启用定向查询、逐条件复核、v3 发布规则和模型输入估算事件。worker 从配置快照加载这些字段，并在运行前准备只读 trace 索引。环境入口可设置 `SRE_RUNTIME_VERSION=evidence-loop-v1`、`SRE_STRATEGY=B2-coverage`、`SRE_SOFTWARE_VERSION=ops-lite-v2`、`SRE_EVIDENCE_EVENT_VERSION=2`；仍需选择与来源相符的冻结快照。任何一个条件不满足会拒绝构建，不自动降级。

回退时为后续新任务恢复 `SRE_RUNTIME_VERSION=legacy-v1`、原策略和事件版本 1。已入账任务继续使用其保存的配置快照；新旧事件和 receipt 可由只读账本恢复。回退不删除旧结果，也不改写原始引用或旧评分。默认策略切换与真实模型调用仍受后续 G1/G2 门槛约束。

匿名评测与 worker 的同快照脚本回归已对齐工具菜单、逐条件反馈、证据角色分布、停止原因和报告状态。worker 新版事件的原始证据和 receipt 能在不构造工具或模型的情况下重建；API 的只读 trace/evidence 路由透传新旧事件。2026-12-08 在隔离 PostgreSQL 16.16 上设置 `SRE_TEST_DATABASE_URL` 后，`tests/m0/test_task_4_1.py`、`test_task_4_2.py` 和 `test_task_6_2.py` 的 6 项数据库集成测试通过，其中包含首次幂等提交配置快照绑定与重试不改写检查；任务 8.2 已完成。
