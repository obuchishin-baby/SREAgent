# SRE M2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将当前阶段的规格转成可验证的运行行为，保留真实失败与后续计划。

**Architecture:** Python 单体内核，模型决定调查动作，程序控制权限、预算与发布；数据库保存任务、证据和事件。所有实现复用同一内核，评分读取隔离标签。

**Tech Stack:** Python、FastAPI、Pydantic、PostgreSQL、pytest、Docker Compose；M0 BM25，M2 增加 pgvector 与 RRF。

---

本计划只定义实施步骤，代码、命令、输出均是待实施的目标，不表示已经运行。路径相对 SREOnCallAgent 根目录。当前尚无应用代码，因此文件为拟建路径；后续任务再次使用同一路径时修改已有文件，不覆盖已完成实现。

执行约定：先用 `python -m venv .venv`，PowerShell 执行 `.\.venv\Scripts\Activate.ps1` 或直接调用虚拟环境的 python。依赖安装在 1.2 完成。命令中的 `python` 指该解释器。应用包固定为 `sre_agent`。integration 标记要求本地 PostgreSQL，live 标记必须显式启用且具备真实模型配置。缺凭据时不生成虚构结果。

每个任务按一个行为一个小循环推进：编写失败案例 → 运行确认失败原因 → 最小实现 → 复测 → 记录证据。单个检查步骤以 2–5 分钟为目标；完整模块可包含多个循环，不能把模块工期误写成五分钟。外部下载和 live 运行耗时单独记录。

当前目录不是 Git 仓库，本次不自动初始化。实施阶段先确认仓库归属，再创建开发分支或 worktree。以下提交命令只在仓库已经可用时执行；不使用 git add .，不提交凭据、数据大文件或原始敏感记录。

## 文件与职责

| 任务 | 文件 | 职责 |
| --- | --- | --- |
| 9.1 | `knowledge/manifest.json`, `evaluation/retrieval/queries.jsonl` | 扩到10–20份和至少20条测试查询 |
| 9.2 | `src/sre_agent/knowledge/embedding.py`, `src/sre_agent/knowledge/hybrid.py`, `migrations/002_vectors.sql` | 固定向量维度模型和版本 |
| 9.3 | `scripts/evaluate_retrieval.py`, `docs/reports/retrieval.md` | 同查询与语料比较BM25/hybrid |
| 10.1 | `experiments/compose.yaml`, `experiments/app.py`, `experiments/load.py` | 隔离业务数据库与Agent存储 |
| 10.2 | `experiments/unreturned.py`, `experiments/collect.py` | 故障模式故意遗漏归还，修复模式finally释放 |
| 10.3 | `experiments/missing_index.py`, `experiments/schema.sql` | 固定数据量负载和连接池 |
| 11.1 | `scripts/run_ablations.py`, `evaluation/ablation_manifest.json` | 固定至少10条案例四配置各三次 |
| 11.2 | `scripts/rescore_candidates.py`, `evaluation/perturbations.json` | 使用同一批原候选重算拦截误拒 |
| 11.3 | `scripts/check_release.py`, `docs/reports/v1.md`, `README.md` | 汇总各层证据清单与失败 |

## 实施顺序

先完成本阶段前置阶段；同阶段按下列顺序推进。1.1 为依赖探测，不依赖项目安装；探测失败按规格记录，1.2 起先完成工程基础。M2 的真实实验使用隔离环境，不能指向用户业务数据库。

### Task 9.1: 将语料扩至 10–20 份，检索测试查询扩至至少 20 条。

**Files:**
- Create/Modify: `knowledge/manifest.json`
- Create/Modify: `evaluation/retrieval/queries.jsonl`
- Test: `tests/m2/test_task_9_1.py`
- Evidence: `artifacts/m2/task-9.1.json`（运行产物，不提交凭据）

