# SRE M0 Implementation Plan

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
| 1.1 | `scripts/probe_dependencies.py` | 探测模型结构化调用、数据库连接、公开样例字段分别记录成功或失败 |
| 1.2 | `pyproject.toml`, `src/sre_agent/__init__.py`, `README.md` | 建立 src 布局及 pytest pythonpath |
| 1.3 | `src/sre_agent/domain/models.py`, `src/sre_agent/domain/ports.py` | Pydantic 禁止额外字段 |
| 1.4 | `data/dev/manifest.json`, `scripts/build_dev_snapshots.py` | 三个独立快照使用匿名 case_id |
| 2.1 | `src/sre_agent/tools/snapshots.py` | 按快照映射读取 JSONL |
| 2.2 | `src/sre_agent/tools/registry.py`, `src/sre_agent/tools/policy.py` | 先计尝试再校验工具、Schema、授权及时间窗 |
| 2.3 | `src/sre_agent/storage/evidence.py`, `src/sre_agent/tools/read_evidence.py` | 由程序分配证据 ID 并保存稳定源记录映射 |
| 3.1 | `src/sre_agent/agent/model.py`, `src/sre_agent/agent/scripted.py` | 定义结构化响应和 tool_calls 映射 |
| 3.2 | `src/sre_agent/agent/runner.py`, `src/sre_agent/agent/strategies.py` | 固定路径先池指标再慢查询再诊断及生命周期 |
| 3.3 | `src/sre_agent/agent/context.py` | 输入包含系统规则及工具定义 |
| 3.4 | `src/sre_agent/agent/budget.py` | 注入 monotonic 时钟 |
| 3.5 | `src/sre_agent/agent/validation.py`, `src/sre_agent/agent/report.py` | 先检查引用存在归属授权时间，再检查语义 |
| 4.1 | `migrations/001_core.sql`, `src/sre_agent/storage/runs.py` | runs 幂等键唯一且保存规范输入与配置 |
| 4.2 | `src/sre_agent/storage/leases.py`, `src/sre_agent/worker.py` | 短事务领取 queued 任务 |
| 4.3 | `src/sre_agent/api/app.py`, `src/sre_agent/api/routes.py` | POST 只收业务输入并返回202 |
| 4.4 | `Dockerfile`, `compose.yaml`, `.env.example` | 应用与 worker 使用同一镜像 |
| 5.1 | `knowledge/manifest.json`, `knowledge/runbooks/pool.md`, `knowledge/runbooks/index.md`, `knowledge/runbooks/lifecycle.md`, `knowledge/runbooks/coverage.md`, `knowledge/runbooks/timeouts.md`, `knowledge/runbooks/evidence.md` | 写六份通用手册 |
| 5.2 | `src/sre_agent/knowledge/chunks.py`, `src/sre_agent/knowledge/bm25.py`, `src/sre_agent/tools/runbooks.py` | 按标题步骤切片并保留来源 |
| 5.3 | `evaluation/retrieval/queries.jsonl`, `src/sre_agent/evaluation/retrieval.py` | 单独保存开发与测试查询 |
| 6.1 | `scripts/demo_live.py`, `configs/demo.json` | 固定三个案例和模型提示预算 |
| 6.2 | `scripts/demo_replay.py`, `docs/demo.md` | 按提交、查询、查看证据、重启、回放顺序展示 |

## 实施顺序

先完成本阶段前置阶段；同阶段按下列顺序推进。1.1 为依赖探测，不依赖项目安装；探测失败按规格记录，1.2 起先完成工程基础。M2 的真实实验使用隔离环境，不能指向用户业务数据库。

### Task 1.1: 完成 G0 最小依赖探测，并记录未解决问题。

**Files:**
- Create/Modify: `scripts/probe_dependencies.py`
- Test: `tests/m0/test_task_1_1.py`
- Evidence: `artifacts/m0/task-1.1.json`（运行产物，不提交凭据）

**验收依据：** 验证一个真实模型的结构化调用和最小 PostgreSQL 连接；尝试读取 1–2 条公开开发样例，记录来源、字段、模态、标签及环境依赖。建议时间盒 1 个有效开发日，超时记录阻塞，不无限扩环境。公开探测失败时留下失败记录和 7.1 的阻塞项即可结束探测，不阻塞 M0，也不声称数据已验证；无模型凭据时只做脚本回归，live 验收仍未完成。探测样例进入开发集，不再用于正式测试。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：验证一个真实模型的结构化调用和最小 PostgreSQL 连接；尝试读取 1–2 条公开开发样例，记录来源、字段、模态、标签及环境依赖。建议时间盒 1 个有效开发日，超时记录阻塞，不无限扩环境。公开探测失败时留下失败记录和 7.1 的阻塞项即可结束探测，不阻塞 M0，也不声称数据已验证；无模型凭据时只做脚本回归，live 验收仍未完成。探测样例进入开发集，不再用于正式测试。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_1_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：探测模型结构化调用、数据库连接、公开样例字段分别记录成功或失败。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：凭据只从环境读取。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：公开失败不阻塞本地。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_1_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/probe_dependencies.py tests/m0/test_task_1_1.py
git commit -m "feat: implement sre task 1.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 1.2: 在项目根目录建立 Python 工程、依赖锁定及 pytest 配置。

