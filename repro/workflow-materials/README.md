# 新工作流评测材料准备

2026-12-11。已固定公开来源、候选名单并下载 14 个事故候选：6 个开发候选、8 个验收候选，来自 Hotel Reservation、OpenTelemetry Demo、TrainTicket。**候选不是已经审核通过的独立验收组**，不据此勾选任务 7.2–7.7。

## 已保存什么

| 文件 | 用途 |
|---|---|
| `source-manifest.jsonl`、`upstream-README.md` | ops-lite 固定版本的完整来源索引及上游说明。上游标签由故障注入与自动化审核产生，不能替代本项目的独立证据审核。 |
| `selection-v1.json` | 下载前冻结的候选、分组、种子、270 份历史文件摘要和已匹配来源。 |
| `source-files.json` | 196 个源文件的上游 Git/LFS 摘要、大小及用途，绑定候选清单摘要。 |
| `acquisition-audit.json` | 14 例、196 文件、40,905,632 字节下载校验记录；模型调用 0。 |
| `history-review.json` | 后续发现的旧匿名案例映射缺口；候选独立性尚未证明。 |
| `history-recovery-v2.json`、`history-source-files-v2.json` | 后续用完整trace哈希恢复external-002至006；external-001仍未恢复。 |
| `view-plan-v1.json`、`view-audit-v1.json` | 8个原事故组的四类审核输入；407/410为307/310的统一指标能力视图，不增加事故组数。 |
| `independent-review/` | 独立AI原始证据审核、原始行引用与哈希核验；不是人工盲审。 |
| `export-v1-failure.json` | 首次导出在 external-311 的微秒日志处失败，保留 11 个完成项及部分输出。 |
| `export-v2-audit.json` | 修复时间单位转换后，14 例匿名导出的文件摘要。 |
| `structural-audit.json` | 逐记录类型、实体、时间窗、阶段及 ID 唯一性核验；不含效果评分。 |

本机大文件位于 `artifacts/workflow-evaluation/preparation/`，未加入 Git：

- `raw/cases/`：原始 Parquet 与四类隔离元数据。**该目录含答案，不可挂载给 Agent。**
- `bundle-v1/`：第一次导出的失败现场，不作为可运行输入。
- `bundle-v2/observations/`：匿名观测和授权清单，约 2.50 GB（观测与答案合计）。
- `bundle-v2/answers/`：上游标签投影和来源映射，独立审核尚未完成。

文件夹分离只证明导出布局；尚未执行本批的容器／进程挂载隔离探针，也没有向模型提交这些材料。

## 选择规则与历史限制

固定来源为 `anon-ops/ops-lite` 的 `581eba39d0bfd2d397eded6cd7cbe3303255521a`，索引含 455 例。按照系统、必要根因服务集合和必要故障类型集合保守分组；同配置的重复采集不重复计组。筛选单一必要根因，以 `SHA256(investigation-workflow-materials-v1:来源名)` 排序，轮流从各系统选择，先 6 个开发候选，再 8 个验收候选。没有查看模型成绩，也没有按可确认程度换题。

初次扫描原工作区的 artifacts/evaluation/docs 及本工作树 repro，共 270 份文本文件、1,713,427,901 字节，找到 3 个明确上游来源，排除了相应故障配置。该扫描没有证明其余材料从未被使用。

随后检查旧 OpenSpec，发现 external-001–006 曾参与开发或模型实验。第一次仅比较LF答案未恢复映射，原记录保留。继续核对Windows CRLF及完整遥测后，已由冻结trace文件哈希恢复002–006，详见 `history-recovery-v2.json`；001仍缺记录。开发候选304与旧005配置重叠，已登记，不用作新验收组。8个验收候选的全部独立性尚未证明，不能仅凭无名称匹配将 `history_checked` 设为true。`selection-v1.json`保留下载前的原选择过程。

## 在另一台 Windows 机器重建观测包

先在原机器上传 `refactor-investigation-workflow` 分支。另一台机器需 Python 3.12+、能访问公开 Hugging Face 数据集，并预留至少 4 GB 空间。下列命令在 **PowerShell** 中逐段执行；不会调用 DeepSeek，也不需要 API Key。

1. 获取代码及 Python 依赖：

   ```powershell
   git clone --branch refactor-investigation-workflow https://github.com/obuchishin-baby/SREAgent.git
   Set-Location .\SREAgent
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e . pyarrow
   ```

