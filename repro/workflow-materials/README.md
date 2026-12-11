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

## 离线校验与重新下载

在工作树根目录执行；不需要 DeepSeek Key，也不会调用模型：

```powershell
D:\SREAgent\SREAgent\.venv\Scripts\python.exe scripts/acquire_workflow_sources.py --selection repro/workflow-materials/selection-v1.json --cache artifacts/workflow-evaluation/preparation/raw --verify-only
```

重新下载到一个新的缓存目录，去掉 `--verify-only`。脚本从固定版本取得文件树并校验内容；已完成文件可复用，未完成文件从头下载。已有文件摘要不符时拒绝继续，不覆盖为“通过”。

```powershell
D:\SREAgent\SREAgent\.venv\Scripts\python.exe scripts/acquire_workflow_sources.py --selection repro/workflow-materials/selection-v1.json --cache artifacts/workflow-evaluation/source-repeat
```

转换使用 `sre_agent.evaluation.ops_lite.export_case`，为每个候选传入 `raw/cases/<name>`、新目标目录和 `anonymous_case_id`。使用工作树 `src` 的代码；共享 Python 环境的 editable 安装可能仍指向原仓库，不能据此误用旧转换器。

## 尚需完成

1. 补齐旧匿名案例的来源映射或提供足以排除历史接触的其他证据；保留当前候选及所有不合格结论。
2. 审核实际观测和可用能力，将验收组按单领域、跨领域、证据不足／能力缺失、反证误导各 2 组落实。三个系统不等于三个诊断领域，多个服务也不自动构成跨领域闭环。
3. 独立审核正确答案、必要支持集、等效支持、反证、可判性及允许结论的粒度。上游注入类型不能直接当作遥测足以证明的精确机制。
4. 完成运行与评分隔离探针，再冻结实际对照位置、指南消融、预算和本批授权。正式协议继续为 draft / not_run。