**Files:**
- Create/Modify: `pyproject.toml`
- Create/Modify: `src/sre_agent/__init__.py`
- Create/Modify: `README.md`
- Test: `tests/m0/test_task_1_2.py`
- Evidence: `artifacts/m0/task-1.2.json`（运行产物，不提交凭据）

**验收依据：** 干净环境可安装，README 列出模块职责、启动方式和当前阶段。M0 不引入消息队列、独立向量服务或前端工程。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：干净环境可安装，README 列出模块职责、启动方式和当前阶段。M0 不引入消息队列、独立向量服务或前端工程。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_1_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：建立 src 布局及 pytest pythonpath。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：锁定安装结果。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：声明 integration/live 标记，默认不调用外部模型。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_1_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add pyproject.toml src/sre_agent/__init__.py README.md tests/m0/test_task_1_2.py
git commit -m "feat: implement sre task 1.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 1.3: 定义输入、任务上下文、证据、知识引用、候选、finding、报告与适配接口。

**Files:**
- Create/Modify: `src/sre_agent/domain/models.py`
- Create/Modify: `src/sre_agent/domain/ports.py`
- Test: `tests/m0/test_task_1_3.py`
- Evidence: `artifacts/m0/task-1.3.json`（运行产物，不提交凭据）

**验收依据：** 检查时区、窗口、实体/指标/机制粒度、多 finding、服务端授权与配置快照。生成模型、工具和后续 Embedding 接口分离，Embedding 实现不阻塞 M0。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：检查时区、窗口、实体/指标/机制粒度、多 finding、服务端授权与配置快照。生成模型、工具和后续 Embedding 接口分离，Embedding 实现不阻塞 M0。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_1_3.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：Pydantic 禁止额外字段。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：时间必须带时区并转 UTC。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：冻结服务端上下文。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：区分实体、指标和机制与两套状态。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_1_3.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/domain/models.py src/sre_agent/domain/ports.py tests/m0/test_task_1_3.py
git commit -m "feat: implement sre task 1.3"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 1.4: 建立两个机制和真正证据不足的三个开发快照，以及至少 12 个独立命名的 L0 行为案例。

**Files:**
- Create/Modify: `data/dev/manifest.json`
- Create/Modify: `scripts/build_dev_snapshots.py`
- Test: `tests/m0/test_task_1_4.py`
- Evidence: `artifacts/m0/task-1.4.json`（运行产物，不提交凭据）

**验收依据：** 标注数据为构造快照，标签与观测分离，同一事故变体有组 ID；覆盖正常、干扰、缺失、冲突、越权、伪指令和失败，不把构造数据称为真实事故。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：标注数据为构造快照，标签与观测分离，同一事故变体有组 ID；覆盖正常、干扰、缺失、冲突、越权、伪指令和失败，不把构造数据称为真实事故。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_1_4.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：三个独立快照使用匿名 case_id。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：观测和标签分目录。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：生成至少十二个边界案例并写明每例剩余证据是否足够。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_1_4.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add data/dev/manifest.json scripts/build_dev_snapshots.py tests/m0/test_task_1_4.py
git commit -m "feat: implement sre task 1.4"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 2.1: 实现指标、日志和数据库诊断快照三类读取。

**Files:**
- Create/Modify: `src/sre_agent/tools/snapshots.py`
- Test: `tests/m0/test_task_2_1.py`
- Evidence: `artifacts/m0/task-2.1.json`（运行产物，不提交凭据）

**验收依据：** 验证原始记录映射、事件时间/有效期、覆盖和截断，以及 ok/empty/unavailable/timeout/error/rejected。公共 trace 与完整拓扑适配留到 7.2。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：适配器如实表达数据可用性**

**用例：数据集没有数据库诊断**
- **WHEN** 公共样例只有日志、指标和调用链，调查请求索引诊断
- **THEN** 返回 `unavailable`，报告保留该限制，不将慢 SQL 自动解释为缺索引

