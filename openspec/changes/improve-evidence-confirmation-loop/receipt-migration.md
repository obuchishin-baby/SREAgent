# 证据与 receipt 事件迁移

`RunSettings.evidence_event_version` 是可信任务配置快照中的显式存储版本，旧配置缺字段时默认 `1`。版本 1 的 worker 继续把原始证据写入 `run_evidence`，不在检查事件加入 `query_receipts`，也不保存新证据字段或模型输入摘要。版本 2 在同一次 `RunStore.append` 中写原始证据与新增的检查事件 `event_schema_version=2`、`query_receipts`；空结果的 receipt 不产生原始证据行。模型实际调用另有 `model_input` 事件，保存可见引用和输入摘要。

每份 receipt 独立包含 `schema_version=2`、ID、工具名、规范参数、状态、查询窗口、来源覆盖、来源采样、工具截断、返回引用及耗时。后一次查询不会覆盖第一次的证明。原始证据的 `content_digest` 和 `source_sampled` 为增量字段，旧记录缺失时可读。未知附加字段在恢复时忽略；完整性判断只接受状态成功、覆盖窗口明确、未采样、未截断且过滤范围足够宽的 receipt。

`EvidenceLedger.restore(context, evidence_rows, event_rows)` 不调用工具或模型。先装载同运行且授权范围内的原始证据，再关联版本 2 receipt；旧事件没有 receipt 时，仅从首次原始证据字段生成 `schema_version=1` 的兼容证明。读取旧任务不补造后续查询。新任务切回版本 1 后，新旧已存事件仍能读取，但新执行按版本 1 写入；存量版本 2 事件不会被改写。

匿名回归把新旧事件及证据序列化到文件后重新加载，核对覆盖与冲突、未知字段、空结果和版本回退。实际 PostgreSQL 事务、API 分页与只读容器的联合验收仍放在 G1 的集成门槛；不能用匿名回放代替原始案例重评分。
