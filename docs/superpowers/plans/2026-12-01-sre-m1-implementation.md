# SRE M1 Implementation Plan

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
| 7.1 | `scripts/download_public.py`, `data/public/manifest.json` | 固定来源版本哈希许可 |
| 7.2 | `src/sre_agent/tools/public_data.py`, `src/sre_agent/tools/traces.py`, `src/sre_agent/tools/topology.py` | 先适配5–10条开发案例 |
| 7.3 | `scripts/split_cases.py`, `evaluation/public/split.json` | 在看成绩前按原事故/注入配置/重复采集分组 |
| 7.4 | `scripts/export_blind.py`, `compose.evaluation.yaml` | 观测输出到只读目录，答案映射独立挂载给评分器 |
| 7.5 | `src/sre_agent/evaluation/labels.py`, `evaluation/public/label_schema.json` | 每例显式声明标签层级和来源 |
| 8.1 | `src/sre_agent/evaluation/baselines.py`, `scripts/run_baro.py` | 本地规则只读同样快照 |
| 8.2 | `src/sre_agent/evaluation/scoring.py`, `src/sre_agent/evaluation/statistics.py` | 只取 supported findings按rank排序后去重 |
| 8.3 | `src/sre_agent/evaluation/batch_budget.py`, `evaluation/public/run_manifest.json` | 固定模型提示知识与至少10条消融子集 |
| 8.4 | `scripts/evaluate_public.py`, `docs/reports/m1.md` | 对完整固定集执行B1/B2，保留错误与费用 |

## 实施顺序

先完成本阶段前置阶段；同阶段按下列顺序推进。1.1 为依赖探测，不依赖项目安装；探测失败按规格记录，1.2 起先完成工程基础。M2 的真实实验使用隔离环境，不能指向用户业务数据库。

### Task 7.1: 固定 RCAEval RE2-OB 版本，提供下载、校验及数据清单。

**Files:**
- Create/Modify: `scripts/download_public.py`
- Create/Modify: `data/public/manifest.json`
- Test: `tests/m1/test_task_7_1.py`
- Evidence: `artifacts/m1/task-7.1.json`（运行产物，不提交凭据）

**验收依据：** 清单含来源、许可、哈希、取得方式、磁盘与运行环境要求；按需依赖，不引入全部基准方法；大文件和密钥不提交仓库。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：清单含来源、许可、哈希、取得方式、磁盘与运行环境要求；按需依赖，不引入全部基准方法；大文件和密钥不提交仓库。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m1/test_task_7_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：固定来源版本哈希许可。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：下载失败可续传但不跳校验。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：不提交大文件。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：记录独立环境依赖，避免全装基准方法。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m1/test_task_7_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/download_public.py data/public/manifest.json tests/m1/test_task_7_1.py
git commit -m "feat: implement sre task 7.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 7.2: 用 5–10 条开发案例适配公开指标、日志、trace 及可获得拓扑。

**Files:**
- Create/Modify: `src/sre_agent/tools/public_data.py`
- Create/Modify: `src/sre_agent/tools/traces.py`
- Create/Modify: `src/sre_agent/tools/topology.py`
- Test: `tests/m1/test_task_7_2.py`
- Evidence: `artifacts/m1/task-7.2.json`（运行产物，不提交凭据）

**验收依据：** 时间、实体和原始记录可追溯；同一工具格式适配公开数据，缺失模态/诊断返回 unavailable，不从标签生成特征。补齐跨服务和多模态检查。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：保留数据来源，转换过程不使用答案**

**用例：适配公开遥测**
- **WHEN** 把公开日志、指标、调用链或拓扑转换为统一工具数据
- **THEN** 可从转换后记录追溯到原始记录，缺少的数据类型被明确标注，转换过程无需访问评分答案

**用例：原始数据没有细粒度诊断**
- **WHEN** 数据仅标注某服务的慢 SQL，未给出索引缺失诊断
- **THEN** 不生成 `missing_index` 标准答案或索引证据，只在已有标签粒度上评分


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m1/test_task_7_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：先适配5–10条开发案例。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：转换保留原记录映射。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：新工具复用授权入口。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：缺少拓扑或诊断返回 unavailable。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m1/test_task_7_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/tools/public_data.py src/sre_agent/tools/traces.py src/sre_agent/tools/topology.py tests/m1/test_task_7_2.py
git commit -m "feat: implement sre task 7.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 7.3: 固定至少 30 条公开测试案例、事故组与纳入排除规则。

**Files:**
- Create/Modify: `scripts/split_cases.py`
- Create/Modify: `evaluation/public/split.json`
- Test: `tests/m1/test_task_7_3.py`
- Evidence: `artifacts/m1/task-7.3.json`（运行产物，不提交凭据）