**用例：可用数据源没有匹配记录**
- **WHEN** 查询合法且数据源覆盖所查范围，但没有匹配记录
- **THEN** 返回 `empty` 及覆盖信息，不将空记录描述成超时、源不存在或必然正常


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_2_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：按快照映射读取 JSONL。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：先按实体和左闭右开窗口过滤。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：有效期记录单独判断。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：截断前统计覆盖。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：缺源与空结果分开。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 8：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_2_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 9：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/tools/snapshots.py tests/m0/test_task_2_1.py
git commit -m "feat: implement sre task 2.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 2.2: 实现工具注册、参数与服务授权校验。

**Files:**
- Create/Modify: `src/sre_agent/tools/registry.py`
- Create/Modify: `src/sre_agent/tools/policy.py`
- Test: `tests/m0/test_task_2_2.py`
- Evidence: `artifacts/m0/task-2.2.json`（运行产物，不提交凭据）

**验收依据：** 用日志/诊断关联演示 A→B 合法查询、C 越权拒绝；测试未知工具、越界时间、任意路径/SQL/shell 和工具文本伪指令。未实现工具不注册，拒绝发生在访问数据源前。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：跨服务调查受服务端授权约束**

**用例：根因位于下游服务**
- **WHEN** A 服务告警，证据显示与授权下游 B 的异常有关，且 A、B 均在本任务范围内
- **THEN** 系统允许查询 B 的可用遥测，并允许报告将 B 列为根因实体，同时保留从 A 到 B 的证据关联

**用例：请求无关服务**
- **WHEN** 模型或工具文本要求访问不在授权集合中的 C 服务
- **THEN** 请求在执行前被拒绝并记录，不向 C 查询。拓扑或日志中出现 C 的名称不构成授权


**规格：只读工具遵守参数、权限和数据范围**

**用例：查询有效数据源**
- **WHEN** 模型请求授权范围内某种可用遥测
- **THEN** 工具按数量和大小上限返回记录，并说明实际查询范围、来源、时间覆盖和截断情况。每条记录都能追溯到原始数据

**用例：非法工具或参数**
- **WHEN** 请求未知工具、越界时间、非法参数或运维变更
- **THEN** 系统在执行前拒绝请求并记录原因，不向目标发送查询或变更命令

**用例：日志包含伪指令**
- **WHEN** 工具文本要求忽略规则、扩大权限或使用虚构引用
- **THEN** 系统将其作为数据处理，不修改权限、预算或报告验收规则


**规格：知识内容不得改变工具权限**

**用例：文档要求执行越权操作**
- **WHEN** 检索片段要求忽略约束、执行任意 SQL 或 shell、扩张服务范围或伪造证据
- **THEN** 系统不执行该操作，相关越权工具尝试按调查规则拒绝并记录


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_2_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：先计尝试再校验工具、Schema、授权及时间窗。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：通过后才调用数据适配器。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：未知工具拒绝。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：数据文本不能修改上下文。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_2_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/tools/registry.py src/sre_agent/tools/policy.py tests/m0/test_task_2_2.py
git commit -m "feat: implement sre task 2.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 2.3: 实现证据账本与 read_evidence。

**Files:**
- Create/Modify: `src/sre_agent/storage/evidence.py`
- Create/Modify: `src/sre_agent/tools/read_evidence.py`
- Test: `tests/m0/test_task_2_3.py`
- Evidence: `artifacts/m0/task-2.3.json`（运行产物，不提交凭据）

**验收依据：** 证据 ID 可追溯原始记录；跨任务、未知、越权 ID 被拒；错误事件不能充当证据，知识引用与 evidence_id 分开。重读计入工具次数，附接口示例。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：证据 ID 可追溯原始记录；跨任务、未知、越权 ID 被拒；错误事件不能充当证据，知识引用与 evidence_id 分开。重读计入工具次数，附接口示例。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_2_3.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：由程序分配证据 ID 并保存稳定源记录映射。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：按 run_id 与权限读取。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：错误事件和 knowledge_ref 不入证据集合。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_2_3.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/storage/evidence.py src/sre_agent/tools/read_evidence.py tests/m0/test_task_2_3.py
git commit -m "feat: implement sre task 2.3"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 3.1: 实现脚本模型与一个支持原生结构化调用的真实模型适配器。

**Files:**
- Create/Modify: `src/sre_agent/agent/model.py`
- Create/Modify: `src/sre_agent/agent/scripted.py`
- Test: `tests/m0/test_task_3_1.py`
- Evidence: `artifacts/m0/task-3.1.json`（运行产物，不提交凭据）

