# M0 调查与重启回放

本演示使用合成开发快照，不是实际事故或准确率评测。当前可用工具：指标、日志、数据库诊断快照、证据重读；配置关键词模式后另有 Runbook 检索。M0 没有 trace / 拓扑工具、向量检索或变更操作。

## 本地脚本模式

已有独立 PostgreSQL 时，在项目根目录完成 `uv sync --locked`，并在 API 和 worker 两个终端设置同一 `SRE_DATABASE_URL`。不要连接业务数据库。执行：

如果本机已有便携 PostgreSQL 开发实例，且由当前 Windows 帐户保存了 `artifacts/postgres-native-dev/connection.dpapi`，在两个终端分别导入连接串（不要输出它）：

```powershell
$encrypted = (Get-Content -LiteralPath artifacts/postgres-native-dev/connection.dpapi -Raw).Trim()
$env:SRE_DATABASE_URL = [System.Net.NetworkCredential]::new('', (ConvertTo-SecureString $encrypted)).Password
```

该实例只监听 `127.0.0.1:55432`，数据位于 `artifacts/postgres-native-dev/data`。如果重启电脑后服务未启动，且便携版仍位于 G0 下载目录，执行：

```powershell
$bin = (Resolve-Path 'artifacts/g0-pg-runtime/embedded_postgres/pginstall/bin').Path
$data = (Resolve-Path 'artifacts/postgres-native-dev/data').Path
& "$bin\pg_ctl.exe" -D $data -l (Join-Path $data '..\server.log') -o '-h 127.0.0.1 -p 55432' -w start
```

随后从项目根目录启动应用：

```powershell
uv run --locked python scripts/build_dev_snapshots.py --output artifacts/m0/dev-snapshots
uv run --locked uvicorn sre_agent.api.app:app --host 127.0.0.1 --port 8000
```

输出目录已经生成时跳过生成命令。另开一个终端执行 `uv run --locked python -m sre_agent.worker`；两者默认使用无密钥的脚本模型。也可执行 `docker compose up --build`，该方案只向主机回环地址开放 API，数据库不发布主机端口。在本机 Windows 上若构建遇到不可读缓存，用下列白名单构建入口。原生和 Compose 两条重启回放均已实测。

如果 Docker Hub 的 `auth.docker.io` 超时，可临时将 Python 基础镜像改为 Docker 在 Amazon ECR Public 发布的同名镜像，不修改全局镜像源：

```powershell
$env:SRE_PYTHON_IMAGE = 'public.ecr.aws/docker/library/python:3.12-slim'
uv run --locked python scripts/build_runtime_image.py
docker compose --env-file .env.example -p sre-replay-check up -d --no-build --wait
```

此替代地址只影响 Python 基础镜像；PostgreSQL 和 uv 仍需能从各自镜像库下载，或已存在于本地。2026-12-03 已从空项目跑通并验证容器重建回放，见 [Docker 验收与替代步骤](docker-acceptance.md)。

**历史诊断（2026-12-02，不是当前状态）：** 本机 Docker Desktop 4.101.0 使用 Windows VMM。重启后单独创建缓存的官方 Python 容器（无网络、端口映射、挂载），启动仍超时，容器为 `Created`、PID 为 0、日志为空。主机日志记录了 `start`，VM 日志记录了 `inspect`，未记录对应的启动请求。当时未确认 Docker 内部根因。

进一步核对主机日志：`start` 卡在预处理期间，文件共享服务同期无法监听 `vsock:4099`，日志错误为 `A socket operation encountered a dead network`。这里的 vsock 是主机与虚拟机之间的通道，不是 Compose 的 TCP 映射端口。对照、请求计数和脱敏错误摘录见 `artifacts/m0/task-4.4-vmm-cold-check.json`、`artifacts/m0/task-4.4-vmm-log-correlation.json`、`artifacts/m0/task-4.4-vmm-socket.json`。使用 `docker desktop diagnose` 已生成本地诊断包，未上传；分享前应检查其中的环境信息。

## 提交、查看证据和回放

```powershell
$base = 'http://127.0.0.1:8000'
$body = @{
  alert_service = 'checkout'
  alert = 'Checkout latency increased; inspect pool saturation.'
  window_start = '2026-12-01T04:00:00Z'
  window_end = '2026-12-01T04:10:00Z'
} | ConvertTo-Json
$run = (Invoke-RestMethod "$base/investigations" -Method Post -ContentType 'application/json' -Body $body).run_id
Invoke-RestMethod "$base/investigations/$run"
Invoke-RestMethod "$base/investigations/$run/evidence"
Invoke-RestMethod "$base/investigations/$run/trace?after=0&limit=5"
```