**验收依据：** 目标 30–50 条，覆盖实际存在的多个服务/故障类型；开发/测试事故组不重叠，同时报告案例与独立组数。重复采集和噪声变体不扩充独立样本量。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：先确定公开测试集，再查看模型成绩**

**用例：固定公开测试集**
- **WHEN** 适配开发完成并准备首次正式评测
- **THEN** 发布案例清单、纳入及排除规则、各类型分布和事故组映射，测试案例所属组与开发案例组不重叠

**用例：案例失败或表现不好**
- **WHEN** 已固定案例运行失败、诊断错误或模型拒判
- **THEN** 结果仍保留在对应分母。如发现数据损坏，只能按预先规则处理并公布排除清单及新数据版本，不根据模型成绩换题


**规格：同一事故的案例按组隔离**

**用例：同一基础事故生成多个变体**
- **WHEN** 同一事故经过添加噪声、删除某类数据、调整顺序或重新采集，得到多个版本
- **THEN** 各版本留在同一划分，标注共同组 ID，不作为相互独立的泛化证据

**用例：同一案例多次调用模型**
- **WHEN** 对一条测试案例多次运行模型
- **THEN** 分别记录运行次数和结果差异，独立案例数及事故组数不增加


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m1/test_task_7_3.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：在看成绩前按原事故/注入配置/重复采集分组。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：同组不能跨分区。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：固定至少30条测试及数量分布，不用噪声变体凑数。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m1/test_task_7_3.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/split_cases.py evaluation/public/split.json tests/m1/test_task_7_3.py
git commit -m "feat: implement sre task 7.3"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 7.4: 接入或实现盲化导出、运行/评分隔离及知识泄漏检查。

**Files:**
- Create/Modify: `scripts/export_blind.py`
- Create/Modify: `compose.evaluation.yaml`
- Test: `tests/m1/test_task_7_4.py`
- Evidence: `artifacts/m1/task-7.4.json`（运行产物，不提交凭据）

**验收依据：** 原始故障命名路径、答案字段/映射、测试 RCA 不能被运行时访问；合法服务关联保留。任一隔离失败时不启动正式评测。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：知识库不能包含测试事故的答案**

**用例：资料包含测试事故的复盘答案**
- **WHEN** 构建知识清单发现某资料来自测试事故或其同一事故的复述资料
- **THEN** 该资料不进入评测知识版本，清单记录排除原因，评测流程检查运行时只能读取批准版本

**用例：使用通用排查知识**
- **WHEN** 资料说明数据库连接池原理和通用检查步骤，且不关联测试事故答案
- **THEN** 允许按适用范围检索，并将语料来源和版本纳入评测清单


**规格：运行环境不能接触评测答案**

**用例：数据目录包含根因名称**
- **WHEN** 原始案例目录或元数据编码故障服务及类型
- **THEN** 先生成盲化任务导出及独立评分文件，运行环境只读取盲化数据，工具结果不暴露原始答案路径

**用例：验证知识和标签隔离**
- **WHEN** 启动正式评测
- **THEN** 检查挂载范围、可用工具和知识清单。评分文件及测试事故 RCA 不进入模型可访问范围


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m1/test_task_7_4.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：观测输出到只读目录，答案映射独立挂载给评分器。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：匿名路径不用符号链接暴露源路径。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：检查知识与日志返回没有答案元数据。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m1/test_task_7_4.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/export_blind.py compose.evaluation.yaml tests/m1/test_task_7_4.py
git commit -m "feat: implement sre task 7.4"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 7.5: 固定标签粒度并生成独立评分输入。

**Files:**
- Create/Modify: `src/sre_agent/evaluation/labels.py`
- Create/Modify: `evaluation/public/label_schema.json`
- Test: `tests/m1/test_task_7_5.py`
- Evidence: `artifacts/m1/task-7.5.json`（运行产物，不提交凭据）

**验收依据：** 服务、指标、机制、语义、可判性各自注明适用集合。缺标签 N/A，慢 SQL 不自动映射为缺索引。记录分组不足等限制。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

输入与预期：服务、指标、机制、语义、可判性各自注明适用集合。缺标签 N/A，慢 SQL 不自动映射为缺索引。记录分组不足等限制。

- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m1/test_task_7_5.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：每例显式声明标签层级和来源。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：缺指标/机制/语义标记不可评分。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：独立可判标签不由Agent本次表现生成。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：复测并保留结果。**

