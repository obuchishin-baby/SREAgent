# 逐条件复核反馈

外部传播复核在 `review_external_candidate` 的返回中增加 `conditions`。`claim` 为 `finding` 或 `edge:<index>`；每条边分别报告 `normal_pair` 与 `incident_pair`，状态为 `satisfied`、`acquired_not_cited`、`missing` 或 `contradicted`，并附已核验的原始引用。`reference_integrity` 单列。配对仅使用本轮真实返回且能由账本回读的父子 span；正常与异常状态不符记为反证。角色状态说明局部条件，不等于整体发布通过。

外部候选已取得正常对照但传播边漏引时，仍返回 `citation_gap` 和确切引用，不要求新增查询。`directional_queries=True` 为后续显式能力配置准备：缺一侧时按边给出 `caller`、`callee`、`operation`、`phase` 和原授权窗口；发现更深的实际错误子 span 时优先核验下游；既有样本截断时建议精确配对重查，来源本身采样时不把重查描述成能修复覆盖。`refine_review` 对同一规范查询的已完成空结果、不可用或成功记录不重复建议。默认外部复核仍走旧工具入口，运行入口统一启用属于第 8 组。

显式定向复核使用 `external-error-path-v2` 的 receipt 范围检查。一个完整双相查询，或分别取得的正常和异常精确查询，只有在各自来源未采样、工具未截断、窗口覆盖声明且过滤条件适用时才能补足此前截断记录；旧版发布规则保持原义。

`evidence_roles` 是复核端按当前声明和已取得原始记录独立生成的列表，字段为 `claim`、`evidence_id`、`role`。角色为 `support`、`rebuttal`、`exclude_alternative` 或 `background`；传播边使用 `edge:<index>`，候选整体使用 `finding`。已观察且与根因服务相连的健康下游记录用于排除该下游替代假设，不否定当前服务结论；错误下游记录及同请求同连接的归还记录是适用反证。角色不修改候选引用，也不覆盖发布器的独立规则检查；没有受信来源的角色标签不参与放行。

显式 `trace_pairs_v2` 评测 profile 将定向工具、定向复核和 v2 发布器同时接入，输出 `validator_version`。旧 profile 不带该字段，仍使用旧规则。复核保留现有最多三次有效检查、初始／检查后／最终反馈事件和候选专用收尾。新 receipt ID 本身不算新增信息；相同引用若从截断变为完整，或实际覆盖范围扩大，才允许继续有界补查。完整候选跳过多余复核，未知机制规则不放行，协议修复仍消耗原运行预算。冻结 profile 的统一配置与 worker 对齐留在第 8 组。
