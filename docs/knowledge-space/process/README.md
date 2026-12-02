# 历史与过程文档

本目录保存知识空间重组、迁移和改造过程中的历史材料。

这些文档对理解设计背景、迁移路径和阶段性判断有价值，但它们不是当前仓库状态的唯一事实来源。

## 文档列表

- [`knowledge-reorg-record.md`](./knowledge-reorg-record.md)：2026-09 知识库重组合并记录（原 plan/status/migration-summary 三篇合一；注意其目标结构 `shared/knowledge/*` 后被 `engines/document/*` 二次重构取代，现行结构见 [`../current/knowledge-architecture-navigation.md`](../current/knowledge-architecture-navigation.md)）
- [`IMPROVEMENT-enterprise-kb.md`](./IMPROVEMENT-enterprise-kb.md)：更长期的企业知识库改进草案
- [`knowledge-operations-loop-design.md`](./knowledge-operations-loop-design.md)：知识库数据运营闭环设计（痛点→归因模型→回路→路线图。✅ 2026-10-02 已全量落地，当前事实见 [`../current/kb-ops-loop-summary.md`](../current/kb-ops-loop-summary.md)）

## 使用约定

- 需要接手历史工作、追溯设计演进或解释旧决策时，再阅读这里。
- 如果本目录内容与 `../current/` 或当前代码冲突，以 `../current/` 和当前代码为准。
- 某项历史文档中的结论如果仍然有效，应提炼并迁移到 `../current/` 中，而不是继续把过程文档当正式设计文档使用。
