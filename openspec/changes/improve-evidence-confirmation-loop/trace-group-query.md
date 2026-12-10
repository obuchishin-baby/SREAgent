# 定向调用链证据组契约

`ToolRegistry(trace_pairs_v2=True)` 且来源提供 traces 时，模型可见 `query_trace_pairs`。默认开关保持关闭。参数 `caller`、`callee`、`window_start`、`window_end` 必填；`operation` 可选，`phase` 为 `both`（默认）、`normal` 或 `incident`。端点必须在本次授权服务内，时间窗必须包含在请求时间窗内，且结束晚于开始。执行端再次校验这些约束；额外参数被拒绝。

匿名请求示例：

```json
{"caller":"front","callee":"app","operation":"checkout","phase":"both","window_start":"2023-11-14T22:13:20Z","window_end":"2023-11-14T22:15:20Z"}
```

返回内容只来自已预备索引中的原始 span。正常／异常各选一条有唯一父 span 的父子对；按 `(callee, caller operation, callee operation)` 聚合并先装入完整四角色组。单条上限 8192 字节，整个结果上限 24576 字节，记录数使用运行预算，查询仍受工具超时约束。完整组装不下时，优先尝试其他完整组；若没有完整组可返回，则只返回能装下的完整父子对。`truncated=true` 和 `error` 明示部分组及可用的 `operation`、`phase` 续查条件。超大记录不会被拆成孤立父或子；超时不返回部分结果。源采样仍单独标为 `source_sampled=true`。

`phase=normal` 或 `phase=incident` 可在原窗口内精确续查缺失的一对。两次返回的原始引用及各次 receipt 保存在证据账本中，再由 `assemble_trace_groups` 跨结果核对四个角色。单次相位查询、截断结果或已取得四角色本身都不自动证明更宽范围完整；发布校验还需按声明范围检查 receipt、告警关联及适用反证。

普通 `query_traces` 与索引查询保留相同的源记录 ID、原始位置和内容；索引只筛选及编组，不改写原始记录。每个返回引用可用 `read_evidence` 回读。缺父、缺子、重复 span 和无有效配对不能标成完整组。
