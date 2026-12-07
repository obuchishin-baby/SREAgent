# SRE Investigation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将当前阶段的规格转成可验证的运行行为，保留真实失败与后续计划。

**Architecture:** Python 单体内核，模型决定调查动作，程序控制权限、预算与发布；数据库保存任务、证据和事件。所有实现复用同一内核，评分读取隔离标签。

**Tech Stack:** Python、FastAPI、Pydantic、PostgreSQL、pytest、Docker Compose；M0 BM25，M2 增加 pgvector 与 RRF。

---

本计划只定义实施步骤，代码、命令、输出均是待实施的目标，不表示已经运行。路径相对 SREOnCallAgent 根目录。当前尚无应用代码，因此文件为拟建路径；后续任务再次使用同一路径时修改已有文件，不覆盖已完成实现。

执行约定：先用 `python -m venv .venv`，PowerShell 执行 `.\.venv\Scripts\Activate.ps1` 或直接调用虚拟环境的 python。依赖安装在 1.2 完成。命令中的 `python` 指该解释器。应用包固定为 `sre_agent`。integration 标记要求本地 PostgreSQL，live 标记必须显式启用且具备真实模型配置。缺凭据时不生成虚构结果。

每个任务按一个行为一个小循环推进：编写失败案例 → 运行确认失败原因 → 最小实现 → 复测 → 记录证据。单个检查步骤以 2–5 分钟为目标；完整模块可包含多个循环，不能把模块工期误写成五分钟。外部下载和 live 运行耗时单独记录。

当前目录不是 Git 仓库，本次不自动初始化。实施阶段先确认仓库归属，再创建开发分支或 worktree。以下提交命令只在仓库已经可用时执行；不使用 git add .，不提交凭据、数据大文件或原始敏感记录。

## 阶段与入口

| 阶段 | 计划 | OpenSpec 任务 | 完成含义 |
| --- | --- | --- | --- |
| M0 | [核心演示](2026-12-01-sre-m0-implementation.md) | 第 1–6 组 | 可以演示，完整 V1 仍未完成 |
| M1 | [公开数据评测](2026-12-01-sre-m1-implementation.md) | 第 7–8 组 | 公开定位结果，不含完整实验 |
| M2 | [完整面试版](2026-12-01-sre-m2-implementation.md) | 第 9–11 组 | 所有必需任务验收后才完成 V1 |

## 共同接口约定

模型适配器接收消息、工具 Schema、剩余预算，返回结构化工具动作或候选及 usage。工具入口接收服务端冻结的 RunContext 和经校验参数，返回六态 ToolResult。证据存储按 run_id 隔离。报告发布器接收候选与证据账本，保留 raw_candidate 和 final_report。独立评分器只接收运行产物和隔离标签，禁止回调模型。具体字段以三份 spec 和 design 为准，不能在实现中改名后遗漏调用方。

## 固定默认值

180 秒执行、5 秒收尾、240 秒租约；12 次生成请求、16 次工具尝试；工具3秒、模型30秒；输入12000 tokens、输出1500、累计60000；工具最多20条，检索Top-K 5。所有对照统一预算。

## 规格覆盖表

| 能力 | Requirement | 主任务 |
| --- | --- | --- |
| incident-investigation | 分阶段交付如实声明工具和诊断覆盖 | 6.2 |
| incident-investigation | 提交和查询调查任务 | 4.3 |
| incident-investigation | 并发提交保持幂等 | 4.1 |
| incident-investigation | 跨服务调查受服务端授权约束 | 2.2 |
| incident-investigation | 只读工具遵守参数、权限和数据范围 | 2.2 |
| incident-investigation | 适配器如实表达数据可用性 | 2.1 |
| incident-investigation | 候选更新与补查可观察 | 3.2 |
| incident-investigation | 限制工作记忆大小，压缩时保留证据引用 | 3.3 |
| incident-investigation | 报告区分定位粒度与确认状态 | 3.5 |
| incident-investigation | 引用完整性与语义支持分别处理 | 3.5 |
| incident-investigation | 两种数据库机制需要可关联的区分证据 | 3.5 |
| incident-investigation | 冲突和并发原因分别表达 | 3.5 |
| incident-investigation | 调查遵守统一资源预算 | 3.4 |
| incident-investigation | 任务失败和诊断拒判可区分 | 4.2 |
| incident-investigation | 保存报告和事件，回放不触发新调用 | 4.3 |
| investigation-knowledge | 基础知识演示与混合检索分阶段验收 | 5.3 |
| investigation-knowledge | 知识仅来自经审核的版本化资料 | 5.1 |
| investigation-knowledge | 检索遵守任务范围和资料适用范围 | 5.2 |
| investigation-knowledge | 限制检索结果大小，保留引用来源 | 5.2 |
| investigation-knowledge | 历史知识不替代当前事故证据 | 3.5 |
| investigation-knowledge | 知识内容不得改变工具权限 | 2.2 |
| investigation-knowledge | 知识库不能包含测试事故的答案 | 7.4 |
| investigation-knowledge | 检索模式可独立比较 | 9.3 |
| investigation-evaluation | 核心演示与完整评测分阶段声明完成 | 6.1 |
| investigation-evaluation | 批量真实评测遵守固定成本上限 | 8.3 |
| investigation-evaluation | 三层数据承担不同验收职责 | 11.3 |
| investigation-evaluation | 先确定公开测试集，再查看模型成绩 | 7.3 |
| investigation-evaluation | 同一事故的案例按组隔离 | 7.3 |
| investigation-evaluation | 保留数据来源，转换过程不使用答案 | 7.2 |
| investigation-evaluation | 运行环境不能接触评测答案 | 7.4 |
| investigation-evaluation | 按已有标签评分，不凭空判定案例不可判 | 8.2 |
| investigation-evaluation | 通过基线比较取证策略和模型的作用 | 8.1 |
| investigation-evaluation | 检索和发布校验有独立消融 | 11.2 |
| investigation-evaluation | 真实模型结果是 V1 必需交付 | 8.4 |
| investigation-evaluation | 评测覆盖证据缺陷与干扰 | 11.2 |
| investigation-evaluation | 评分独立于发布规则并允许等效证据 | 8.2 |
| investigation-evaluation | 说明指标分母和缺失数据 | 8.2 |
| investigation-evaluation | 结果可回放和重算，结论不超出评测范围 | 11.3 |
| investigation-evaluation | 本地故障实验展示机制与修复对照 | 10.3 |

## 补充关联

本地故障实验由10.1、10.2、10.3共同完成；阶段知识要求由5.1–5.3与9.1–9.3共同完成；全量真实评测8.4与重复实验11.1共同满足完整V1要求。上表列主任务，不代表其他任务可以省略。

## 完成与恢复

每项保留命令、退出码、版本和证据路径。失败不覆盖旧run_id。M0三案例至少六次B1/B2真实运行，另做关键词开关；M1至少30条测试且开发组隔离；M2预选至少10条四配置各三次。核心演示不等待M1/M2，但后者始终保留未完成状态。

当前只交付计划，不运行模型、不注入故障、不修改应用代码、不勾选实施任务。执行时可选择 subagent-driven-development 或 executing-plans。
