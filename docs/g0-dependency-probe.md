# G0 依赖探测

在项目根目录运行。回归测试不访问外部模型或数据库；实际探测仅在相应环境变量已设置时尝试连接。

```powershell
uv venv
uv pip install pytest "psycopg[binary]"
.\.venv\Scripts\python.exe -m pytest tests/m0/test_task_1_1.py -q
.\.venv\Scripts\python.exe scripts/probe_dependencies.py
```

- 模型：按下文配置。脚本向选定服务发一条实际请求，可能产生费用；报告保存供应商、模型、结构化调用摘要、响应 ID 和用量，不写入 API 密钥。
- 数据库：通过 `SRE_DATABASE_URL` 指向隔离的开发 PostgreSQL，脚本只执行 `SELECT 1`。不使用业务数据库，不把连接字符串写入报告。
- 公开数据：`SRE_PUBLIC_SAMPLE_MANIFEST` 指向本地 JSON 清单。以下只是格式示例，不是已获取或验收的样本；把 `version` 换成固定的数据版本，`modalities` 指向相对于清单的实际 CSV 文件。脚本读取表头并验证至少一条记录，不复制记录值或标签值。

```json
{
  "source": "RCAEval RE2-OB",
  "version": "<pinned-version>",
  "samples": [
    {
      "case_id": "dev-001",
      "split": "dev",
      "modalities": {"metrics": "dev-001-metrics.csv"},
      "labels": {"service": "<development-label>"}
    }
  ]
}
```

报告写入 `artifacts/m0/task-1.1.json`，也可用 `--output` 指定位置。模型或数据库未通过时退出码为 `1`；公开数据失败单独记录，不影响本地探测的退出码。

## 配置模型 API

在项目根目录打开 PowerShell。环境变量只对当前终端和子进程生效，脚本不读取 `.env`。

**DeepSeek 官方 API：**

```powershell
$env:SRE_MODEL_PROVIDER = 'deepseek'
Remove-Item Env:SRE_MODEL_BASE_URL -ErrorAction SilentlyContinue
$env:SRE_MODEL = 'deepseek-flash'
$env:SRE_MODEL_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'DeepSeek API 密钥' -AsSecureString)).Password
.\.venv\Scripts\python.exe scripts/probe_dependencies.py --output artifacts/m0/task-1.1-model.json
```

| `SRE_MODEL_PROVIDER` | `SRE_MODEL_BASE_URL` | 请求格式 |
| --- | --- | --- |
| `deepseek` | 默认 `https://api.deepseek.com/beta` | 严格函数调用，关闭思考以使用指定函数 |
| `openai` | 默认 `https://api.openai.com/v1` | 严格函数调用，保留 OpenAI 专用参数 |
| `compatible` | 必填，例如 `https://gateway.example/v1` 或 `http://127.0.0.1:11434/v1` | OpenAI 兼容 Chat Completions；不要求服务端 strict 或指定函数，客户端仍验证工具名称和参数 |

未指定供应商时，有 Base URL 就选 `compatible`，否则沿用 OpenAI。Base URL 不含末尾的 `/chat/completions`，脚本会拼接。切换供应商时换成对应的模型名和密钥，并清除不再使用的 Base URL。远程端点须使用 HTTPS 和 Bearer 密钥；本机回环的兼容服务可不填密钥，使用 `Remove-Item Env:SRE_MODEL_API_KEY -ErrorAction SilentlyContinue` 清除旧值。只配置你信任的服务地址，脚本不会跟随重定向。

兼容模式要求服务和所选模型支持 Chat Completions 的函数工具及 `max_tokens`。不使用该协议的原生 Messages、GenerateContent 或 Responses 端点不能直接配置为 Base URL；可使用支持对应模型的 OpenAI 兼容网关。

## 实施记录

2026-12-01：五个离线回归用例先失败后通过。第一次运行因缺少配置未发起连接；补跑时在工作区启动了仅监听 `127.0.0.1`、使用临时密码的 PostgreSQL 18.6，使用 `psycopg` 3.3.9 执行 `SELECT 1` 得到 `1`，报告中的 `postgresql.status` 为 `ok`。探测后已关闭临时实例，未连接业务数据库。

模型补跑：`deepseek-flash` 真实返回 `probe_echo({"value":"g0"})`，响应 ID `6bd4ef39-5449-47af-91cf-11397e08969d`，共 319 tokens（输入 279、输出 40）。原模型报告附有非 JSON 文本；汇总文件仅提取了前面的 JSON 对象，未覆盖原文件。后续模型补跑仍可使用单独的输出地址：

```powershell
.\.venv\Scripts\python.exe scripts/probe_dependencies.py --output artifacts/m0/task-1.1-model.json
```

若只配置了模型，整体退出码仍为 `1`；以新报告的 `probes.model.status`、响应 ID 和用量判断模型探测结果，不要把 API 密钥写入仓库或聊天。

公开样本补跑：从 [RCAEval 官方数据仓库](https://huggingface.co/datasets/phamquiluan/RCAEval/tree/8b6c06a7a15bcecdbf70b611a13b789c5925dc17) 的固定修订 `8b6c06a7a15bcecdbf70b611a13b789c5925dc17` 下载一条 RE2-OB 案例，映射为 `dev-001`。以 Python 3.12 和 PyArrow 26.0.1 读取 Parquet 元数据及每种模态的首行，将首行转成 CSV 后用原脚本检查表头和记录。源文件统计：指标 1,441 行、73 列；日志 171,322 行、3 列；链路 391,997 行、11 列。核对了注入时间以及原案例名编码的服务和故障类型标签；探测报告只记录标签字段，不复制标签值或遥测值。下载各文件共约 12 秒，不计入探测脚本的耗时。

三项证据来自不同运行，汇总见 `artifacts/m0/task-1.1-summary.json`，包含字段清单、运行耗时和公开样本 Parquet 文件的 SHA-256。1.1 已通过；此次只验证一条样本的可读性，未完成 7.1 的全量下载与正式清单冻结。保留 `re2ob_checkoutservice_cpu_1`（`dev-001`）及 `re2ob_checkoutservice_cpu_*` 同组变体为开发用途，不得加入正式测试集。