2. 下载固定版本的 14 例、196 个源文件；下载器校验上游哈希。网络中断后可原命令重试，已校验的完整文件会复用，未完成文件从头下载：

   ```powershell
   .\.venv\Scripts\python.exe scripts/acquire_workflow_sources.py `
     --selection repro/workflow-materials/selection-v1.json `
     --cache artifacts/workflow-evaluation/preparation/raw
   ```

   成功时输出 `"status": "verified"`、`"cases": 14`、`"files": 196`。以后只需复核本机缓存时，可在同一命令末尾加 `--verify-only`。`raw/` 含原始标签与注入记录，不能作为 Agent 的输入。

3. 用**当前分支的**转换代码生成匿名观测；不要指向另一份旧仓库的 editable 安装。输出目录必须尚不存在：

   ```powershell
   $env:PYTHONPATH = (Resolve-Path .\src).Path
   @'
   import json
   from pathlib import Path
   from sre_agent.evaluation.ops_lite import export_case

   base = Path('artifacts/workflow-evaluation/preparation')
   selection = json.loads(Path('repro/workflow-materials/selection-v1.json').read_bytes())
   for case in selection['candidates']:
       export_case(base / 'raw/cases' / case['name'],
                   base / 'bundle-v2', case['anonymous_case_id'])
       print(case['anonymous_case_id'])
   '@ | .\.venv\Scripts\python.exe -
   ```

   应依次出现 `external-300` 至 `external-313`。若导出中断，保留部分目录排查；恢复时换一个全新的输出目录，并将下一步的 `--source` 改为该新目录的 `observations/`。同名目录中的已生成案例会被转换器拒绝覆盖。

4. 核对导出文件与本次冻结记录逐字节一致。命令在 Windows 上使用相同代码及依赖预期通过；若跨系统生成造成换行或序列化差异，应保留差异记录并核实，不能跳过哈希核验：

   ```powershell
   @'
   import hashlib, json
   from pathlib import Path

   bundle = Path('artifacts/workflow-evaluation/preparation/bundle-v2')
   audit = json.loads(Path('repro/workflow-materials/export-v2-audit.json').read_bytes())
   for item in audit['files']:
       path = bundle / item['path']
       with path.open('rb') as stream:
           actual = hashlib.file_digest(stream, 'sha256').hexdigest()
       if actual != item['sha256']:
           raise SystemExit(f'摘要不一致：{path}')
   print(f"导出校验通过：{len(audit['files'])} 个文件")
   '@ | .\.venv\Scripts\python.exe -
   ```

5. 构建四类审核使用的 8 个视图，保留 6 个完整输入，并对原事故 307、310 形成仅有指标的 407、410：

   ```powershell
   .\.venv\Scripts\python.exe scripts/build_workflow_review_views.py `
     --source artifacts/workflow-evaluation/preparation/bundle-v2/observations `
     --plan repro/workflow-materials/view-plan-v1.json `
     --output artifacts/workflow-evaluation/review-views-v1
   ```

   成功时输出 `"groups": 8`。`source hash mismatch` 表示上一阶段内容与冻结输入不同，应先核对导出。评测运行端仅可读取所需的 `observations/`；`bundle-v2/answers/`、`review-views-v1/answers/` 以及 `raw/` 都是评分或来源审核材料。

如需省去下载与转换，也可以从原机器复制整个 `artifacts/workflow-evaluation/preparation/bundle-v2/` 和 `artifacts/workflow-evaluation/review-views-v1/`，再执行第 4 步及视图审计文件的哈希核对。普通 Git push 不包含这些大文件。

## 尚需完成

1. 补齐旧匿名案例的来源映射或提供足以排除历史接触的其他证据；保留当前候选及所有不合格结论。
2. 审核实际观测和可用能力，将验收组按单领域、跨领域、证据不足／能力缺失、反证误导各 2 组落实。三个系统不等于三个诊断领域，多个服务也不自动构成跨领域闭环。
3. 独立审核正确答案、必要支持集、等效支持、反证、可判性及允许结论的粒度。上游注入类型不能直接当作遥测足以证明的精确机制。
4. 完成运行与评分隔离探针，再冻结实际对照位置、指南消融、预算和本批授权。正式协议继续为 draft / not_run。
