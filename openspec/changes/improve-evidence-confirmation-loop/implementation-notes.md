# 首批实施记录

2026-12-08。按失败测试、最小实现、相邻回归推进。当前已完成任务 1.1、1.3–1.5、2.1–2.3、3.1–3.3、4.1–4.4、5.1–5.4、6.1–6.4、7.1–7.3、8.1–8.3；材料恢复 1.2 仍未完成。复选框详见 `tasks.md`。

## 已实现

- 次指标和调用链后续指标查询保留所选维度。同名指标的不同维度分别查询；历史中的等价 UTC 时间合并。超长过滤值保留前缀和 SHA-256 摘要，既区分查询，也保持旧版短参数的模型可见结构。
- 证据账本保留原始引用和内容摘要。相同来源键、不同内容分配不同引用，并能列出冲突；冲突不作为 `v2` 的完整支持。
- 每次有记录的查询保存独立 receipt，记录工具、规范参数、状态、耗时、时间范围、覆盖、来源采样、截断和引用。空查询也保存 receipt。worker 将新增 receipt 放进版本为 2 的检查事件；旧事件和旧证据可读取，旧证据仅按首次覆盖字段构造版本 1 的兼容 receipt。
- 新增 `external-error-path-v2` 发布校验入口，按窗口和服务过滤条件检查适用 receipt。旧 `external-error-path-v1` 仍按首次原始记录的截断字段判断；默认入口尚未切换。
- 外部候选复核能指出已经入账但未随传播边引用的正常对照；缺上游传播记录时建议查询调用方。

## 查询证明契约

`QueryReceipt.schema_version=2` 与原始 `Evidence` 分开保存。`query_window` 是请求范围，`coverage.window` 是来源实际覆盖范围；两者均须覆盖声明窗口，来源采样和工具截断均不能作为完整证明。receipt 的过滤条件不得比声明所需范围更窄。旧证据的 `content_digest` 可以缺失；读取旧证据不会推断出后续完整查询。

`query_receipts` 随检查事件增量写入现有 `run_events`。`EvidenceLedger.restore` 可结合已存 `run_evidence` 和事件恢复引用、冲突与覆盖，未知附加字段不改变已知字段的解释。读取和回放不启动工具或模型；worker/API 的完整入口对齐及重启集成测试已在任务 3.3、8.2、8.3 中验证。

## 验证与剩余限制

相邻测试覆盖重查顺序、局部范围、来源采样、同源冲突、跨结果证据组、定向精确续查、联合预算、规则反例、共享运行配置、事件回放和查询历史。首次从仓库目录运行的全量离线检查为 471 通过、1 跳过、2 失败、8 项按标记未选；后续修复和当前结果见下文。

两项基线失败分别来自冻结知识文件的工作区 CRLF 行尾，以及缺少可由仓库脚本生成的开发快照。已按冻结摘要恢复 LF 并生成合成开发快照；这两项测试随后通过。原始历史评测材料仍未恢复，不能由合成快照代替。OpenSpec CLI 已安装在工作区工具目录并完成严格校验。

已从 PostgreSQL 官网推荐的 EDB 归档下载 PostgreSQL 16.16，SHA-256 为 `aef2668e9caf7cb7106335b57b098cb400afe9796912a28f9404de0f5d075ac1`，在 `D:\SREAgent\postgresql-16.16\pgsql` 解压运行组件。隔离实例数据位于 `D:\SREAgent\postgresql-test-data`，仅监听 `127.0.0.1:55432`。`sre_agent_test` 是集成测试库；另建 `sre_agent` 应用库并运行现有迁移。设置 `SRE_TEST_DATABASE_URL=postgresql://sre_test@127.0.0.1:55432/sre_agent_test` 后，3 项存储集成测试通过；连同相邻回放测试共 6 项通过、13 项按标记未选。实例仅供本机测试，使用 localhost trust 身份验证；不要对外开放此端口。

