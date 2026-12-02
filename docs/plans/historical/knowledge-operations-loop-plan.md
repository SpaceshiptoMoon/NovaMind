# 知识运营闭环开发计划（KB-OPS Loop）

> **状态**：✅ 2026-10-02 八批次（O1/O2/A1/A2/B1/B2/C/D + 前端）全部完成并入 main，本文已压缩为存根（2026-12-03 文档整理，原计划正文见 git 历史）。
> **当前事实**：见 [`docs/knowledge-space/current/kb-ops-loop-summary.md`](../../knowledge-space/current/kb-ops-loop-summary.md)。
> **设计推演**：见 [`docs/knowledge-space/process/knowledge-operations-loop-design.md`](../../knowledge-space/process/knowledge-operations-loop-design.md)（痛点 → 归因模型 → 回路 → 路线图）。

## 批次清单

O1（新 feature `knowledge_ops` + 事件账本 + 问答主链路埋点）→ O2（引用点击 + 会话内改写识别 + 事件查询 API）→ A1（异步归因流水线，四分归因写回）→ A2（gap 清单 + 管理视图 + 周报）→ B1（文档生命周期状态机 + 检索侧 active 过滤）→ B2（替换建议 + 复审提醒）→ C（质量基线，eval 编排）→ D（治理增强：重复视图 / 矛盾建议队列 / 贡献者视图）。

## ⚠ O1 落地修正

> **⚠ O1 落地修正（2026-10-01，A1 开工必读）**：实际实现与下述原计划有出入——
> **query 事件不进账本**。账本只记「无归宿事件」（`query_reformulate` / `citation_click` /
> `attribution`），因为 main 已有「批次 2b 知识缺口看板」：retrieval_meta 落
> `question_answers.extra` + `knowledge_space/space_stats`（KPI/趋势/零命中 TopN/低分列表），
> 已覆盖 query 侧观测，重复建账只会双口径。**A1 的「低置信/拒答事件」来源是
> question_answers（answer_status 口径），不是 kb_events 的 query 行**；归因写回同样
> 遵循事件空间锚点从会话配置兜底（RAG 绑定在 session_config，消息行无 space_id）。
> 下文保留原计划文本仅供对照实现差异。

注：块尾所述"下文保留原计划文本"的原计划正文（批次详单 / 横切约定 / 风险表 / 里程碑）已于 2026-12-03 整理时移除，全文见 git 历史。