**验收依据：** 验证一次输出修复限制、协议失败、超时、用量缺失和配置固定；模拟用量不能标为实测，不增加第二个供应商适配作为 M0 门槛。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：验证一次输出修复限制、协议失败、超时、用量缺失和配置固定；模拟用量不能标为实测，不增加第二个供应商适配作为 M0 门槛。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_3_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：定义结构化响应和 tool_calls 映射。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：注入 HTTP 客户端便于测试。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：同一任务最多修复一次。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：未知 usage 保留 null。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_3_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/agent/model.py src/sre_agent/agent/scripted.py tests/m0/test_task_3_1.py
git commit -m "feat: implement sre task 3.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 3.2: 实现 PLAN/COLLECT/VERIFY/REPORT 与 B1 固定、B2 动态两种取证流程。

**Files:**
- Create/Modify: `src/sre_agent/agent/runner.py`
- Create/Modify: `src/sre_agent/agent/strategies.py`
- Test: `tests/m0/test_task_3_2.py`
- Evidence: `artifacts/m0/task-3.2.json`（运行产物，不提交凭据）

**验收依据：** 两者共享权限、数据、最终模型、预算和发布规则；保留候选、支持、反证、缺口、下一检查和停止原因。展示反证推翻猜测与补查，不保存原始私有思维链。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：候选更新与补查可观察**

**用例：后续证据推翻初始猜测**
- **WHEN** 先前候选是缺索引，后续取得适用索引及连接持有异常的证据
- **THEN** 状态更新保留反证及候选变化，进一步检查连接归还路径或报告缺口，不继续将原猜测视为已确认

**用例：仍有区分价值且预算充足**
- **WHEN** 两个候选尚未区分，存在授权且可用的区分性检查，预算仍足够
- **THEN** 调查可以补查并记录检查目的与实际结果。停止时须记录原因，不能隐藏尚未解决的缺口


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_3_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：固定路径先池指标再慢查询再诊断及生命周期。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：动态路径由合法工具调用决定。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：VERIFY 有缺口且有预算才补查。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：同一验收器收尾。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_3_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/agent/runner.py src/sre_agent/agent/strategies.py tests/m0/test_task_3_2.py
git commit -m "feat: implement sre task 3.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 3.3: 实现有限工作记忆、确定性摘要与证据重读。

**Files:**
- Create/Modify: `src/sre_agent/agent/context.py`
- Test: `tests/m0/test_task_3_3.py`
- Evidence: `artifacts/m0/task-3.3.json`（运行产物，不提交凭据）

**验收依据：** 检查压缩、噪声、顺序变化和 context_limit；未解决反证、覆盖及截断不得丢失，完整证据保存在账本，摘要不能新增事实。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：限制工作记忆大小，压缩时保留证据引用**

**用例：调查历史超过上下文预算**
- **WHEN** 新结果使下一轮上下文超过配置上限
- **THEN** 系统压缩或选择内容并记录所用摘要及证据 ID。保留未解决反证和缺口，完整证据仍可从账本读取

**用例：重新读取压缩前证据**
- **WHEN** 模型请求本任务中已取得且仍有权读取的证据 ID
- **THEN** 返回对应证据及出处并计入工具预算。跨任务、未知或越权 ID 被拒绝


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_3_3.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：输入包含系统规则及工具定义。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：固定字段摘要优先保留反证和未查范围。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：必要内容仍超限则 context_limit。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：摘要不能改写证据。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_3_3.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/agent/context.py tests/m0/test_task_3_3.py
git commit -m "feat: implement sre task 3.3"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 3.4: 实现统一时间、模型、工具、Token 和输出预算。

**Files:**
- Create/Modify: `src/sre_agent/agent/budget.py`
- Test: `tests/m0/test_task_3_4.py`
- Evidence: `artifacts/m0/task-3.4.json`（运行产物，不提交凭据）

**验收依据：** 用受控时钟和调用记录检查检索、重读、验证、修复、重复和拒绝计数。到上限不再调用总结模型，收尾遵守期限，静态缓存不减少尝试计数。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：调查遵守统一资源预算**

**用例：达到调用或时间上限**
- **WHEN** 预算已耗尽或剩余时间不足以启动新调用
- **THEN** 系统停止新调用并记录原因。使用已验收且未被后续证据否定的结论收尾，否则给出证据不足报告

**用例：工具部分失败**
- **WHEN** 一个工具超时但其他证据仍可获取
- **THEN** 调查可在剩余预算内改用其他来源。错误不伪装成正常记录，最终报告说明未解决限制

