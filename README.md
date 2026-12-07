# SRE On-Call Agent

M0 的 G1 演示与 Compose 重启回放（4.4）已通过。已验证只读证据链、报告校验、DeepSeek 的 B1/B2 演示矩阵，以及原生和容器 PostgreSQL 的持久化回放。见 [演示和复现](docs/demo.md)。

M1 的 60 个模型运行位置与 M2 的 120 个重复评测位置均已完成。M1 和 M2 均未发布支持性定位，BARO 参照和独立评分已保留。详见 [M1 评测报告](docs/reports/m1.md)、[M2 消融结果](docs/reports/m2.md) 和 [Docker 故障切换](docs/docker-acceptance.md)。

API 提交与重启回放见[演示步骤](docs/demo.md#提交查看证据和回放)。M2 可从已保存的结果离线重评分及比较发布校验前后，下例使用本机已导出的答案和 B1 结果：

```powershell
.\.venv\Scripts\python.exe -m sre_agent.evaluation.scoring --case-manifest evaluation/public/ablation_manifest_v2.json --repeats 3 --labels artifacts/m1/public-test-desktop-1203/answers/labels.json --results artifacts/m2/public-ablation-results-v2/B1.jsonl --compare-validation
```

## 本地安装

需要 Python 3.12 或更新版本及 uv。在项目根目录运行：

```powershell
uv sync --locked
uv run --locked pytest
uv run --locked python scripts/probe_dependencies.py
```

探测所需环境变量和数据库、模型结果见 [G0 依赖探测](docs/g0-dependency-probe.md)。默认测试不连接外部服务；只有准备好隔离数据库或模型凭据后，才分别用 `uv run --locked pytest -m integration` 或 `uv run --locked pytest -m live` 运行相应测试。

## 模块

- `src/sre_agent/domain/`：请求、预算、证据和报告契约，以及生成、工具和 Embedding 接口。
- `src/sre_agent/tools/`：只读快照查询、参数与授权检查、证据重读。
- `src/sre_agent/agent/`：DeepSeek 与脚本模型、单次输出修复、B1 固定和 B2 动态调查流程。
- `src/sre_agent/storage/`：调查期内存证据账本、PostgreSQL 任务/证据/事件存储和租约。
- `src/sre_agent/api/` 与 `src/sre_agent/worker.py`：异步任务提交、执行以及只读回放。
- `knowledge/` 与 `src/sre_agent/knowledge/`：固定版本的通用 Runbook 和 BM25 检索。
- `scripts/`：依赖探测及开发快照生成。
- `tests/m0/`：M0 定向回归；`openspec/` 保存功能规格和验收清单。

运行时适配器的 DeepSeek 实测与 G0 探测是两项独立验收。按 [模型 API 配置](docs/g0-dependency-probe.md#配置模型-api) 在当前终端配置官方 DeepSeek，并显式运行：

```powershell
uv run --locked pytest tests/m0/test_task_3_1.py -m live -q -rs
```

此测试发起一次真实请求，可能产生费用，成功后写入 `artifacts/m0/task-3.1-live.json`。未配置时跳过，不用离线模拟结果代替。

## 本地快照和证据

`uv run --locked python scripts/build_dev_snapshots.py --output artifacts/m0/dev-snapshots` 生成合成开发数据。输出目录必须是新的；只读适配器以 `observations/` 为根目录，不读同级 `labels/`，也不打开构造定义。

调用示例（`context` 由调用方用服务端授权及配置构造）：

```python
from pathlib import Path
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry
from sre_agent.tools.snapshots import SnapshotReader

reader = SnapshotReader(Path("artifacts/m0/dev-snapshots/observations"))
tools = ToolRegistry(context, reader, ledger=EvidenceLedger())
result = tools.dispatch("search_logs", {
    "service": "database",
    "window_start": "2026-12-01T04:00:00Z",
    "window_end": "2026-12-01T04:10:00Z",
})
if result.evidence_ids:
    reread = tools.dispatch("read_evidence", {"evidence_id": result.evidence_ids[0]})
```
