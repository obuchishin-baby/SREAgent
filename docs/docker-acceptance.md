# Docker 验收与故障切换（更新至 2026-12-04）

**结论：** 4.4（Compose 重启回放）、7.4（容器内答案隔离）和 8.3（G2 成本门禁）已在本机通过。8.4、11.1、11.2、11.3 仍开放。本次没有读模型密钥、没有运行正式模型批次，也没有把探针当成绩。

## 定位记录

**12 月 4 日冷启动：** Desktop 外壳仍在，但 Linux Engine 返回 `Docker Desktop is unable to start`。后端日志明确报告 `missing shared directory`，唯一点名的是前一次诊断挂载后被清理的 `artifacts/m1/docker-ledger-8apu4ig4`，不是数据库、端口或昨天的 vsock 错误。以 Desktop 用户在原位置恢复该空目录后，单独 `start` 仍说 Desktop 已运行；确认引擎已停，再执行 `docker desktop restart --timeout 110`，缓存的无网 Python 容器退出 0。未改全局 ACL、未重置或删除卷。

**防止复发：** 在 Desktop 取消分享该旧路径前，保留恢复的空目录。若清理旧诊断目录，应先在 Desktop 的文件共享设置中移除对应条目；若恢复窗口只列出已确认废弃的路径，也可选择 *Remove from configuration*。新探针只挂载稳定的结果目录，将临时账本建在其内部，不再把用后即删的宿主目录作为 bind 源。如果报的是其他路径，先确认归属，不要批量创建目录或共享仓库根目录。

引擎恢复后，原 run_id 的报告、19 个事件、6 条证据与前一天基线完全一致（`artifacts/m0/docker-replay-1204.json`）。M2 探针见 `artifacts/m2/docker-gate-1204.json`；M1 探针、正式传统参照与独立重评分见 `artifacts/m1/baro-docker-1204.json`。

| 现象 | 对照及处理 |
| --- | --- |
| CLI 可用但没有 Engine | 沙箱读不到用户 Docker 配置；在 Desktop 所属用户下，活动 `desktop-linux` 的引擎管道确实不存在。`docker desktop start --timeout 100` 后，服务端为 Linux 29.10.1，缓存的无网络、无挂载 Python 容器退出 0，匿名卷也可写。12 月 2 日日志的 `vsock:4099` 失败在本次启动变为监听成功；没有证据说明旧故障的底层原因已永久消除。 |
| 镜像可下载，但从仓库根构建报 `Access is denied` | BuildKit 在发送上下文时试图遍历另一用户的 `.pytest-tmp`，还没开始执行应用代码。`scripts/build_runtime_image.py` 仅从声明的输入生成 gzip tar，包含锁文件、代码、迁移、开发观测生成器、固定 Runbook 与两份匿名运行清单；不发送测试缓存、原始数据、评分答案或凭据。不用清缓存、改 ACL。 |
| 空卷首次启动报 `mkdir …/observations/_data/l0-004: file exists` | API 和 worker 并发初始化同一个快照卷。两者现在直接读取镜像内同一份快照，根文件系统只读；仅 PostgreSQL 用持久卷。实测只发布 `127.0.0.1:8000`，数据库没有主机端口。 |
| 容器能启动，但评测数据/单文件挂载不通 | 原盲化目录对生成它的沙箱用户可读，对 Desktop 用户不可读。用后者从已校验缓存重新导出到**新目录**，91 个观测文件与冻结清单逐一相同。一次 40 秒的冷共享超时并不能证明 VMM 故障；引擎事件显示 scorer 后来退出 0。另一次挂载单个运行清单时，主机日志明确显示 Desktop 正等文件共享确认。默认改读镜像内的两份只读清单，并用操作者选中的 SHA-256 校验；自定义 `--manifest` 仍须显式只读共享，不能挂载含 `split.json` 的父目录。 |
| 结果挂载显示可写，账本却报只读 | UID 10001 在 Windows bind 上能创建、重命名、删除普通文件，但 SQLite 建表后的下一笔事务返回 `1032 / SQLITE_READONLY_DBMOVED`。仅预建空文件仍失败；在容器原生卷上原写法成功。修复为初始化提交并关连接，再以 `mode=rw` 打开已有库并校验清单指纹；不关闭锁、不开新账本重试。正式入口先在同一结果挂载的临时子目录实测预留、中断续跑不重扣和超额停止，失败就不调模型。 |

## 本机复验

在 **Docker Desktop 所属用户**的干净 PowerShell、项目根目录执行。M0 不需要模型凭据；不要继承业务数据库连接串或 `live` 模式。每一步非零退出就停止。