G1 继续按依赖推进。缺失的原始观测、隔离答案、SQLite 账本及冻结源码仍阻止真实配对回放和 G2/G3；历史报告数字不能代替重评分。新版 `evidence-loop-v1` 仅显式启用，默认策略保持原值，未执行真实模型调用。模型适配器在运行时读取 `SRE_MODEL_API_KEY`；无需把密钥写入仓库，真实调用仍等待 G1 所需材料与验收条件。

## 2026-12-08 G1 依赖复查

当前进程、用户和系统环境作用域均未读到 `SRE_DATABASE_URL`、`SRE_TEST_DATABASE_URL` 或 `SRE_MODEL_API_KEY`；用户在其他终端设置的值可能不在本进程。隔离数据库仍可通过显式本地连接串使用。按发布清单 SHA-256 逐文件核对后，将 8 个冻结知识文件的工作区行尾恢复为 LF，并新增 `.gitattributes` 固定后续检出的 LF；由仓库脚本生成 15 例合成开发快照，未作为历史原始材料。此前失败的两项测试通过。

首次完整默认离线检查为 `473 passed, 1 skipped, 9 deselected`；OpenSpec 2.3.0 严格校验通过。首次设置显式隔离数据库连接串后的集成检查为 `7 passed, 1 failed`，失败原因是当时未安装 `pgvector`。随后完成扩展和容器环境安装，当前结果见下文。任务 9.1 尚不勾选，不能仅凭离线检查通过声称 G1 完成。

原始本地连接与外部 auth 观测、隔离答案、冻结源码 ZIP、JSONL 和 SQLite 账本仍缺失，任务 1.2、9.2 及真实配对保持未完成。`pgvector` 影响 M2 混合检索集成检查；按当前计划的 G2 输入是否启用混合检索，仍须在冻结清单前核对。模型调用还需可供实际执行进程读取的密钥、G1 全部条件、费率及 campaign 预算冻结；本轮未发出真实模型请求。

## 2026-12-08 新复现包与环境补齐

`repro/connection-lifecycle/verify.py` 通过：`local-lab-102` 的完整输入具有两组支持集合，`local-lab-101` 只缺请求结束后的两条连接状态记录；记录的完整组为支持、删减组为主动未决。这是脱敏观测加结论摘录，没有原始模型轨迹、SQLite 账本、冻结源码或外部 auth 组，不能独立重评分或作为 G2 新成绩。

从 conda-forge 取得 Windows pgvector 0.8.2 扩展包，SHA-256 `60b27444ab245cb0fc0b689d537af3ea51211e1e623909c6f916814aaf70ac4f`，安装其 `vector.dll`、control 和 SQL 到隔离 PostgreSQL 16.16。测试库与应用库均成功 `CREATE EXTENSION`；应用库建成 17 段 `m2-v1` 向量索引。完整数据库集成为 `8 passed`；设置显式测试 DSN 后全套非 live 检查为 `481 passed, 1 skipped, 1 deselected`。扩展包依赖声明针对 PostgreSQL 16 系列，实际 16.16 兼容性由建扩展、索引和集成测试验证；更新数据库后需重新核验。

已有 WSL2 Ubuntu 26.04，已在其中安装 Docker Engine 29.1.3 与 Compose 2.40.3，无须 Docker Desktop。基于官方 Python 3.12 镜像的真实容器挂载探针使用只读根文件系统、断网、UID 10001、只读输入、独立运行／评分挂载：运行端 7 个观测文件哈希一致且可在结果卷重开 SQLite；评分端 2 个公开结果文件哈希一致，结果只读，未看到模型密钥或观测。项目 Dockerfile 的固定 `uv` 镜像层在 GHCR 拉取停滞；临时探针镜像改由 PyPI 取相同版本 `uv`，但 wheel 下载超时，因此**尚未在项目运行镜像中**验证临时索引、精确查询、工具 schema、首次请求及终局／复核输入。9.1 仍未完成。

## 2026-12-08 上传材料复查

