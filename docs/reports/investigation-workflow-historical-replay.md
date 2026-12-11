# P1 历史候选与账本回放

2026-12-10 已对同一份冻结材料分别运行基线 `be00a1f` 和重构代码中的 `scripts/replay_frozen_stages.py`。模型调用和工具调用均为 0；比较完整 JSON，不仅比较最终状态。

| 历史账本 | 位置数 | 基线与当前完整回放结果差异 |
|---|---:|---:|
| `repro/evaluation-ledgers/connection-lifecycle-v4.sqlite` | 2 | 0 |
| `repro/evaluation-ledgers/holdout-baseline-v3.sqlite` | 4 | 0 |
| `repro/evaluation-ledgers/holdout-feedback-v3.sqlite` | 4 | 0 |
| 合计 | 10 | 0 |

比较内容包括 slot、case、method、保存状态、独立重评分及阶段证据漏斗。全部历史保存状态为 `completed`；这不代表全部判断正确，原评分和失败原因均原样保留。历史输入缺失仍为 `not_recorded`，没有据工具结果补造模型看到的材料。

冻结 SQLite 文件指纹取自并核对 `repro/evaluation-ledgers/metadata.json`。运行材料来自原工作区 `D:/SREAgent/SREAgent` 中未随 Git 跟踪的 `artifacts/m2/frozen-inputs`，同一来源同时供两套代码只读使用。两份完整结果保存在本地被忽略的 `artifacts/workflow-history/baseline.json` 和 `current.json`；该目录缺失时可以按下述过程重新生成。

复现过程：

1. 使用 `git archive be00a1f src scripts -o .pytest-tmp/baseline.zip` 导出基线，并解压到 `.pytest-tmp/baseline-source`。
2. 以基线 `src` 为 `PYTHONPATH`，运行导出脚本，传入 `--root D:/SREAgent/SREAgent --output artifacts/workflow-history/baseline.json`。
3. 以当前 `src` 为 `PYTHONPATH`，用当前脚本对同一 root 生成 `current.json`。
4. 比较两份 JSON 的完整解析对象：相等，差异位置清单为空。

另由 `test_workflow_baseline.py` 和 `test_runtime_profile.py` 核验 B1/B2 及旧 profile 的独立加载、冻结指纹和能力配置。此回放只证明已有冻结轨迹的兼容性；新的调查策略效果须使用另行冻结的独立验收材料。

2026-12-11 在新增 `business-policy-v2` 与显式阶段检查后重新运行当前回放，与同一基线完整输出仍相等，10 个位置的差异清单为空。