```powershell
docker desktop status
# 仅在 Desktop 未启动时执行：docker desktop start --timeout 100
docker version
docker run --rm --pull=never --network none python:3.12-slim python -V
$env:SRE_PYTHON_IMAGE = 'public.ecr.aws/docker/library/python:3.12-slim'
uv run --locked python scripts/build_runtime_image.py
docker compose --env-file .env.example -p sre-replay-check up -d --no-build --pull never --wait
```

最小 Python 探针与 `--pull never` 需要本地已有相应镜像，新主机先取得 `python:3.12-slim` 和 `postgres:16`。按[提交与回放](demo.md#提交查看证据和回放)提交脚本案例、等到 `completed` 并保存基线。对**同一**项目 `docker compose --env-file .env.example -p sre-replay-check down`，再执行同一条 `up`；用 `scripts/demo_replay.py` 对**原 run_id** 加 `--verify`。不要加 `down -v`。本次重启三服务、再移除并重建容器后，报告、19 个事件、6 条证据的哈希及 4 次工具、6 次脚本模型尝试数全部不变。证据：`artifacts/m0/docker-replay-1203-c901.json`、`artifacts/m0/docker-replay-recreated-1203.json`。

正式数据目录若已对 Desktop 用户可读，直接选原目录；本机用以下新导出。离线导出要求原始文件和对应 uv 缓存已在本机，缺失时先按 [M1 数据准备](reports/m1.md#复现) 操作。不要覆盖旧导出或为整个仓库开放共享。

```powershell
$bundle = 'artifacts/m1/public-test-desktop-1203'
if (-not (Test-Path -LiteralPath $bundle)) {
    $env:UV_CACHE_DIR = Join-Path $PWD '.uv-cache'
    uv run --locked --offline --with pyarrow==26.0.1 python scripts/export_blind.py --output $bundle
}
$inputs = @('--observations', "$bundle/observations", '--answers', "$bundle/answers")
uv run --locked python scripts/evaluate_public.py @inputs
uv run --locked python scripts/evaluate_public.py @inputs --ablation
```

两个入口默认**不计费**。成功条件是 scorer 只读答案/结果且断网；runner 不见答案、只读观测，返回 `frozen_inputs_match: true` 和 `result_ledger_ok: true`。两次均核对 91 个观测文件，M1/M2 分别核对 8/13 个知识文件。最终镜像、清单摘要及实测标志在 `artifacts/m1/docker-gate-1203.json`、`artifacts/m2/docker-gate-1203.json`；干净锁定环境测试记录在 `artifacts/m2/docker-clean-final-1203.xml`。

## 剩余任务和替代步骤

1. **8.4：正式 M1。** BARO 和 B1/B2 冻结批次均已结束，保留全部 60 个模型策略位置及原账本。B1 未到达真实模型，不能靠重启 Docker 或重跑同一清单解决。先按 [M1 报告](reports/m1.md) 用开发数据验证新协议，另行冻结和授权，不在旧结果目录重新计费。
2. **11.1：正式 M2。** 验证 runner 能以只读账户检索隔离开发库中的 `m2-v1` pgvector 索引。将 `SRE_VECTOR_DATABASE_URL` 指向容器可访问的地址。模型和向量连接就绪后用 `@inputs --revision-v2 --ablation --live`，由新版清单选择独立账本。新版包含 120 个位置，预留上限 **12.96 USD**。记录混合检索回退情况。
3. **11.2 / 11.3：用结果验收，不用重调模型代替回放。** 从 11.1 保存的原始候选做校验前后对照，逐项补反证、缺失、噪声、顺序、压缩、正常、工具失败和伪指令检查。再按固定分母重评分、整理失败案例、核对规格并发布 G3。没有正式结果就不宣布完整 V1。
4. **若 Windows 文件共享仍被策略禁止：** 仅演示 M0 时走[原生 PostgreSQL](demo.md#本地脚本模式)。正式评测迁到有 Docker Engine、Compose 和 Python/uv 的受控 Linux 主机：在 **daemon 所在主机**准备相同源码、锁文件和原样盲化包（不要转换换行），分开放置观测、答案和结果；仅让 runner 的 UID 10001 写结果、读观测与所需知识。用 `uv sync --locked`、`uv run --locked python scripts/build_runtime_image.py` 重建；再运行上面两个无 `--live` 探针。迁移已有批次时先停旧 runner，一致地备份并恢复**原账本和结果**，验证指纹后再续跑。不要只在 Windows 切换远程 context 后传 `C:\…` 路径，也不要以宿主 Python 能读文件代替容器隔离验收。
