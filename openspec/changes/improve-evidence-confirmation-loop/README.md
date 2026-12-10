# improve-evidence-confirmation-loop

2026-12-08 使用 `openspec new change improve-evidence-confirmation-loop` 创建，采用项目的 `spec-driven` schema。

当前正在按 `tasks.md` 实施；已完成匿名离线契约和部分 G1 检查，尚未运行付费评测。实时进度和依赖缺口见 [implementation-notes.md](implementation-notes.md)。

- [提案与范围](proposal.md)
- [技术设计、兼容和 G0–G4 验收](design.md)
- [实施任务与依赖](tasks.md)
- [后续阶段路线图](roadmap.md)
- [调查行为规格增量](specs/incident-investigation/spec.md)
- [评测行为规格增量](specs/investigation-evaluation/spec.md)

首轮目标是在既有单次预算内，让充分证据取得、完整引用、最终判断和独立确认形成闭环。真实验证拟定 8 个开发位置与 16 个新组位置，按历史费率保守预算 2.592 USD；执行前须核对适用费率并冻结清单。计划完成、实现完成和效果达标分别记录。

检查命令（项目根目录，OpenSpec CLI 可用时）：

```powershell
openspec status --change improve-evidence-confirmation-loop
openspec validate improve-evidence-confirmation-loop --strict
```

本次创建使用 OpenSpec 2.3.0 的临时 npm 缓存 CLI，未添加项目运行依赖或全局安装。CLI 的规划产物齐全不代表 `tasks.md` 中的实施复选框已完成。
