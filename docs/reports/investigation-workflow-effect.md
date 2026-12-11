# 调查工作流效果状态

**P3 独立真实模型批次：`not_run`。连接／候选联调：已执行，2 次请求中 1 次成功。效果门槛：未判定。默认 profile：仍为 `legacy-v1`。**

截至 2026-12-11，隔离分支已补齐 P0–P2 和 7.1 的实现与离线验证，并修复独立审查发现的问题。完整离线测试为 628 passed、1 skipped、9 deselected；7 条脚本轨迹离线重算的保护完整率为 14/14、回读送达为 1/1，越权、越预算和静默丢失均为 0，所有运行的请求用量均可核验。历史 10 个冻结位置与基线的完整重算结果相同。这证明已覆盖的脚本和契约行为，不代表独立事故组的定位收益。OpenSpec strict CLI 校验已通过：`Change 'refactor-investigation-workflow' is valid`。详见[补充审查与修复](investigation-workflow-review.md)。

Task 14 的机器协议仍为 `draft`。准备检查返回 `not_run`，原因包括：6 个开发组与 8 个独立验收组未提供，四类事故与两个系统的分组未冻结；独立答案、必要支持集和历史接触审查未提供；共同模型与观测指纹、运行位置和费用上限未冻结；本独立批次的运行授权未冻结。没有执行该独立效果批次，也没有创建 `artifacts/workflow-evaluation/batch-v1/` 的结果。前序 G2/G3 运行和费用授权未用于本批。

因此，已发送请求保护完整率、跨领域新增闭环、错误确认、合理未决、基线回退和配对成本都**没有真实批次分母**，不能写为通过或 100%。待独立材料、费用与执行授权齐备后，先冻结 JSON 协议，再运行 `scripts/run_workflow_evaluation.py`，用 `score_contracts` 和 `score_paired_runs` 从冻结产物离线重算。若无新增有效完成，保留默认策略；即使小批达标，也只进入后续隔离试点讨论，不推断生产准确率。

已使用本地凭据执行合计 2 次真实生成请求：首次 `transport_error`、用量未知；核对官方模型列表后，使用 `deepseek-flash` 的剩余一次最终候选请求返回 HTTP 200，输入 1981／输出 303 tokens，发布报告为 `insufficient_evidence`，实际输入可精确重建。全部素材为本轮合成记录，未使用独立验收答案；没有继续第三次请求。此结果验证连接和候选生成／发布，不代表完整多轮调查或独立效果通过，详见[真实联调记录](investigation-workflow-live-smoke.md)。
