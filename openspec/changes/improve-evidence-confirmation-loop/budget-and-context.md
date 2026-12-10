# 联合预算与上下文压缩记录

动作请求在执行端保留一个终局模型请求槽、完整 `input_tokens + output_tokens` 上界，以及一次工具超时和一次终局模型超时。当前动作仍受原 `output_tokens`、`input_tokens`、`total_tokens`、`model_timeout_seconds`、`tool_attempts` 和总执行截止约束；若预留不足，停止继续取证并进入候选专用收尾。终局发布继续使用原 `finalization_seconds`。估算器版本仍为 `utf8-envelope-upper-bound-v1`。这些是上界预留，不表示实际模型一定消耗满额。

压缩阶段把所有 trace 摘要合在一起寻找正常／异常父子对。当前活跃声明引用或传播边涉及的完整组一起保护；候选引用的适用反证也保护。其余噪声可按结果逐条省略，原始结果与全部引用仍在账本；输入用 `context_omitted_evidence_ids` 或索引明确标记省略。跨结果、多条边、噪声、源回读和极小上下文的回归已覆盖；无法装入时抛出 `context_limit`，不会补造四角色。

启用 `record_model_inputs` 时，每个实际派发的模型请求事件增加 `model_attempt_index` 和 `input_estimate_components`，依次列出 `schema`、`evidence`、`history`、`feedback`、`other` 的 UTF-8 上界估算，合计仍等于原估算器总值。按索引与保存的 `model_attempts` 真实供应商用量及未知用量状态对应；协议修复的第二次请求也单独记录。原估算器版本没有改变，默认记录开关仍关闭。

固定策略、旧动态策略、工具／模型超时及未知用量继续走原停止语义。未知用量后不再许可取证或复核请求；若已有原候选，保留原候选与发布器判断，停止原因记录为 `model_usage_unknown`，不伪造模型主动未决。上下文无法容纳受保护证据时仍显式 `context_limit`。本轮离线全量回归的两项失败仍是冻结知识文件行尾摘要及缺失原始 `artifacts/`，与预算修改无关。