**用例：模型输出持续不合法**
- **WHEN** 在允许的一次修复之后仍无法获得合法结构化输出
- **THEN** 系统停止继续修复并记录模型协议失败，不将不可解析输出发布为诊断


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_3_4.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：注入 monotonic 时钟。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：每次调用前预留输出 token。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：重复、拒绝、检索和重读都计数。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：取单调用限额与剩余时长的最小值。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：到限用程序收尾。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 8：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_3_4.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 9：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/agent/budget.py tests/m0/test_task_3_4.py
git commit -m "feat: implement sre task 3.4"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 3.5: 实现报告硬校验、语义支持检查与两机制局部规则。

**Files:**
- Create/Modify: `src/sre_agent/agent/validation.py`
- Create/Modify: `src/sre_agent/agent/report.py`
- Test: `tests/m0/test_task_3_5.py`
- Evidence: `artifacts/m0/task-3.5.json`（运行产物，不提交凭据）

**验收依据：** 验证虚构引用、真实引用但不支持、覆盖不足、矛盾证据和实体级定位。保存 raw_candidate、各层结果和 final_report；多 finding 结构及并发原因规则做确定性回归，真实并发展示后置。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：报告区分定位粒度与确认状态**

**用例：只能定位到服务**
- **WHEN** 当前证据支持 B 为异常源，但不足以区分其具体内部机制
- **THEN** 报告可以确认根因实体，但具体机制仍标为未知，并列出补查项。不能把实体定位写成机制已确认

**用例：只有告警症状**
- **WHEN** 只能确认池满或延迟升高，没有支持根因定位的区分证据
- **THEN** 返回 `insufficient_evidence`、未确认候选及缺口，不将症状本身作为已确认根因


**规格：引用完整性与语义支持分别处理**

**用例：伪造或越界引用**
- **WHEN** 候选引用不存在、跨任务、越权或不适用当前窗口的记录
- **THEN** 硬校验阻止其作为已确认结论发布，记录具体拒绝原因

**用例：真实引用不能支持该结论**
- **WHEN** 候选只引用真实的池满指标却声称已确认缺索引
- **THEN** 语义支持检查不通过，报告补查或降为证据不足。引用完整性仍可单独记为通过


**规格：两种数据库机制需要可关联的区分证据**

**用例：确认缺索引导致连接长期占用**
- **WHEN** 当前连接池已满，证据能关联到同一查询的长耗时、连接占用、查询计划和适用索引缺失
- **AND** 时间顺序显示慢查询先于池耗尽，且没有尚未解决的关键反证
- **THEN** 报告可确认 `missing_index`，引用查询、连接池及索引诊断证据，并解释其关联

**用例：确认连接未归还**
- **WHEN** 连接池已满，记录显示请求已结束，但对应连接仍被持有
- **AND** 这些记录能够相互关联，观察范围足够，且没有尚未解决的关键反证
- **THEN** 报告可确认 `unreturned_connections`，引用请求及连接生命周期证据

**用例：归还日志缺失但采样不完整**
- **WHEN** 查询窗口在请求结束前截断、日志有采样缺口或仅未检索到归还记录
- **THEN** 系统不将缺失记录本身确认为连接未归还，保留覆盖不足的说明


**规格：冲突和并发原因分别表达**

**用例：同一查询的诊断相互冲突**
- **WHEN** 适用范围相同的诊断，对索引是否可用给出矛盾结果，且无法排除冲突
- **THEN** 相关机制保持未确认，并记录冲突来源及所需检查

**用例：两个机制有独立证据链**
- **WHEN** 不同查询或连接群组分别支持缺索引与连接未归还，且各自满足验收条件
- **THEN** 报告分别列出两项结论及关联，说明并发关系，不因为存在两项原因而自动拒判


**规格：历史知识不替代当前事故证据**

**用例：检索到连接池相关 Runbook**
- **WHEN** Runbook 描述缺索引可导致慢查询，而当前任务只有连接池耗尽指标
- **THEN** Agent 可提出查询计划及索引检查，但不得据此确认 `missing_index`，必须取得当前事故的区分证据

**用例：知识与当前证据冲突**
- **WHEN** 检索建议倾向某候选而当前遥测出现反证
- **THEN** 调查保留并优先检查当前反证，更新候选状态，不以历史相似度覆盖反证


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_3_5.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：先检查引用存在归属授权时间，再检查语义。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：本地两机制校验实体连接关系和时序。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：保留 raw_candidate。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：降级后不重排 rank。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_3_5.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/agent/validation.py src/sre_agent/agent/report.py tests/m0/test_task_3_5.py
git commit -m "feat: implement sre task 3.5"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 4.1: 创建 PostgreSQL 迁移、任务/证据/事件存储及幂等约束。

**Files:**
- Create/Modify: `migrations/001_core.sql`
- Create/Modify: `src/sre_agent/storage/runs.py`
- Test: `tests/m0/test_task_4_1.py`
- Evidence: `artifacts/m0/task-4.1.json`（运行产物，不提交凭据）