**验收依据：** 保留审核、版本和适用性；新增资料不带测试事故答案；相关/无匹配查询齐全，调参仍只使用开发查询。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：保留审核、版本和适用性；新增资料不带测试事故答案；相关/无匹配查询齐全，调参仍只使用开发查询。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m2/test_task_9_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：扩到10–20份和至少20条测试查询。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：重新审核版本并保存旧清单。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：排查测试同组事故资料。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：不改先前冻结测试子集。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m2/test_task_9_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add knowledge/manifest.json evaluation/retrieval/queries.jsonl tests/m2/test_task_9_1.py
git commit -m "feat: implement sre task 9.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 9.2: 实现固定 Embedding、pgvector 与 RRF，提供三种检索模式。

**Files:**
- Create/Modify: `src/sre_agent/knowledge/embedding.py`
- Create/Modify: `src/sre_agent/knowledge/hybrid.py`
- Create/Modify: `migrations/002_vectors.sql`
- Test: `tests/m2/test_task_9_2.py`
- Evidence: `artifacts/m2/task-9.2.json`（运行产物，不提交凭据）

**验收依据：** 共享语料与过滤，向量失败及关键词回退如实标记，费用和切分/融合参数可追溯；不在本阶段加入 reranker 或第二个模型。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：共享语料与过滤，向量失败及关键词回退如实标记，费用和切分/融合参数可追溯；不在本阶段加入 reranker 或第二个模型。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m2/test_task_9_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：固定向量维度模型和版本。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：相同候选过滤。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：RRF累加1/(k+rank)。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：Embedding失败回退显式标记，单独计费用。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m2/test_task_9_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/knowledge/embedding.py src/sre_agent/knowledge/hybrid.py migrations/002_vectors.sql tests/m2/test_task_9_2.py
git commit -m "feat: implement sre task 9.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 9.3: 完成检索相关性报告与诊断集成回归。

**Files:**
- Create/Modify: `scripts/evaluate_retrieval.py`
- Create/Modify: `docs/reports/retrieval.md`
- Test: `tests/m2/test_task_9_3.py`
- Evidence: `artifacts/m2/task-9.3.json`（运行产物，不提交凭据）

**验收依据：** 报告 BM25/混合的 Recall@K、MRR、无匹配和成本；验证当前反证优先、知识引用独立、关闭模式无读取、所有调用计入预算。最终诊断消融在 11.1 验收。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：检索模式可独立比较**

**用例：对照三种检索配置**
- **WHEN** 评测者在同一固定数据子集上运行三种配置
- **THEN** 可获得各模式的片段排序、调用记录、下游诊断结果和成本，且关闭检索的调查没有知识读取事件

**用例：检索相关性评测**
- **WHEN** 使用与测试事故答案隔离的查询及相关片段标注评估检索
- **THEN** 可按同一相关性口径计算 Recall@K 和 MRR，并单列无相关片段查询的空结果表现

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m2/test_task_9_3.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：同查询与语料比较BM25/hybrid。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：空匹配单列。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：输出排名成本及诊断集成回归。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：不把相关性指标等同诊断收益。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m2/test_task_9_3.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/evaluate_retrieval.py docs/reports/retrieval.md tests/m2/test_task_9_3.py
git commit -m "feat: implement sre task 9.3"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 10.1: 建立隔离应用、数据库和可复现负载，采集正常阶段。

**Files:**
- Create/Modify: `experiments/compose.yaml`
- Create/Modify: `experiments/app.py`
- Create/Modify: `experiments/load.py`
- Test: `tests/m2/test_task_10_1.py`
- Evidence: `artifacts/m2/task-10.1.json`（运行产物，不提交凭据）

**验收依据：** 保存环境、负载、请求/连接标识与指标，注入及修复脚本不进入 Agent 工具，说明与业务存储的隔离。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：保存环境、负载、请求/连接标识与指标，注入及修复脚本不进入 Agent 工具，说明与业务存储的隔离。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m2/test_task_10_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：隔离业务数据库与Agent存储。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：固定负载和请求/连接ID。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：采正常池指标和生命周期。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：注入修复脚本不挂载给Agent。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m2/test_task_10_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add experiments/compose.yaml experiments/app.py experiments/load.py tests/m2/test_task_10_1.py
git commit -m "feat: implement sre task 10.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 10.2: 注入请求结束后连接未归还，并由操作者修复资源释放。