查询到 `completed` 后保存基线。关闭并重启 API，保留同一数据库和工作目录，然后再运行验证：

```powershell
uv run --locked python scripts/demo_replay.py $run --baseline artifacts/m0/replay.json
# 重启 API，再执行：
uv run --locked python scripts/demo_replay.py $run --baseline artifacts/m0/replay.json --verify
```

脚本只读取已保存产物，验证报告、事件、证据哈希和调用计数都不变。`completed` 加 `insufficient_evidence` 表示正常拒判；`failed` 是执行或协议失败，不会自动重跑。可选的 `Idempotency-Key` 支持同一请求重试；同键不同请求返回 `409`。

## 真实模型矩阵与现状

按 [G0 文档](g0-dependency-probe.md#配置模型-api) 在同一个 PowerShell 配置 DeepSeek 官方 API。运行时适配器先独立实测，再运行会产生费用的合成样例矩阵：

```powershell
uv run --locked pytest tests/m0/test_task_3_1.py -m live -q -rs
uv run --locked python scripts/demo_live.py --live --resume --output artifacts/m0/task-6.1-v6.json
```

矩阵固定三个案例各跑 B1/B2，另跑一次关键词模式。已有同配置批次可续跑。2026-12-03 使用 `deepseek-flash` 和 `m0-v6` 完成七次调查，退出码为 0。七组均生成候选，共发出 42 次请求，模型报告用量为 115,407 tokens。报告保存在 `artifacts/m0/task-6.1-v6.json`，账单费用字段为 `null`。

v3 的四组 B2 重复空查询并用完模型请求预算。后续版本向模型提供查询结果与历史，给候选提交预留预算，并从已返回的诊断字段推导粒度。v5 的关键词组两次收到多条工具调用，第二次因单次修复额度已用完而失败。v6 在同一情形中丢弃该轮工具调用，使用预留请求根据已收集的证据提交候选。协议异常保留在轨迹中，候选仍经原有的权限和证据校验。历史批次报告各自保留。

v6 有一份报告通过证据校验并给出支持结论，六份报告保留证据不足的结论。关键词组收录三条 Runbook 引用，开关两组证据校验后均为证据不足。关键词组的候选根因实体超出授权范围，校验器拒绝了该结论。这组对照只展示合成案例的调查行为。

如果脚本提示 `Live demo blocked`，说明未发出请求；按终端提示检查模型、供应商、密钥或 Base URL。阻塞时 `--resume` 保留已有报告，不会覆盖历史证据。

已实测：12 个 L0 边界案例、PostgreSQL 幂等和租约测试、脚本模式 API 重启后的持久化回放，以及 15 条留出查询的 BM25 小样本检索。知识语料为作者自审，尚未经独立人工审核。M1 的公开评测及 M2 混合检索与真实故障实验不属于当前交付。

## M1 公开数据准备

`data/public/manifest.json` 固定 RCAEval RE2-OB 的发布修订、许可、目录哈希及约 922 MB 全量原始文件大小。只下载指定开发案例，再离线检查同一批文件：

```powershell
uv run --locked python scripts/download_public.py --case re2ob_checkoutservice_cpu_1
uv run --locked python scripts/download_public.py --case re2ob_checkoutservice_cpu_1 --verify-only
```

下载只用 Python 标准库。默认无 `--case` 仅取得目录，`--all` 才显式下载全量。原始目录名含故障标签；`artifacts/m1/rcaeval-raw/` 仅供离线准备，不得挂载给 Agent。G0 样本及其同组变体保留为开发组，不加入正式测试。

开发适配名单见 `data/public/development.json`。下载其中五个案例后，用 `uv run --with pyarrow==26.0.1 python scripts/prepare_public_dev.py` 生成匿名只读开发快照。转换前复验 Parquet 文件，不读取注入时间文件；每例使用首个指标时刻开始的 30 秒数据片段，只用于适配验证，不用于正式评分。工具实测见 `artifacts/m1/task-7.2.json`：五例均能读取指标、日志和关联链路；独立拓扑和数据库诊断无数据时返回 `unavailable`。正式评测的答案隔离仍由 7.4 验收。