新上传的 `repro/evaluation-ledgers/` 含本地连接 2 个位置和外部组基线／复核各 4 个位置的三份原始 SQLite 账本。文件 SHA-256、SQLite 完整性、规范 JSON 清单指纹、位置列表均匹配；10 个位置均已完成，未知用量次数为 0。两份外部 JSONL 各 4 行，除位置标识字段外与账本完整结果逐条一致；其发布摘要及 `frozen-runtime-v3.zip` 摘要均匹配。ZIP 内 65 个源码文件与两份外部清单一致。本地连接账本的两例最终状态与公开摘录一致。本地连接组独立 JSONL 未恢复，但账本保有完整运行结果。

上传的材料补齐了历史运行账本与外部组运行轨迹，不能直接补齐冻结的原始观测、隔离答案和配对审核。本地连接组分别仍缺 7 个冻结观测／清单和 9 个答案／审核文件；外部组分别仍缺 13 个派生观测／清单和 9 个答案／审核文件。`source-metadata.json` 另列出固定 Hugging Face 版本的 22 个公开源文件（20,819,673 字节）；当前工作区未找到，当前进程连接该站失败，无法下载核验。公开源即使恢复，也须按项目删减规则生成输入、按冻结摘要核对，并把 `label.json` 隔离在评分端。当前执行进程仍未读到 `SRE_*` 环境变量；侧边栏终端的变量未必传递到该进程，本轮未读取或打印密钥。

本机 PostgreSQL `127.0.0.1:55432` 当前接受连接，测试库 `vector` 扩展为 0.8.2，Python 的 pytest／psycopg 可导入。WSL 普通沙箱调用返回 `E_ACCESSDENIED`；经只读提升权限检查，Ubuntu、Docker Engine 29.1.3 和 Compose 2.40.3 当前可用。Docker 本地镜像缓存只有 Python 3.12 基础镜像，项目 Dockerfile 的 `ghcr.io/astral-sh/uv:0.13.5` 层仍未在本地。先前只读容器挂载探针的成功记录仍有效，项目运行镜像内的 G1 探针仍待完成。任务 1.2、9.1、9.2 均不勾选，也没有执行真实模型评测。

## 2026-12-08 公开源文件恢复

用户提供本机代理端口 7890 后，Windows `curl` 经 Schannel 报 `SEC_E_NO_CREDENTIALS`；改用 Python 标准库 `urllib` 经 `http://127.0.0.1:7890` 代理成功下载固定 Hugging Face 版本的 22 个源文件。文件保存于被 Git 忽略的 `artifacts/m2/candidate-review-holdout/source-files/`，逐文件大小及 SHA-256 全部与 `repro/candidate-review-holdout/source-metadata.json` 匹配，总计 20,819,673 字节。此目录含两个 `label.json`，仅供离线准备和评分，不可整体挂载到运行端。公开源恢复没有自动恢复 13 个项目派生输入和 9 个隔离答案／审核原件；本地连接组的冻结原件也仍缺失，因此任务 1.2、9.2 保持未完成。

## 2026-12-08 冻结输入包应用与核对

远端 `origin/main` 的 `4cbc0c8` 新增 `repro/frozen-evaluation-inputs/`，而本地未跟踪的 `.gitattributes` 与远端同名文件冲突。先将本地属性规则移至被 Git 忽略的备份，再对 `main` 执行 `git merge --ff-only origin/main`，最后把本地 `knowledge/** text eol=lf` 和 `repro/candidate-review-holdout/*.jsonl -text` 两条规则并入远端的冻结载荷保字节规则。当前 `main` 与 `origin/main` 同步，原有源码、测试和文档未提交修改仍保留。

