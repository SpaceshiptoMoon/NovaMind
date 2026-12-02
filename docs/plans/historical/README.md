# Historical Plans

本目录保存主要用于追溯历史上下文的计划和重构文档。

它们通常具有以下特征：

- 针对已经完成的重组或迁移
- 描述较早期的目标结构、命名或兼容层策略
- 对理解历史决策有帮助，但不适合作为当前实现状态的直接依据

2026-12-03 文档整理：重复变体已合并为存根（原文件见 git 历史），原 `docs/superpowers/` 目录（2 plans + 1 spec，均已完结）并入本目录。

## 当前文档

### 合并存根（原多篇压缩为一篇）

- [`repository-structure-cleanup-summary.md`](./repository-structure-cleanup-summary.md)：仓库结构清理（原四篇合并——方向/执行/实施/彻底版；已完成，三分类法与 compat 文档化原则沉淀于此）
- [`REFACTOR-ragflow-style-record.md`](./REFACTOR-ragflow-style-record.md)：ragflow 务实单体风格迁移记录（原 migration + round2 两篇合并；✅ 2026-09-21 完成，ADR-1..8 原文保留；R1-R6 规则权威在 backend/AGENTS.md §import 依赖规则）
- [`agent-plans-invalidated-2026-11-15.md`](./agent-plans-invalidated-2026-11-15.md)：Agent 能力三计划失效存根（原 enhancement/pluggable/mem0 三篇合并；随 2026-11-15 工作台剥离失效，mem0 PoC 实测结论保留）
- [`frontend-development-plan-2026-07.md`](./frontend-development-plan-2026-07.md)：前端开发计划存根（原 461 行正文因编码损坏不可还原，存根保留审计结论与技术决策表）

### 单篇计划/记录

- [`refactoring-plan.md`](./refactoring-plan.md)：2026-07 文档处理管道重构计划原文（三层模型、Markdown 统一桥梁的决策记录）
- [`refactoring-plan-readable-summary.md`](./refactoring-plan-readable-summary.md)：上篇的指定优先阅读摘要
- [`REFACTOR-qa-rag-pipeline.md`](./REFACTOR-qa-rag-pipeline.md)：QA 检索增强问答管道重构（已实施；QA 对话面已清退，作架构史保留）
- [`2026-10-07-workspace-unification-plan.md`](./2026-10-07-workspace-unification-plan.md)：工作台统一重构方案（统一对话面已随剥离移除；§5 开源架构调研仍有参考价值）
- [`engine-restructure-6x-revert-and-reorganize.md`](./engine-restructure-6x-revert-and-reorganize.md)：引擎抽库方案变更与 6x 批次执行记录（engines/ 分层已落地；文末四条关键教训永久有效；架构图为端口化时代快照）
- [`fix-upload-chunk-media-issues-2026-07.md`](./fix-upload-chunk-media-issues-2026-07.md)：上传 500 / 分块分页 / ASR 路径 / VLM 降级 / 坐标泄漏修复记录（2026-07，已全部修复）
- [`knowledge-operations-loop-plan.md`](./knowledge-operations-loop-plan.md)：知识运营闭环计划存根（✅ 2026-10-02 八批次全部完成；保留「O1 落地修正」差异记录；当前事实见 [`../../knowledge-space/current/kb-ops-loop-summary.md`](../../knowledge-space/current/kb-ops-loop-summary.md)）
- [`backend-shared-knowledge-restructure-finalization.md`](./backend-shared-knowledge-restructure-finalization.md)：shared/knowledge 终态存根（该终态后被 engines/document 二次重构取代）
- [`knowledge-reorg-commit-checklist.md`](./knowledge-reorg-commit-checklist.md)：知识重组提交清单存根（迁移已完成；记录见 [`../../knowledge-space/process/knowledge-reorg-record.md`](../../knowledge-space/process/knowledge-reorg-record.md)；原 commit-messages 篇已删除，git log 即权威）

### 自 superpowers/ 并入（已完结专项）

- [`2026-07-10-deepdoc-source-port.md`](./2026-07-10-deepdoc-source-port.md)：DeepDoc 上游源码移植计划（✅ 完成；vendored 位置现属 `engines/document/integrations/deepdoc/`）
- [`2026-08-26-system-rbac.md`](./2026-08-26-system-rbac.md)：系统级 RBAC 实施计划存根（✅ 2026-10-07 实施合并；任务级细节见 git 历史）
- [`2026-08-26-system-rbac-design.md`](./2026-08-26-system-rbac-design.md)：RBAC 设计定稿（§10 资源级 RBAC 通用化等后续议题仍有效；现行权威见 [`../../permission-architecture.md`](../../permission-architecture.md)）

## 使用约定

- 需要追溯设计演进、历史迁移或旧命名来源时，再阅读这里。
- 如果本文档与当前代码或正式文档冲突，以当前代码和正式文档为准。