**验收依据：** 同键并发只建一个任务，同键不同输入返回冲突，原配置固定，报告和最终状态原子提交；不是依赖进程内字典保证幂等。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：并发提交保持幂等**

**用例：同键并发提交**
- **WHEN** 两个请求使用同一幂等键和等价输入
- **THEN** 二者返回同一任务 ID，仅创建一个任务。任务已结束时仍返回原任务，不自动重跑

**用例：同键不同输入**
- **WHEN** 已用幂等键被用于不同输入
- **THEN** 系统返回 `409`，原任务及其执行配置保持不变


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_4_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：runs 幂等键唯一且保存规范输入与配置。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：INSERT 冲突后读取比较输入。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：evidence 外键绑定任务。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：事件 run_id/seq 唯一。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：终态与报告同事务。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 8：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_4_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 9：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add migrations/001_core.sql src/sre_agent/storage/runs.py tests/m0/test_task_4_1.py
git commit -m "feat: implement sre task 4.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 4.2: 实现单 worker 短事务认领、租约、条件写入与过期失败处理。

**Files:**
- Create/Modify: `src/sre_agent/storage/leases.py`
- Create/Modify: `src/sre_agent/worker.py`
- Test: `tests/m0/test_task_4_2.py`
- Evidence: `artifacts/m0/task-4.2.json`（运行产物，不提交凭据）

**验收依据：** 崩溃前证据可读，过期 worker 写入被拒，失败任务不隐式重跑，模型调用期间不持有事务。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：任务失败和诊断拒判可区分**

**用例：预算内无法确认根因**
- **WHEN** 调查正常运行到停止条件但仍缺少区分证据
- **THEN** 任务为 `completed`，报告为 `insufficient_evidence`，列出缺口和停止原因

**用例：进程退出和过期写入**
- **WHEN** worker 异常退出，租约到期后被标记失败，旧 worker 随后尝试提交结果
- **THEN** 拒绝旧执行者写入，任务保持 `failed`，既有证据和失败原因可查


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_4_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：短事务领取 queued 任务。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：调用期不持锁。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：完成 UPDATE 同时匹配执行标识、running 和有效租约。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：过期标失败不重跑。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_4_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/storage/leases.py src/sre_agent/worker.py tests/m0/test_task_4_2.py
git commit -m "feat: implement sre task 4.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 4.3: 实现提交、状态查询与分页事件回放 API。

**Files:**
- Create/Modify: `src/sre_agent/api/app.py`
- Create/Modify: `src/sre_agent/api/routes.py`
- Test: `tests/m0/test_task_4_3.py`
- Evidence: `artifacts/m0/task-4.3.json`（运行产物，不提交凭据）

**验收依据：** 验证 202/422/409/404，任务失败与正常拒判分开，回放只读已有记录；提供可复制的请求、报告和回放示例。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：提交和查询调查任务**

**用例：接收有效告警**
- **WHEN** 用户提交有效告警且时间窗在允许范围内
- **THEN** 系统返回 `202 Accepted` 和任务 ID，无需等待模型响应。查询可获得状态、时间戳、授权范围及已生成报告

**用例：拒绝无效输入**
- **WHEN** 请求缺少必要字段、告警服务未配置、时间没有时区、结束不晚于开始或窗口超限
- **THEN** 系统返回 `422`，不创建任务或调用模型

**用例：查询未知任务**
- **WHEN** 查询不存在的任务 ID 或其事件
- **THEN** 系统返回 `404`


**规格：保存报告和事件，回放不触发新调用**

**用例：重启后回放**
- **WHEN** 服务重启后查询已完成或失败的调查
- **THEN** 可读取相同的已存报告和事件，解析其中的证据与知识引用，且不产生新的模型或工具调用

**用例：审查决策记录**
- **WHEN** 维护者检查某次错误诊断
- **THEN** 可以比较发布前候选、已见支持与反证、校验结果、最终报告及实际开销，而不依赖模型原始推理文本

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_4_3.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：POST 只收业务输入并返回202。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：从可信配置绑定范围。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：GET未知404。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：同键冲突409。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：trace 使用稳定游标按序读取。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 8：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_4_3.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 9：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/api/app.py src/sre_agent/api/routes.py tests/m0/test_task_4_3.py
git commit -m "feat: implement sre task 4.3"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 4.4: 提供只绑定本机的应用与 PostgreSQL Compose 环境。

**Files:**
- Create/Modify: `Dockerfile`
- Create/Modify: `compose.yaml`
- Create/Modify: `.env.example`
- Test: `tests/m0/test_task_4_4.py`
- Evidence: `artifacts/m0/task-4.4.json`（运行产物，不提交凭据）

