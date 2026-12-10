# 传播规则版本审计

`external-error-path-v1` 保留首次证据的截断语义；`v2` 使用适用查询 receipt。反例证明 `v2` 可以接受虽有正常／异常配对却完全不通往告警服务的支路。新增独立入口 `validate_external_candidate_v3`（`external-error-path-v3`），要求所有已核验传播边组成从候选根因服务通往告警服务的有向服务路径。旧版入口与默认配置未改变。

匿名回归覆盖无关支路、front→app→db 请求链上的 db→app→front 故障传播，以及反向标边。`v3` 对每条边最多检查 256 个同 operation 的正常／异常组合；超过上限保守拒绝。它在范围和 receipt 合格的组合中按稳定引用选证，而不是取记录顺序中的第一组。任何可比组合中出现与候选根因相连的实际错误下游记录时，不能靠另一组有利见证掩盖。`v2` 的首组解释保持不变，`v3` 尚不作为默认发布规则。

`compare_external_rule_versions` 在同一上下文、账本和保存候选上分别运行 v1/v2/v3，输出 `accept`、`reject`、`not_applicable` 或 `unknown` 及原因。搜索上限和覆盖不足记为未知；不适用的本地来源不运行外部规则。接受结果仅标 `supported_granularity=service`，精确注入类型仍拒绝。本地连接机制规则与阈值未修改；此审计只适用于 `ops-lite-*` 来源的外部错误传播，不推广到其他故障机制或生产准确率。