先审查远端校验脚本，再执行只读校验和向空的 `artifacts/m2/frozen-inputs/` 解压校验：均输出 `PASS: 16 local and 22 holdout files match the frozen manifests.`；新包的 38 个载荷摘要与既有本地连接及 holdout 基线清单逐项一致。已恢复本地连接原始观测与答案，以及外部组完整／删减派生输入与隔离答案；`holdout/observations/` 和 `holdout/answers/` 分开存放。包内四个外部 ZIP 解压后约 1.71 GB。独立本地连接 `B2.jsonl` 和单独冻结运行源码 ZIP 仍未恢复；原历史账本保留两例完整运行结果。任务 1.2 仍不勾选，9.2 阶段回放与独立重评分可基于现有原件继续实施，但本轮尚未完成。

随后用恢复的隔离答案、原始记录和保存的历史账本／JSONL 调用现有离线评分函数，不发出模型请求。本地连接 `local-lab-101` 为正确未决、`local-lab-102` 为有效机制确认，均无错误确认，与公开摘录一致。外部组基线与复核各四个位置均完成；两个完整案例 `external-201/204` 在两方法下均无有效传播边或正式发布，与既有开发复跑报告一致。对本地连接组构造独立支持集合时，先将原始记录按 `SourceRecord` 规范化再与历史工具结果比较；`local-lab-102` 的支持取得、候选引用和正式确认均满足阶段评分。旧轨迹没有 `model_input` 事件，模型上下文阶段只能记为 `not_recorded`。外部答案引用的 `source-audit.json` 不在冻结包内，外部组的独立阶段支持集合仍需补齐或重新审核。因此 9.2 只完成历史结果重评分的部分检查，尚不勾选。

## 2026-12-08 后续原件复查

新的 Git 提交恢复了本地组独立 `artifacts/m2/candidate-evidence-review-v4-live/B2.jsonl` 和外部 `artifacts/m2/candidate-review-holdout/source-audit.json`。本地 JSONL 为 41,426 字节、SHA-256 `df3bc033e52f45aa8c1f1050af62c452f26a90e78bc5b18d4e754eb228870d17`；两行分别对应 `local-lab-101:B2:1` 和 `local-lab-102:B2:1`，除结果文件另带的位置字段外，与 SQLite 账本逐项一致。外部审计文件为 1,307 字节、SHA-256 `f866cb9ea5a6395c2cf869d111bc11b7219a57534e8b5ab23c57be74619704ec`，列出 `external-201/202`，未引用其他文件路径；`external-204/205` 的独立支持审核仍需核对。此前“这两个文件缺失”的记录已由本节更新。

本地组单独冻结源码 ZIP 及打包时间／原始归档 SHA-256 仍未找到；两组旧运行均无保存完整发送消息和证据正文的逐请求日志，`B2.jsonl` 的 `response_id` 与用量不足以事后证明每次模型输入。当前执行进程未读到 `SRE_MODEL_API_KEY` 或数据库 DSN；这不妨碍离线回放，但新真实模型批次前需在实际运行进程配置。项目镜像内 G1 探针、独立阶段审核及 campaign 预算等仍待实施，任务 1.2、9.1、9.2 不因新文件出现而自动勾选。

## 2026-12-08 G1 预算修复与镜像探针准备

用恢复的 `external-201` 冻结观测在本机重现 G1 终局输入问题：24,000 的输入上限允许首次请求，却因复核反馈重复发送 103 条 `background` 证据角色，在第二次构造时停止于 `context_limit`。新增失败测试后，`build_context` 仅在超限压缩时从**模型输入副本**省略背景角色，并注明省略数；审核事件里的原反馈、问题、条件及支持／反证角色保持完整。同案例离线脚本模型复验产生 `COLLECT` 和 `VERIFY` 两次输入，估算分别为 21,709 和 23,057，停止原因为 `candidate_ready`，没有真实 API 请求。