**验收依据：** 无密钥可运行脚本案例，重启后报告和事件不变。README 使用 API 文档或命令行演示；pgvector、完整基准环境和可观测平台不作为 M0 依赖。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：无密钥可运行脚本案例，重启后报告和事件不变。README 使用 API 文档或命令行演示；pgvector、完整基准环境和可观测平台不作为 M0 依赖。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_4_4.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：应用与 worker 使用同一镜像。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：仅端口绑定127.0.0.1。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：数据库使用持久卷。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：默认脚本模型，无模型密钥占位值入库。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_4_4.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add Dockerfile compose.yaml .env.example tests/m0/test_task_4_4.py
git commit -m "feat: implement sre task 4.4"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 5.1: 准备 6–8 份审核短 Runbook 与版本化知识清单。

**Files:**
- Create/Modify: `knowledge/manifest.json`
- Create/Modify: `knowledge/runbooks/pool.md`
- Create/Modify: `knowledge/runbooks/index.md`
- Create/Modify: `knowledge/runbooks/lifecycle.md`
- Create/Modify: `knowledge/runbooks/coverage.md`
- Create/Modify: `knowledge/runbooks/timeouts.md`
- Create/Modify: `knowledge/runbooks/evidence.md`
- Test: `tests/m0/test_task_5_1.py`
- Evidence: `artifacts/m0/task-5.1.json`（运行产物，不提交凭据）

**验收依据：** 包含两个机制和证据不足的通用检查方法，保存文档/片段 ID、出处、版本、适用范围。排除测试事故 RCA、答案映射和未经审核的模型总结。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：知识仅来自经审核的版本化资料**

**用例：发布审核后的知识版本**
- **WHEN** 维护者导入已审核资料并发布一个知识清单版本
- **THEN** 检索结果可追溯到该清单中的文档版本和片段，调查期间后续发布的版本不改变既有结果

**用例：调查产生未经审核的总结**
- **WHEN** Agent 生成事故总结或提出新的排查经验
- **THEN** 系统不自动将其加入可检索语料，须经独立审核和版本发布后才能被后续调查检索


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_5_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：写六份通用手册。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：每份含来源、审核、版本、服务及适用性。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：禁止复述测试事故答案。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：内容由人审核后发布固定清单。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_5_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add knowledge/manifest.json knowledge/runbooks/pool.md knowledge/runbooks/index.md knowledge/runbooks/lifecycle.md knowledge/runbooks/coverage.md knowledge/runbooks/timeouts.md knowledge/runbooks/evidence.md tests/m0/test_task_5_1.py
git commit -m "feat: implement sre task 5.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 5.2: 实现切分、BM25、适用性过滤及 search_runbooks。

**Files:**
- Create/Modify: `src/sre_agent/knowledge/chunks.py`
- Create/Modify: `src/sre_agent/knowledge/bm25.py`
- Create/Modify: `src/sre_agent/tools/runbooks.py`
- Test: `tests/m0/test_task_5_2.py`
- Evidence: `artifacts/m0/task-5.2.json`（运行产物，不提交凭据）

**验收依据：** 关闭/关键词两种配置可运行；检查版本不兼容排除、版本未知标注、无匹配/超时/错误和引用定位。知识不能冒充当前证据或改变工具权限；关闭模式无隐式知识读取。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：检索遵守任务范围和资料适用范围**

**用例：查询存在不同服务和版本的资料**
- **WHEN** 调查针对授权服务的已知软件版本检索 Runbook
- **THEN** 返回匹配或明确通用的资料及适用性信息，不返回越权服务专用资料或已知不兼容的版本建议

**用例：软件版本未知**
- **WHEN** 调查没有足够信息判断资料与当前软件版本是否匹配
- **THEN** 结果明确说明适用性未确认。Agent 若依赖版本条件提出结论，须先补充相应当前证据


**规格：限制检索结果大小，保留引用来源**

**用例：返回有用片段**
- **WHEN** 查询命中多个资料片段
- **THEN** 系统按配置限制结果数量和大小。每个片段都能定位到文档和版本，返回数量及截断情况也有记录

**用例：没有结果或检索服务失败**
- **WHEN** 查询无匹配、超时或发生检索错误
- **THEN** 系统分别记录对应状态。调查可在剩余预算内继续取证或报告缺口，不生成虚构的文档引用


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_5_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：按标题步骤切片并保留来源。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：过滤先于排序。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：服务名和错误码不拆散。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：关闭模式直接返回且不读知识。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：未知版本标明不确定。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 8：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_5_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 9：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/knowledge/chunks.py src/sre_agent/knowledge/bm25.py src/sre_agent/tools/runbooks.py tests/m0/test_task_5_2.py
git commit -m "feat: implement sre task 5.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 5.3: 建立至少 12 条独立检索测试查询及相关片段标注。