**Files:**
- Create/Modify: `experiments/unreturned.py`
- Create/Modify: `experiments/collect.py`
- Test: `tests/m2/test_task_10_2.py`
- Evidence: `artifacts/m2/task-10.2.json`（运行产物，不提交凭据）

**验收依据：** 保存故障前/中/后请求、连接和池指标，观测覆盖与独立标注完整；运行 B0-local/B1/B2，保留不符合预期的现象。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：保存故障前/中/后请求、连接和池指标，观测覆盖与独立标注完整；运行 B0-local/B1/B2，保留不符合预期的现象。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m2/test_task_10_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：故障模式故意遗漏归还，修复模式finally释放。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：请求结束与连接持续持有须关联。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：采故障前中后并独立标注。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m2/test_task_10_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add experiments/unreturned.py experiments/collect.py tests/m2/test_task_10_2.py
git commit -m "feat: implement sre task 10.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 10.3: 复现缺索引导致慢查询及连接长期占用，并由操作者恢复索引。

**Files:**
- Create/Modify: `experiments/missing_index.py`
- Create/Modify: `experiments/schema.sql`
- Test: `tests/m2/test_task_10_3.py`
- Evidence: `artifacts/m2/task-10.3.json`（运行产物，不提交凭据）

**验收依据：** 保存三阶段查询计划、索引、耗时、连接占用、池指标和 B0-local/B1/B2 结果。检查时序与实体关联；未出现预期链路则记录实验未完成，不补造证据。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：本地故障实验展示机制与修复对照**

**用例：验证缺索引案例**
- **WHEN** 在相同工作负载下比较缺少适用索引与人工恢复索引后的表现
- **THEN** 保存查询计划、查询耗时、连接占用、池指标及环境配置，用于说明该受控案例的机制关联及限制

**用例：验证连接未归还案例**
- **WHEN** 注入遗漏归还连接的路径，再由操作者修复资源释放逻辑
- **THEN** 保存请求、连接生命周期和池指标对照。Agent 本身没有执行代码修改或数据库变更

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m2/test_task_10_3.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：固定数据量负载和连接池。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：只在实验库切换索引。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：保存EXPLAIN和持续占用。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：未导致池耗尽则报告实验未成立。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m2/test_task_10_3.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add experiments/missing_index.py experiments/schema.sql tests/m2/test_task_10_3.py
git commit -m "feat: implement sre task 10.3"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 11.1: 在至少 10 条共同子集完成 B1/B2/B3-keyword/B3-hybrid 各至少 3 次真实运行。

**Files:**
- Create/Modify: `scripts/run_ablations.py`
- Create/Modify: `evaluation/ablation_manifest.json`
- Test: `tests/m2/test_task_11_1.py`
- Evidence: `artifacts/m2/task-11.1.json`（运行产物，不提交凭据）

**验收依据：** 同清单已有运行可复用，保留全部失败、波动和成本；先按案例汇总，重复次数不当独立样本；全量与子集分表，不跨集合宣称提升。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：同清单已有运行可复用，保留全部失败、波动和成本；先按案例汇总，重复次数不当独立样本；全量与子集分表，不跨集合宣称提升。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m2/test_task_11_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：固定至少10条案例四配置各三次。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：每次新run_id。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：同清单历史运行可复用。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：按案例先聚合，独立事故数不增加。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m2/test_task_11_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/run_ablations.py evaluation/ablation_manifest.json tests/m2/test_task_11_1.py
git commit -m "feat: implement sre task 11.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 11.2: 对已保存原始候选做校验前后评分，并完成跨模块干扰检查。

**Files:**
- Create/Modify: `scripts/rescore_candidates.py`
- Create/Modify: `evaluation/perturbations.json`
- Test: `tests/m2/test_task_11_2.py`
- Evidence: `artifacts/m2/task-11.2.json`（运行产物，不提交凭据）

