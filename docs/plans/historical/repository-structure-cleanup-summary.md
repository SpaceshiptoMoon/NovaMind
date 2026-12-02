# 仓库结构清理：合并存根

> 状态：**已完成**（结论已吸收进 `backend/AGENTS.md`、`docs/project-structure-navigation.md` 与 `docs/knowledge-space/current/knowledge-architecture-navigation.md`）。
> 本文由原四篇计划文档（repository-structure-cleanup-plan / execution-plan / implementation / thorough-implementation，约 1000 行）于 2026-12-03 整理合并压缩而成，任务级细节见 git 历史。

## 背景与目标

2026-07 结构清理针对七个结构摩擦点（utils 混装、`backend/src/src/` 兼容桥、docs 散文件、superpowers 孤立目录、根导航分裂、前端无 knowledge 域、`__pycache__` 入库），目标是以低风险批次完成归类，不重写业务逻辑。

## 沉淀下来的方法论（本文保留的核心）

- **三分类法**：把每个目录/文件标注为 `active utility`（现行工具）/ `compatibility layer`（兼容层）/ `transitional shim`（过渡垫片），先盘点再动手。
- **compat 层优先文档化而非搬移**：被广泛 import 的模块，没有兼容路径就不要搬；先把职责文档化（README/导航），移动留待有兼容方案时再做。
- **Out of Scope**（防止清理演变成大重构）：不重写知识库业务逻辑；不做大规模后端架构替换；不碰清理目标之外的前端 feature；不做未经兼容评审的批量旧路径删除。
- **完成判据**：正式文档可读且归位；前端 knowledge 分组一致并经 import 验证；剩余结构风险被文档化而非掩盖；git 历史能以清晰的"仓库组织变更"记录本次清理。

## 结论

全部目标达成或被后续演进覆盖：`backend/src/src/` 兼容桥五目标已全部删除；`frontend/src/components/knowledge/` 域已建立；shared utils 收敛为 crypto/redact/llm_response/text_utils/time_utils 五件。后续两跳演进（shared/knowledge → engines/document；agent 工作台剥离）见 `docs/knowledge-space/process/knowledge-reorg-record.md` 与 `docs/workbench-stripdown-and-knowledge-service-pivot.md`；现行结构权威见 `docs/project-structure-navigation.md`。