新增 `python -m sre_agent.evaluation.g1_probe --observations <冻结观测目录>` 作为镜像内可复用的只读探针。它检查 `external-201` 的 183,721 条临时索引、4 条精确查询和证据回读、7 个工具 schema，以及原 24,000 预算内的首次和复核输入。本机运行通过，轨迹 SHA-256 为 `9c0388628c6557c32bd9dcb1f642cecca3e1ec58130276c156a428812427fe86`。在镜像构建完成后，须把**运行端观测目录**单独只读挂载至 `/eval/observations`，使用只读根文件系统、断网和非特权用户运行同一模块；不得挂载 `answers` 或模型密钥。当前 Ubuntu WSL2 启动报 `0x800705aa`，所以**项目镜像内**检查仍未发生，9.1 不勾选。

`CampaignLedger` 的 9.4 契约：先以固定 campaign 配置建父账本，登记各阶段不可变清单；每个稳定 slot 先父级预留，再子级预留，完成时记录实际已知费用。未知用量和中断后的父级预留持续占用原上限；已完成子级但未完成父级时，下次调用会对账并禁止重派。若子级仅有未完成预留，恢复时不会自动重发模型请求，应保留原位置并人工审计其是否已发出请求；不能换阶段 ID 或清单重用该位置。父账本配置、阶段清单指纹、阶段位置总量和全局金额限制均保持不可变。相邻 7 个测试通过；campaign 的正式 24 位置、8/16 分配和费用清单仍归 9.5 冻结。

## 2026-12-08 冻结账本阶段回放

`scripts/replay_frozen_stages.py --output artifacts/m2/g1-stage-replay.json` 对三份原始 SQLite 账本的 10 个历史位置，按隔离答案和规范化原始记录重新评分，并输出逐位置阶段分类；全程零模型请求。`local-lab-101` 为正确未决，`local-lab-102` 的机制确认有效，两者与保存摘要一致。外部 8 个位置均无正式发布及有效传播边。独立阶段审核中，支持集合取得 1 个、未取得 5 个、未知 4 个；10 个旧运行的模型输入均未记录，故“已送达上下文”一律 `not_recorded`。外部 204/205 在基线和复核各两位置因独立支持审计未覆盖而维持 `unknown`，不能把无发布推断成正确拒判。此输出是**已观察开发回归**，不是新策略效果；9.2 仍待 204/205 独立审核及新逐请求输入日志，不能勾选。

本轮非 live 全套测试 `481 passed, 1 skipped, 9 deselected`；OpenSpec `validate improve-evidence-confirmation-loop --strict` 通过。再次启动 Ubuntu 仍返回 `Wsl/Service/CreateInstance/CreateVm/HCS/0x800705aa`，项目镜像内 G1 探针与真实配对继续暂停。

## 2026-12-09 重启后项目镜像 G1 验收

Windows 重启后 Ubuntu WSL2 与 Docker Engine 29.1.3 可用。`python3 scripts/build_runtime_image.py` 使用固定 `Dockerfile`、`uv.lock` 和项目筛选构建上下文，成功生成 `sre-on-call-agent:m0`（构建镜像 ID 前缀 `5257935fcd1f`）。在该镜像中以非特权用户、只读根文件系统、断网、无 Linux capabilities、只读观测挂载和 256 MiB `/tmp` tmpfs 运行 `python -m sre_agent.evaluation.g1_probe`，结果保存为 `artifacts/g1/project-image-probe.json`，SHA-256 为 `bc879697a20697c5620f7d75176e42e7b84a24837a0df1cd742fe7051a3cbc78`。探针成功核验 183,721 条临时索引、4 条精确查询和回读、7 个工具 schema、`COLLECT`/`VERIFY` 两次请求构造；输入估算为 21,709/23,057，均低于原 24,000 上限；无真实模型 API 调用。首次手工容器命令漏挂 `/tmp`，导致 SQLite 临时索引准备失败；补上 tmpfs 后通过。`compose.evaluation.yaml` 本身已经为 runner/scorer 声明 256 MiB `/tmp` tmpfs，无须修改。

重启后再跑非 live 全套测试为 `481 passed, 1 skipped, 9 deselected`，OpenSpec 严格校验通过。任务 9.1 已完成；整个 G1 仍有 9.2、9.3、9.5 未完成，故不进入 G2 真实调用。