```powershell
python -m pytest tests/m1/test_task_7_5.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 7：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/evaluation/labels.py evaluation/public/label_schema.json tests/m1/test_task_7_5.py
git commit -m "feat: implement sre task 7.5"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 8.1: 补 B0-local 规则基线、适用 BARO 参照，并复核 B1/B2 公平性。

**Files:**
- Create/Modify: `src/sre_agent/evaluation/baselines.py`
- Create/Modify: `scripts/run_baro.py`
- Test: `tests/m1/test_task_8_1.py`
- Evidence: `artifacts/m1/task-8.1.json`（运行产物，不提交凭据）

**验收依据：** B1/B2 的权限、数据、模型、预算、发布和早停条件相同；传统方法输入/协议差异单列，不将局部数据库规则称为公共通用定位器。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：通过基线比较取证策略和模型的作用**

**用例：比较固定和动态取证**
- **WHEN** 在同一批案例上对照固定流程与动态 Agent
- **THEN** 二者使用相同最终判断模型及设置、可访问数据、授权、总预算、输出契约和发布规则。动态规划的额外调用计入成本

**用例：比较非模型基线**
- **WHEN** 运行本地两种数据库机制的纯规则流程及公开传统定位方法
- **THEN** 分别在适用数据上报告结果，不把局部规则冒充通用定位器。传统方法若采用不同输入或官方协议，结果单独列示并说明差异

**用例：基线提前停止**
- **WHEN** 固定或动态流程满足预先定义的证据就绪条件
- **THEN** 两者可按同一条件提前停止，条件不能读取评分标准答案。不要求基线执行无必要检查以制造延迟差距


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m1/test_task_8_1.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：本地规则只读同样快照。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：公共BARO按固定协议适配。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：比较前核对数据权限模型预算。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：异协议独立出表。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m1/test_task_8_1.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/evaluation/baselines.py scripts/run_baro.py tests/m1/test_task_8_1.py
git commit -m "feat: implement sre task 8.1"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 8.2: 实现独立离线评分和逐例结果保存。

**Files:**
- Create/Modify: `src/sre_agent/evaluation/scoring.py`
- Create/Modify: `src/sre_agent/evaluation/statistics.py`
- Test: `tests/m1/test_task_8_2.py`
- Evidence: `artifacts/m1/task-8.2.json`（运行产物，不提交凭据）

**验收依据：** 用已知小样本检查最终预测提取、分母、failed、N/A、拒判、错误确认、引用、等效证据组、P95、缺失成本及重复聚合。重评分不调用模型，校验通过不当作标准答案。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：按已有标签评分，不凭空判定案例不可判**

**用例：使用 RCAEval 定位标签**
- **WHEN** 案例只提供根因服务及可用的根因指标标签
- **THEN** 按所固定官方协议报告适用的服务及指标 AC@k，并说明失败与拒判处理。不据此生成机制级或因果链准确率

**用例：只检查过根因服务**
- **WHEN** 调查曾查询标准答案中指定的服务但最终定位或论证错误
- **THEN** 查询覆盖只能计为检查行为，不能计为定位成功或语义证据支持成功

**用例：正确候选未通过发布校验**
- **WHEN** 排序候选包含标准答案中指定的服务，但该候选未成为 supported finding，而另一个错误结论获准发布
- **THEN** 最终定位只评分已发布结论，不能借被拒候选计为命中。原始候选成绩单独列示

**用例：判断不可判案例**
- **WHEN** 需要评价正确拒判
- **THEN** 只使用已经标为不可判的案例：在给定权限和时间窗内，即使用上全部可用证据，也无法得出结论。Agent 没找到已有证据，不算正确拒判


**规格：评分独立于发布规则并允许等效证据**

**用例：发布通过但语义错误**
- **WHEN** 某结论引用有效且被发布，但独立标注证明证据不支持该结论
- **THEN** 评分仍记录语义支持失败和错误确认，保留原始候选及发布校验结果以定位原因

**用例：使用不同但等效的证据**
- **WHEN** 调查引用的证据组合不同于单一示范路径，但符合标注的另一组有效支持条件
- **THEN** 不因证据 ID 不同而自动判错，并保留采用的支持集合及评分版本


**规格：说明指标分母和缺失数据**

**用例：统计定位与拒判**
- **WHEN** 评测包含已标注可判、不可判及执行失败案例
- **THEN** 定位以全部适用定位标签案例为分母，拒判与失败未命中仍保留。正确拒判以已标注不可判案例为分母，执行失败不进入正确拒判分子

**用例：子集有多次重复运行**
- **WHEN** 全量集合为 30 条，消融共同子集为 10 条且各配置重复运行 3 次
- **THEN** 子集按 10 条案例统计，不能当成 30 条案例或 30 个独立样本
- **AND** 每例的 3 次运行都参与计算，包括失败。先求每例均值，再对 10 条案例等权平均
- **AND** 保留每次结果及多次运行之间的差异

**用例：统计错误确认**
- **WHEN** 报告存在已确认但错误或证据不足的结论
- **THEN** 同时给出错误确认占所有适用案例及占已确认案例的比例，并区分定位错误与语义不支持，缺少标注时不假定正确

**用例：统计用量与延迟**
- **WHEN** 供应商返回部分用量或某次运行失败
- **THEN** 记录所有已发生调用的已知 token、检索与 embedding 成本、工具次数和耗时。缺失用量标为缺失而非零，P95 注明样本量、计算口径及失败处理


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m1/test_task_8_2.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：只取 supported findings按rank排序后去重。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：failed预测空。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：零分母N/A。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：nearest-rank P95包含已启动失败。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：评分不调用模型。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 8：复测并保留结果。**

```powershell
python -m pytest tests/m1/test_task_8_2.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 9：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/evaluation/scoring.py src/sre_agent/evaluation/statistics.py tests/m1/test_task_8_2.py
git commit -m "feat: implement sre task 8.2"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 8.3: 完成 G2 清单与批次成本控制。

