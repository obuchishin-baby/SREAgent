# 冻结评测输入

这里补齐本地连接组和新事故组的完整评测输入。`manifest.json` 列出每个原始文件的字节数和 SHA-256，校验值与仓库中的冻结评测清单一致。

- `local/`：原样保存 7 个观测文件及 9 个隔离答案／审核文件。此前的[脱敏小样本](../connection-lifecycle/README.md)用于快速了解证据差异；这里保留的是原始冻结输入。
- `holdout/`：两个外部事故各有完整与删减输入，共 13 个观测文件及 9 个隔离答案／审核文件。四个案例分别压缩成 ZIP；观测清单与配对审核文件单独保存。压缩后四包合计约 119 MB，解压后约 1.71 GB。

在仓库根目录校验压缩包和每个原始文件：

```powershell
.\.venv\Scripts\python.exe scripts/verify_frozen_inputs.py
```

如需恢复原目录结构，请准备空目录，例如：

```powershell
.\.venv\Scripts\python.exe scripts/verify_frozen_inputs.py --extract .\.pytest-tmp\frozen-inputs
```

恢复后，`holdout/observations/` 是模型可见的观测，`holdout/answers/` 是评分和来源审计专用的答案；**运行模型时必须保持两者隔离**。原始公开数据的固定版本、案例名和下载地址见[来源元数据](../candidate-review-holdout/source-metadata.json)。本地连接组来自实际 PostgreSQL 实验，并非网上可下载的公开数据。
