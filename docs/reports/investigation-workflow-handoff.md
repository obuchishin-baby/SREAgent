# 工作流重构进展与上传说明

更新日期：2026-12-11。工作目录为 `D:\SREAgent\investigation-workflow-worktree`，本地分支为 `refactor-investigation-workflow`，远端为 `https://github.com/obuchishin-baby/SREAgent.git`。

## 已完成的工作

### 实现与验证

OpenSpec 任务 P0–P2 与 7.1 已完成：证据分析与上下文组织分离、必要证据保护、有界回读、ContextBlocked 收窄与收尾、专项指南、动态补查、统一预算、状态差量与精确输入回放，以及 worker／评测共同构建入口。新配置显式启用，历史规则保留。

本次最新完整默认测试为 **649 passed, 1 skipped, 9 deselected**。跳过和未选择的测试不算通过。历史10个运行位置的离线回放以及7条契约轨迹的先前验证见 [历史回放](investigation-workflow-historical-replay.md) 和 [契约报告](investigation-workflow-contracts.md)。

此前已执行2次 DeepSeek 生成请求：1次连接失败、1次成功；成功请求输入1981、输出303 tokens，最终为证据不足。第一次用量未知，不能完整核算总费用。这是合成数据联调，不是独立事故效果验收；本轮材料准备和审核没有新增 DeepSeek 请求。见 [联调记录](investigation-workflow-live-smoke.md)。

### 事故材料与来源追溯

固定 ops-lite 来源版本 `581eba39d0bfd2d397eded6cd7cbe3303255521a`，从455例来源索引中冻结6个开发候选和8个验收候选。下载并校验196文件、40,905,632字节；14例匿名导出合计约2.50GB，共4,949,402条观测，类型、阶段、时间窗、实体范围和记录ID核验通过。源文件、清单及导出哈希见 [材料目录](../../repro/workflow-materials/README.md)。

微秒日志导致的导出失败已保留。转换器现按显式时间单位转换，并使时间窗与导出记录精度一致；旧冻结输入没有重写。

旧案例 `external-002` 至 `006` 的完整调用链输出均与既有冻结清单的 SHA-256 精确匹配，已恢复5个来源映射：

| 旧案例 | 上游来源 |
|---|---|
| external-002 | ts0-ts-preserve-service-request-abort-lpql72 |
| external-003 | ts1-ts-travel-plan-service-response-replace-code-cwn86t |
| external-004 | hs11-user-pod-failure-x298sg |
| external-005 | otel-demo3-payment-pod-kill-7sm7nz |
| external-006 | ts2-ts-order-other-service-container-kill-48rlds |

核验记录在 [history-recovery-v2.json](../../repro/workflow-materials/history-recovery-v2.json)。历史导出使用Windows CRLF；上一轮仅比较LF答案未命中不能解释为来源不一致。来源判定最终采用完整遥测文件哈希，避免把答案相同的重复采集误认作同一事故。

新开发候选external-304与旧external-005属于同一配置，已登记为历史接触；开发集可复用。其余已恢复映射未与8个验收候选的分组重叠，但external-001仍缺来源记录，因此没有宣称验收独立性已全部通过。

### 四类输入与证据审核

已经构建以下8个原事故组的审核输入；单一事故的衍生版本仍只算1组：

| 情形 | 当前审核输入 | 范围 |
|---|---|---|
| 单领域 | external-306、309 | 保留原始匿名观测 |
| 跨领域 | external-308、311 | 数据库客户端延迟与同trace的服务传播关联；不据此确认精确网络注入类型 |
| 证据不足／能力缺失 | external-407、410 | 分别来自307、310；完整保留指标、实体与窗口，统一移除正常／异常日志和trace，能力明确为不可用 |
| 反证误导 | external-312、313 | 保留原始观测，核查异常线索的正常对照与具体反证 |

视图输出位于 `artifacts/workflow-evaluation/review-views-v1/`，可见观测与审核材料分别置于 `observations/`、`answers/`；文件哈希、移除记录数量及原事故映射见 [view-audit-v1.json](../../repro/workflow-materials/view-audit-v1.json)。这证明目录布局与内容处理，不替代实际运行端／评分端隔离验证。

独立AI审核者直接读取14例原始Parquet及公开标签，保存正常／异常比较、同trace祖先链、具体原始行号、字段和哈希，并区分支持、反证、备选解释与不可确认粒度。审核重放核验通过：497条唯一原始记录、51个源文件、24个视图文件、8个范围约束。审核不使用运行时规则输出充当答案；不是人工审核，也未对上游标签设盲。具体审核状态与逐例限制以 [独立审核目录](../../repro/workflow-materials/independent-review/README.md) 为准。

## 尚未完成的任务

- **7.2**：external-001历史来源仍未恢复，不能把8个候选全部标为“未参与调参”。当前四类安排包含明确的缺能力受控视图，不宣称原始公开数据天然满足四类。
- **7.3**：独立证据审核产物已经整理，但运行／评分隔离探针、最终评分标签与实际运行引用的绑定仍需落实，不能只凭目录分离勾选完成。
- **7.4–7.7**：正式运行位置、对照和指南消融、预算及本批授权尚未冻结；独立效果批次仍为 `not_run`，无效果通过结论。
- **P4**：尚未接入新增业务能力或执行生产只读试点。

材料工具先前代码审查保留的低风险事项：冻结JSON中断可能留下半写文件、缓存目录校验尚未拒绝额外案例键、符号链接／junction逃逸缺少实际夹具测试。当前已用缓存键集合和摘要另行核对；这些事项没有被写成已修复。

## 上传范围

原目录 `D:\SREAgent\SREAgent` 中81项未提交文件变更已逐项核对：内容均包含于本分支的 `be00a1f` 初始快照（文本换行差异单独归一后比较）。后续实现、测试、文档及本轮准备／审核文件全部在同一分支提交。无需在原目录重复 `git add` 或覆盖文件。

普通Git上传包含源码、测试、设计文档、候选与来源清单、摘要校验和审核记录。`.env.deepseek`、其他密钥、虚拟环境及 `artifacts/` 下约2.50GB原始展开观测和临时实验文件仍被忽略，**本次普通源码上传不包含这些大文件**。公开原始数据可按固定版本和来源清单重新下载。若另需保存全部本机实验二进制产物，应单独归档到大文件存储；不要对整个工作区执行 `git add -f`。

## 用户自行执行的上传命令

在PowerShell执行：

```powershell
Set-Location 'D:\SREAgent\investigation-workflow-worktree'
git status --short
git log -3 --oneline
git push -u origin refactor-investigation-workflow
```

`git status --short` 应为空。最后一条将当前分支上传并设置上游，不会自动合并到main，也不需要强制推送。若认证失败，先完成自己的GitHub登录再重试；不要把令牌写进命令或分享出来。

上传后可打开比较页面：

https://github.com/obuchishin-baby/SREAgent/compare/main...refactor-investigation-workflow

本轮只准备本地提交和说明，没有执行远端push或合并。
