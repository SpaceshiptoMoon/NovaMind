# 文档导航

`docs/` 目录同时包含两类内容：

- 面向外部读者和维护者的正式设计、结构与导航文档
- 研发过程中的计划、交接和阶段性记录

如果你是第一次阅读本仓库，建议先看本页列出的入口，而不是直接从 `plans/` 或 `handover/` 开始。

## 推荐阅读顺序

1. [`../README.md`](../README.md)：项目定位、部署方式、模块总览
2. [`../ROADMAP.md`](../ROADMAP.md)：当前阶段公开路线图
3. [`project-structure-navigation.md`](./project-structure-navigation.md)：仓库与代码结构导航
4. 子系统入口文档：
   - [`knowledge-space/README.md`](./knowledge-space/README.md)
   - [`deepdoc/deepdoc-integration.md`](./deepdoc/deepdoc-integration.md)

## 面向外部读者的主要文档

### 通用导航

- [`project-structure-navigation.md`](./project-structure-navigation.md)：快速定位后端、前端和知识处理相关代码

### 知识空间 / 知识库

- [`knowledge-space/README.md`](./knowledge-space/README.md)：知识空间文档首页，区分当前设计文档和过程性文档
- [`knowledge-space/current/README.md`](./knowledge-space/current/README.md)：当前有效的知识空间设计文档索引
- [`knowledge-space/process/README.md`](./knowledge-space/process/README.md)：知识空间历史与迁移文档索引
- [`knowledge-space/current/knowledge-architecture-navigation.md`](./knowledge-space/current/knowledge-architecture-navigation.md)：知识相关模块导航
- [`knowledge-space/current/document-processing-flow.md`](./knowledge-space/current/document-processing-flow.md)：文档处理流程摘要
- [`knowledge-space/current/knowledge-config-structure-design.md`](./knowledge-space/current/knowledge-config-structure-design.md)：知识配置结构设计
- [`knowledge-space/current/wiki-architecture.md`](./knowledge-space/current/wiki-architecture.md)：Wiki 自动生成与浏览架构
- [`knowledge-space/current/kb-ops-loop-summary.md`](./knowledge-space/current/kb-ops-loop-summary.md)：知识运营闭环总结（事件账本/归因/gap 闭环/生命周期/建议队列/质量基线/治理视图）

### DeepDoc

- [`deepdoc/deepdoc-integration.md`](./deepdoc/deepdoc-integration.md)：DeepDoc 集成说明（2026-12 已对齐单策略 PDF/23 格式/容器递归/全格式修复批次；文末含验收证据节）
- [`deepdoc/ragflow-deepdoc-analysis.md`](./deepdoc/ragflow-deepdoc-analysis.md)：RAGFlow DeepDoc 深度解析与 NovaMind 对比（2026-07 时点调研，历史文档；对比表 NovaMind 侧已过时）

### 平台级架构

- [`splitting-strategy-matrix.md`](./splitting-strategy-matrix.md)：切分策略实测矩阵（8 切分器 × 参数组合的行为层与检索质量 A/B 数据、回归门禁用法）
- [`parsing-test-matrix.md`](./parsing-test-matrix.md)：解析模块测试矩阵（组合空间全覆盖清单与执行记录：文本/图片/音频/视频全模态）
- [`parsing-oss-landscape-2026-10.md`](./parsing-oss-landscape-2026-10.md)：全模态解析开源项目对标调研（2026-10-27：MinerU/docling/marker/RAGFlow 等源码级对标，为 `engines/document` 演进提供输入）
- [`notification-architecture.md`](./notification-architecture.md)：通知系统架构（NotificationService.notify、WS 推送、轮询兜底）
- [`permission-architecture.md`](./permission-architecture.md)：权限体系架构（认证、三级身份、应用门禁、空间角色）
- [`transaction-boundary-conventions.md`](./transaction-boundary-conventions.md)：仓储写操作 `begin_nested()` 事务边界约定
- [`single-process-boundary-conventions.md`](./single-process-boundary-conventions.md)：单进程部署边界约定（进程内状态清单、多 worker 故障形态、水平扩展演进路径）
- [`workbench-stripdown-and-knowledge-service-pivot.md`](./workbench-stripdown-and-knowledge-service-pivot.md)：工作台剥离与知识服务定位转型全档（2026-11-15 决策动机、实施过程、教训与最终形态）
- [`multi-agent-parallel-development-workflow.md`](./multi-agent-parallel-development-workflow.md)：多 Agent 并行开发的 worktree 工作流

### UI 设计

- [`ui-design-guidelines.md`](./ui-design-guidelines.md)：前端设计规范——去「AI 味」的视觉 token 使用说明（token 权威值为 `frontend/src/assets/base.css`）
- [`ui-reference-sites.md`](./ui-reference-sites.md)：UI 参考网站清单（2026-10-02 逐站实测的设计参考来源与免费边界）

### 知识服务出口（agent_api）

- [`agent/api-reference.md`](./agent/api-reference.md)：**对外 API 使用总参考**——三个消费面（MCP kb_search / OpenAI 兼容网关 / API key 管理）的认证、契约、参数与错误格式
- [`agent/claude-code-mcp-setup.md`](./agent/claude-code-mcp-setup.md)：Claude Code 直连 NovaMind 知识库（MCP）配置指南——API key 创建、注册、使用与 key 管理
- [`agent/openai-gateway.md`](./agent/openai-gateway.md)：OpenAI 兼容网关使用指南（/v1/chat/completions）
- [`skill-package/novamind-kb/SKILL.md`](./skill-package/novamind-kb/SKILL.md)：NovaMind 知识库检索 Claude Code Skill 包（MCP kb_search / 脚本双通道，安装见同目录 [`INSTALL.md`](./skill-package/novamind-kb/INSTALL.md)）
- （工作台对话产品的设计与交接文档已归档至 `agent/historical/`、`plans/historical/`，2026-11-15 剥离工作台后产品聚焦知识空间服务）

## 过程性文档

以下目录更多用于保留研发背景，不建议作为首次阅读入口：

- `handover/`：阶段性交接记录（根目录不保留未归档交接；全部已归档至 [`handover/historical/`](./handover/historical/)，其中缓存优化的键/TTL 速查表已提炼至 [`knowledge-space/current/knowledge-architecture-navigation.md`](./knowledge-space/current/knowledge-architecture-navigation.md)），入口见 [`handover/README.md`](./handover/README.md)
- `plans/`：重构、清理和执行计划，入口见 [`plans/README.md`](./plans/README.md)，分为 `active/`（收尾中的工作底稿，当前含已执行完毕的 E2E 用户模拟测试计划）与 `historical/`（2026-12 整理后重复变体已合并为存根，原 `superpowers/` 专项亦并入其中）
- `knowledge-space/process/`：知识模块重组和改造过程文档（重组三部曲已合并为 `knowledge-reorg-record.md`）

如果你需要追溯设计演进、评估历史决策，或者接手某一项尚未完成的工作，再进入这些目录会更合适。

## 文档维护约定

- 新增公开能力时，优先更新根 `README.md` 和本页导航
- 新增深度设计文档时，放到最接近对应子系统的目录，并在本页补链接
- 计划、交接、临时分析与落地后的正式文档应分开，避免首页导航被过程文档淹没
