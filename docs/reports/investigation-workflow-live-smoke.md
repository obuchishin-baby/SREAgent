# DeepSeek 真实联调记录

2026-12-11，使用本轮生成的 4 条合成 trace、2 条合成指标及虚构服务 `front/app` 完成有界联调。未使用客户事故数据或独立验收答案。

| 位置 | 实际生成请求 | 结果 | 已报告用量 |
|---|---:|---|---|
| `artifacts/workflow-live-smoke/run-001` | 1 | `transport_error`，未取得供应商用量 | unknown |
| `artifacts/workflow-live-smoke/run-002` | 1 | `deepseek-flash`，HTTP 200，`candidate_ready` | 输入 1981、输出 303 tokens |
| 合计 | 2 | 1 次失败、1 次成功；已用完本轮授权 | 全批总用量／费用无法完整核算 |

首个请求失败后，只读查询官方 `/models`，HTTP 200，返回 `deepseek-flash` 和 `deepseek-v4-pro`；原配置模型名不在该列表中。此查询不产生模型生成。随后使用 `deepseek-flash` 执行剩余一次最终候选请求，复用首次已取得的合成观测；未重新执行一个有两次请求额度的新批次。

成功位置调用原生 DeepSeek 适配器、受保护上下文和同版本 `business-policy-v2` 发布校验，保存实际消息、原生 schema、manifest、供应商 response ID 和 reported usage。离线重建与实际保存输入完全相等，2 个保护证据项仍可核验。最终报告为 `insufficient_evidence`，没有把合成观测中的不足升级为已确认根因。

此次证明连接、受保护输入、结构化候选解析、发布和输入回放可以实际运行。初始动态调查请求失败，因此不据此宣称完整的模型工具选择、多轮调查或跨领域效果通过。P3 独立事故组批次仍为 `not_run`，7.2–7.7 保持未完成。

本机 `.env.deepseek` 的 provider／model 已修正为 `deepseek`／`deepseek-flash`。该文件被 Git 忽略；已核验所有 smoke JSON 不含 API Key。首次失败用量仍为未知，没有按零费用处理，也没有继续第三次生成请求。