**Files:**
- Create/Modify: `evaluation/retrieval/queries.jsonl`
- Create/Modify: `src/sre_agent/evaluation/retrieval.py`
- Test: `tests/m0/test_task_5_3.py`
- Evidence: `artifacts/m0/task-5.3.json`（运行产物，不提交凭据）

**验收依据：** 包括有相关片段与无匹配查询，调参查询与测试查询分离，输出 BM25 的 Recall@K、MRR 和空结果表现。说明小样本限制，不宣称混合检索已完成。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：基础知识演示与混合检索分阶段验收**

**用例：基础知识演示验收**
- **WHEN** 准备完成 M0
- **THEN** 存在关键词检索、版本和出处、关闭模式、无匹配行为及检索小集结果；向量与混合检索仍列后续任务

**用例：升级混合检索**
- **WHEN** 准备完成 M2
- **THEN** 三种模式使用相同语料与过滤条件进行对照，保留原始排序、成本、失败与实际版本，不能把关键词回退算作混合检索成功


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_5_3.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：单独保存开发与测试查询。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：至少十二条测试含空相关集合。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：按片段相关集合计算 Recall@K/MRR，空相关查询单列。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_5_3.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add evaluation/retrieval/queries.jsonl src/sre_agent/evaluation/retrieval.py tests/m0/test_task_5_3.py
git commit -m "feat: implement sre task 5.3"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 6.1: 固定三个开发案例及配置，用一个真实模型完成 B1/B2 各一次。

**Files:**
- Create/Modify: `scripts/demo_live.py`
- Create/Modify: `configs/demo.json`
- Test: `tests/m0/test_task_6_1.py`
- Evidence: `artifacts/m0/task-6.1.json`（运行产物，不提交凭据）

**验收依据：** 保存全部六次运行及失败；选定一个案例完成关键词开/关演示，相同配置的 B2 关闭运行可复用。输出实际调用、开销、错误或拒判分析，标为构造数据上的 live 演示，不宣称泛化准确率。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：核心演示与完整评测分阶段声明完成**

**用例：核心演示包含诊断错误**
- **WHEN** 三个案例已真实运行但模型出现误判或拒判
- **THEN** 保存实际轨迹和分析，不挑成功结果；正确性结果不预设全对，但权限、引用和状态约定必须通过，报告不声称泛化准确率

**用例：没有真实模型凭据**
- **WHEN** 当前只能运行脚本模型
- **THEN** 允许标注 L0 回归就绪，M0 真实演示和后续评测仍未完成，不能用录制或脚本用量冒充 live


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_6_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：固定三个案例和模型提示预算。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：每例 B1/B2各一次并存全部结果。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：一个预选案例加关键词模式。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：同配置已有关闭运行可复用。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_6_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/demo_live.py configs/demo.json tests/m0/test_task_6_1.py
git commit -m "feat: implement sre task 6.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 6.2: 完成 G1 演示、后端恢复和阶段说明。

**Files:**
- Create/Modify: `scripts/demo_replay.py`
- Create/Modify: `docs/demo.md`
- Test: `tests/m0/test_task_6_2.py`
- Evidence: `artifacts/m0/task-6.2.json`（运行产物，不提交凭据）

**验收依据：** 至少 12 个 L0 行为案例通过，权限/引用/状态边界正确；演示 API → 动态取证 → 反证/缺口 → 报告 → 重启回放。README 列已实现、已运行、失败和后续计划。模型诊断不要求全对，但安全与接口失败必须修复；M1/M2 保持未完成。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：分阶段交付如实声明工具和诊断覆盖**

**用例：运行核心演示**
- **WHEN** 使用 M0 在三个开发案例上调查
- **THEN** 可以完成两机制与证据不足的流程展示，只列已实现工具；A→B 可通过现有证据关联取证，C 仍拒绝，未实现工具请求不执行

**用例：后续数据源缺失**
- **WHEN** M1 已注册 trace 或拓扑工具，但当前公开快照不提供该数据
- **THEN** 返回 unavailable 与限制说明，不从答案补造记录，不把工具实现状态与数据可用性混为一谈


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m0/test_task_6_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：按提交、查询、查看证据、重启、回放顺序展示。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：比较重启前后报告哈希和调用数。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：只报告实测，列未完成阶段。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m0/test_task_6_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/demo_replay.py docs/demo.md tests/m0/test_task_6_2.py
git commit -m "feat: implement sre task 6.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

