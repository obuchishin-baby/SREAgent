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

## 调查工作流试用配置

`business-investigation-v1` 必须显式选择；原有 `legacy-v1` 默认值和历史任务配置保持不变。worker 读取服务端固定的快照、授权服务和预算。对于已准备调用链索引的 `ops-lite-v2` 快照，可在启动 worker 前设置：

```powershell
$env:SRE_RUNTIME_VERSION = "business-investigation-v1"
$env:SRE_STRATEGY = "B2-coverage"
$env:SRE_SOFTWARE_VERSION = "ops-lite-v2"
$env:SRE_EVIDENCE_EVENT_VERSION = "2"
$env:SRE_GUIDE_MODE = "reviewed"  # 或 "off"
```

新配置共用一次运行的工具、模型、时间和最终报告预算；审核指南与普通知识检索分别由 `SRE_GUIDE_MODE` 和 `SRE_KNOWLEDGE_MODE` 控制。指南只提供检查建议，实际工具和范围仍由快照能力目录及授权校验。报告中的观察事实保留证据 ID，未取得的能力、采样或预算限制单列；旧报告缺少这些新字段时解释为 `not_recorded`。

业务路径当前默认 `business-policy-v2`，外部调用链须有源数据明确标明且一致的健康对照／事故角色；不会把请求窗口前半段自行当成健康对照。旧 `business-policy-v1` 可在 `RuntimeConfig` 中显式选择用于历史复现。指南进度绑定实际步骤和可验证结果，资料性建议不自动计为已完成。

新 profile 的持久化事件使用 `event_schema_version=4`：候选按新增项保存，调查状态按变更字段保存，相邻模型请求的重复正文和 schema 使用无损差量。`storage.workflow_events.expand_workflow_events` 接受从该 run 起点读取的事件，校验引用与摘要后恢复；`rebuild_workflow_state` 恢复最后状态，`storage.runs.rebuild_model_input` 恢复实际请求。回放不调用模型或工具；旧事件维持原格式，未记录的状态返回 `not_recorded`。分页读取的差量依赖该 run 的前序事件，缺引用时明确报错。

回退新任务时将 `SRE_RUNTIME_VERSION` 设回 `legacy-v1`，并将 `SRE_GUIDE_MODE` 设为 `off`；已保存任务仍按各自原配置回放。当前能力来自冻结只读快照，生产健康对照窗口、发布变更流及未接入的业务系统不在已验证范围内。独立事故组的真实模型效果尚需另行验收。

单次真实模型联调使用 `scripts/run_workflow_smoke.py --observations <观测目录> --case-id <快照ID> --alert-service <授权服务> --prompt-version <提示版本> --output <新目录> --env-file .env.deepseek --live`。被 Git 忽略的 `.env.deepseek` 可保存 `SRE_MODEL_API_KEY` 和 `SRE_MODEL`；脚本固定最多 2 次模型请求，不保存 Key，也不将联调当作独立效果评测。未配置 Key 或缺少 `--live` 时记录 `not_run`，零调用。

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
