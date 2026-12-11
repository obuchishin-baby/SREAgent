# 数据库连接故障：小型复现包

这里是本地 PostgreSQL 实测中同一故障的两份输入。`local-lab-102` 是完整证据；`local-lab-101` 只删掉请求结束后的两条连接状态记录。指标和日志完全相同。

在仓库根目录运行：

```powershell
.\.venv\Scripts\python.exe repro/connection-lifecycle/verify.py
```

脚本会核对两份输入的差异、证据引用和当时记录的模型结论：完整组确认连接未归还，删减组主动报告证据不足。它**不会重新调用模型**，因此不能独立证明模型再次运行也会给出同样回答。本地连接组的完整 SQLite 账本位于 `repro/evaluation-ledgers/connection-lifecycle-v4.sqlite`，独立 `B2.jsonl` 位于 `artifacts/m2/candidate-evidence-review-v4-live/`；冻结原始观测和隔离答案位于 `repro/frozen-evaluation-inputs/local/`。外部组的账本、冻结源码 ZIP 和输入包分别位于相邻复现目录。

发布前通过明确字段清单复制记录，并去掉了数据库进程号及原始文件定位字段。保留的请求编号、连接编号、相对事件顺序和原始时间，用于验证证据链。`recorded-outcome.json` 只摘录结果字段；完整方法和局限见 [评测报告](../../docs/reports/candidate-evidence-review.md)。

如仍有本地原始文件，可运行 `.\.venv\Scripts\python.exe scripts/build_public_repro.py` 重新生成这个包；生成后应再次检查 Git 差异。