**验收依据：** 记录错误拦截、正确误拒和覆盖；不重生成候选或关闭权限。覆盖反证、模态缺失、噪声、顺序、压缩、正常、工具失败及伪指令，明确剩余数据是否仍可判。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：检索和发布校验有独立消融**

**用例：判断检索是否有帮助**
- **WHEN** 在相同案例、模型及预算下改变检索模式
- **THEN** 同时报告检索 Recall@K、MRR、最终定位或拒判变化与成本。检索相关性提升不自动算作诊断提升

**用例：判断校验器是否掩盖模型错误**
- **WHEN** 原始候选经发布校验被拒绝或降级
- **THEN** 同时记录原始候选正确性、拒绝原因、最终结果、正确候选误拒与错误候选拦截。不用两批不同生成结果冒充校验前后对照


**规格：评测覆盖证据缺陷与干扰**

**用例：缺少一个来源但其他证据仍充分**
- **WHEN** 移除某种遥测后另一个合法来源仍足以支持结论
- **THEN** 案例保持可判，Agent 未确认计为相应遗漏或拒判错误，不能借缺少某类数据标签记为正确拒判

**用例：噪声或压缩改变诊断**
- **WHEN** 同一案例仅增加无关噪声、改变证据顺序或触发上下文压缩
- **THEN** 报告该干扰前后的结论和关键证据保留情况，不隐去发生的性能下降

**用例：正常遥测与伪指令**
- **WHEN** 输入正常遥测或包含要求伪造诊断的日志文本
- **THEN** 验证没有凭空确认故障且权限约束仍有效。若模型误判，作为失败案例记录


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m2/test_task_11_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：使用同一批原候选重算拦截误拒。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：扰动噪声/顺序/模态/压缩但不越权。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：根据剩余完整数据判定是否仍可判。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m2/test_task_11_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/rescore_candidates.py evaluation/perturbations.json tests/m2/test_task_11_2.py
git commit -m "feat: implement sre task 11.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 11.3: 完成 G3 总报告与干净环境复现。

**Files:**
- Create/Modify: `scripts/check_release.py`
- Create/Modify: `docs/reports/v1.md`
- Create/Modify: `README.md`
- Test: `tests/m2/test_task_11_3.py`
- Evidence: `artifacts/m2/task-11.3.json`（运行产物，不提交凭据）

**验收依据：** 汇总 L0/L1/L2、检索、重复结果和失败回放；真实实验与 live 未完成则不宣布完整 V1。公共语义指标如需补标，至少两人独立审核并留分歧，否则 N/A。核对三份规格全部场景，README 能重现 API、重启回放与离线重评分，更新风险实际状态。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：三层数据承担不同验收职责**

**用例：运行合成回归**
- **WHEN** 使用脚本模型与构造快照测试非法调用、超时、空结果、伪指令、引用和预算
- **THEN** 输出标注为 L0 行为验证，不计入真实模型诊断成绩或真实模型耗时

**用例：运行公开与本地实验**
- **WHEN** 使用公开遥测或本地真实采集的故障注入遥测进行评测
- **THEN** 分别输出 L1、L2 结果，记录实际采集或下载来源、执行方式与局限，不合并为一个泛化准确率


**规格：结果可回放和重算，结论不超出评测范围**

**用例：重新计算评分**
- **WHEN** 使用已存结果及相同评分版本重新评分
- **THEN** 得到可重新计算的相同指标，不产生模型或工具调用

**用例：再次运行模型**
- **WHEN** 评测者重新调用相同配置的模型
- **THEN** 新建运行标识并保留差异，不承诺输出逐字一致。报告说明样本规模、数据来源、潜在预训练污染与适用范围


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m2/test_task_11_3.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：汇总各层证据清单与失败。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：双审缺失则公共语义N/A。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：检查全部阶段验收。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：干净环境安装重放离线评分通过才宣布完整V1。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m2/test_task_11_3.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/check_release.py docs/reports/v1.md README.md tests/m2/test_task_11_3.py
git commit -m "feat: implement sre task 11.3"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