**Files:**
- Create/Modify: `src/sre_agent/evaluation/batch_budget.py`
- Create/Modify: `evaluation/public/run_manifest.json`
- Test: `tests/m1/test_task_8_3.py`
- Evidence: `artifacts/m1/task-8.3.json`（运行产物，不提交凭据）

**验收依据：** 测前固定模型、提示、预算、知识、基线协议和至少 10 条 M2 分层子集；根据开发用量固定 max_runs、max_total_cost、计价日期及币种。测试超限停止、未知费用保守上界和按固定清单恢复，不删除失败或事后改分母。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：批量真实评测遵守固定成本上限**

**用例：预算在批次中耗尽**
- **WHEN** 达到运行次数或费用上限
- **THEN** 停止新增调用并保存全部已运行结果，报告批次未完成；恢复只补固定清单未执行部分，重复执行使用新运行标识


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m1/test_task_8_3.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：固定模型提示知识与至少10条消融子集。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：每次运行前预留保守费用。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：超过总金额或次数即停止。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：续跑仅补未执行项。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m1/test_task_8_3.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add src/sre_agent/evaluation/batch_budget.py evaluation/public/run_manifest.json tests/m1/test_task_8_3.py
git commit -m "feat: implement sre task 8.3"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

### Task 8.4: 在完整固定公开集运行一个真实模型的 B1/B2 及适用传统参照，发布 M1 报告。

**Files:**
- Create/Modify: `scripts/evaluate_public.py`
- Create/Modify: `docs/reports/m1.md`
- Test: `tests/m1/test_task_8_4.py`
- Evidence: `artifacts/m1/task-8.4.json`（运行产物，不提交凭据）

**验收依据：** 每例有结果或失败，保存调用与费用；输出服务/指标定位、覆盖、错误、延迟和至少一个失败分析。批次未跑完即标未完成；公共语义标签不足时 N/A，不妨碍如实发布已有定位结果。

- [ ] **Step 1：建立可失败的行为用例。** 将下述验收情景逐一转成测试，固定输入和预期输出；测试调用真实模块入口，外部模型用可控响应替身，存储并发必须使用真实测试数据库。数据准备或真实实验任务先检查清单/文件缺失会失败，不写恒真断言。

**规格：真实模型结果是 V1 必需交付**

**用例：发布真实模型结果**
- **WHEN** 准备宣布 V1 实现验收完成
- **THEN** 存在固定测试集上的真实调用记录、包含失败的逐例结果和重复运行统计，检索消融子集及配置在观察结果前已确定

**用例：只有无密钥回归**
- **WHEN** 当前只能运行假模型或已有事件回放
- **THEN** 可验收相应 L0 行为，但真实模型评测任务仍保持未完成，不发布虚构准确率、成本或改进幅度


- [ ] **Step 2：运行定向检查并确认失败位置。**

```powershell
python -m pytest tests/m1/test_task_8_4.py -v
```

预期：新增功能未实现导致 FAIL；若是依赖或数据库不可用，先修环境，不把环境异常当作有效红灯。

- [ ] **Step 3：对完整固定集执行B1/B2，保留错误与费用。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 4：运行传统参照。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 5：逐例结果全部可追溯。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 6：未跑完报告未完成，不更换失败案例。** 完成这一行为后立即运行该任务的定向检查，再推进下一行为。

- [ ] **Step 7：复测并保留结果。**

```powershell
python -m pytest tests/m1/test_task_8_4.py -v
```

预期：上述情景全部 PASS；真实模型任务另外保存 live 轨迹和用量，测试替身通过不能替代真实运行。若预算、数据或凭据不足，保持该任务未完成并记录阻塞。

- [ ] **Step 8：核对验收并提交本任务文件。** 更新 OpenSpec 对应复选框前核对产物与验收，保留其他任务状态。

```powershell
git add scripts/evaluate_public.py docs/reports/m1.md tests/m1/test_task_8_4.py
git commit -m "feat: implement sre task 8.4"
```

数据与实验产物只提交可公开清单、脚本和脱敏摘要；如果清单含私密来源，先脱敏再提交。

