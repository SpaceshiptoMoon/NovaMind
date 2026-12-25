# Wiki 生成与浏览架构

> 最后更新：2026-12-15（图谱 tab 重写为 D1 风格自绘 canvas）。Wiki 机制移植自腾讯 WeKnora；纯函数件（linkify/dedup/handles/slug/taxonomy）已下沉 `engines/wiki/`（通用引擎域），持久化（四表 ORM/仓储）、ES 同步、任务编排、API 留 `features/knowledge_space/`（不建独立 feature）。
> 端到端实测通过：16 页 / 72 互链 / 0 孤儿，编辑-版本-回滚-Agent 工具全链路可用。
> 2026-09-22 对齐 WeKnora 补齐 reparse/retract 语义四批（retract worker / reparse scrub / refs 替换 / 清理收敛），见「重解析与删除语义」。
> 2026-11 阅读页改造与配套后端：导航徽标 / 类型筛选 chips / 可信度条 / 反向链接 / snippet 高亮；文档级 wiki-references 反查端点；synthesis/comparison 入侧栏索引。见「API」「Agent 工具」「前端」。

## 定位

文档解析完成后，LLM 管道把知识库文档自动整理成**互相链接、带引用溯源、可编辑可回滚**的 Markdown 页面（实体页 / 概念页 / 摘要页）。Wiki 是知识库的**浏览层升级**，同时**深度参与 RAG 检索链路**：

- **入 ES 检索 + 加权**（批5 检索对齐）：published 页以 `chunk_type="wiki_page"` 同步进 ES 向量库（`services/wiki_es_sync.py`，任务侧 `_sync_wiki_pages_to_es`）；检索时 KB 启用 wiki 则命中项分数 ×1.3（`config.wiki.boost_factor` 可调）并稳定排前（`engines/rag/retrieval_engine.py` WikiBoost 阶段，rerank 之后执行，factor 入缓存键）——**LLM 预合成的互链知识优先于原始 chunk**。
- **引用强制接地**：写作前先做 chunk 级引文标注，无 citation 的候选不写页（反幻觉）。
- **slug 连续性**：文档重解析时提示词强制复用旧 slug，页面身份稳定。
- **前端可辨识**：检索结果页对 wiki 命中显示「Wiki 综合条目 · 检索加权中」徽标，点击直达 wiki 页（`metadata.wiki_slug`）。

## 数据模型（`models/wiki.py`）

| 表 | 说明 |
|---|---|
| `wiki_pages`（WikiPage） | 页面主表：slug/title/page_type(summary,entity,concept,synthesis,comparison)/content/summary/aliases/category_path(扁平目录路径)/source_refs/chunk_refs/in_links/out_links/version/last_edit_source |
| `wiki_page_revisions`（WikiPageRevision） | 版本快照，唯一约束 `(page_id, version)`，两级保留（软 50 只清 pipeline 来源 / 硬 200 全清） |
| `wiki_page_issues`（WikiPageIssue） | 问题登记（实体混淆/事实矛盾/过期等），人工与 Agent 共用闭环 |
| `wiki_ingest_records`（WikiIngestRecord） | 生成任务履历：status(PENDING/RUNNING/DONE/FAILED/CANCELLED) + step_progress JSON（崩溃可见） |

**软删唯一约束**：`deleted_flag BIGINT`（0=存活，删除写时间戳）配唯一索引 `(kb_id, slug, deleted_flag)`。MySQL 无 partial index，不要改回 Postgres 方案。

**配置段**：`KnowledgeBaseConfig.wiki: WikiGenerationConfig`（enabled / llm / vector_index_enabled（默认 True；False=Wiki 页仅浏览层、不同步 ES 向量索引，2026-12-18 加入） / granularity(focused,standard,exhaustive) / max_pages_per_ingest / content_instructions / extraction_instructions / boost_factor——检索加权系数，None=默认 1.3），见 `schemas/knowledge_base_schema.py`。

## 生成管道（`services/wiki_ingest_service.py`）

四阶段 Map-Reduce：

```text
Pass 0 候选抽取   LLM 抽实体/概念 slug 骨架；提示词喂入 KB 已有 slug（slug 连续性）
Pass 1 引文标注   chunk 分批 → LLM 标注 {slug: [chunk_id]}；无引用的候选直接丢弃
Reduce 写页       并发生成 SUMMARY + Markdown 正文（[[slug|title]] 互链、只用已标注 chunk 原文）；
                  已有页面走合并更新（内容变化才 bump version，旧版先快照）
Finalize 收尾     in/out_links 双向对齐、死链剔除、revision 两级裁剪（纯代码无 LLM）
```

并发与锁：

- **per-KB Redis 锁** `wiki:kb_lock:{kb_id}`（TTL 30min），拿不到 raise `TransientBusyError` 延后重入队。
- **LLM 并发控制只在 `_call_llm_text` / `_call_llm_json` 单层获取** `asyncio.Semaphore(4)`。
  ⚠️ 严禁在外层再嵌套获取同一 Semaphore——嵌套获取会死锁（外层持锁者等内层许可，许可被「持一半」的协程占死，gather 永久挂起且无日志）。
- **DB 写串行**：AsyncSession 不安全于 gather 并发写，页面落库在 gather 之外逐个执行。

触发与重入：

- 文档解析成功终态后 `_trigger_wiki_ingest_if_enabled` 自动入队（`tasks/document_tasks.py`，try/except 吞异常不影响文档任务）；REPROCESS 重解析天然复用。
- **REPROCESS 开始时先清洗 pending wiki**（`scrub_pending_wiki_ingest`，见下节）。
- 存量文档补算走 `POST .../wiki/rebuild`（逐文档入队）。
- arq 任务 `process_wiki_ingest_task`（`tasks/wiki_tasks.py`，嵌入式 worker，已注册进 `startup_manager.py` worker functions）。

## 重解析与删除语义（2026-09-22 对齐 WeKnora 四批）

文档 reparse / 删除与 wiki 生命周期的四条契约：

1. **删除路径双保险清 ES 向量**（`702af0e`）：
   - 同步路径：`document_query_service.delete_document` commit 后 best-effort 按 slug 反查页面 → `WikiEsSyncService.delete_page`，失败仅 warning 不阻断删除。
   - 异步兜底：`process_wiki_retract_task` 已注册进 `startup_manager.py` worker functions——删除入队的 retract job 真正执行（此前未注册，已删页的 `wp-{page_id}` 向量永久残留且检索命中）。
2. **REPROCESS 前清洗 pending ingest**（`25283e5`，对齐 WeKnora `scrubWikiPendingIngest`）：
   - `WikiIngestStatus` 新增 `CANCELLED = 4` 终态（`/ingest/status` 返回 `"cancelled"`）。
   - force_full_reset 分支开头 `scrub_pending_wiki_ingest(kb_id, document_id, reason)`：PENDING/RUNNING 履历 mark_cancelled + `purge_wiki_ingest_jobs`（Redis 键手术清 arq job/retry/in-progress 三键，手法同 `document_task_tracking.purge_document_jobs`）。
   - 不写墓碑、不删页——页面去留由新一轮 ingest 的合并更新接管。
   - 兜底：worker 步骤 2 发现本 job 对应履历已是 CANCELLED → 直接 `skipped: cancelled_by_reprocess`；长管道进行中遇 CANCELLED 提前返回。
3. **refs 同文档替换**（`3463413`，对齐 WeKnora re-annotate）：`upsert` 的 source_refs/chunk_refs 合并从 append-union 改为「同文档替换再 union」——本次调用携带的 doc id 其旧贡献先剥除再并入；reparse 后旧 chunk_refs（`{doc}_{idx}`，idx 随新切分漂移）不再指向已清掉的 ES chunk 永久残留。doc 集合从 source_refs 派生；传 `[]` 的用户/Agent 编辑 doc 集合为空集，行为不变。
4. **清理与链接重建收敛**（`cc6d8f0`）：
   - ES 向量清理收敛 `wiki_es_sync.delete_pages_vectors(space_id, page_ids)`（best-effort warn 不抛）——retract 任务、lint autofix（软删页）共用。
   - 链接重建收敛 `WikiPageRepository.rebuild_links(kb_id)`（flush-only）——管道 Finalize / retract 收尾 / lint 修复三处共用；`_finalize` 保留快照裁剪独有部分；`update_auto_linked_content` 差量语义不变。

## API（`api/wiki_routes.py`）

前缀 `/api/v1/spaces/{space_id}/knowledge-bases/{kb_id}/wiki`：

- 读：`GET /pages`、`GET /pages/{slug:path}`、`GET /pages/{slug:path}/sources`、`GET /index`（按类型分组；2026-11 起五类全组，synthesis/comparison 也入侧栏索引）、`GET /search`、`GET /stats`、`GET /ingest/status`、`GET /graph`、`GET /lint`、`GET /lint/semantic`（语义质检，2026-12-22 新增，需 EDITOR——以 KB 创建者凭证耗 LLM 配额）、`GET /issues`
- 写：`POST /pages`、`PUT /pages/{slug:path}`（version 乐观锁，冲突 409）、`DELETE /pages/{slug:path}`（软删）、`POST /issues`（报告页面问题，Agent `wiki_flag_issue` 与人工共用）
- 版本：`GET /revisions/{slug:path}`、`GET /revisions/{slug:path}/{version:int}`、`POST /revert`
- 运维：`POST /rebuild`、`POST /lint/autofix`（死链剥除/空页归档/失效来源回收）、`PUT /issues/{issue_id}/status`

⚠️ **路由注册顺序**：`/pages/{slug:path}/sources` 必须注册在 `/pages/{slug:path}` **之前**——`:path` 转换器贪婪吞掉后缀，顺序反了 sources 永远 404。`/revisions/{slug:path}/{version}` 还需 `:int` 转换器。

**版本语义**：仅用户可见字段（title/content/summary/page_type/status）变更才 bump version；链接维护等簿记写不动 version。回滚 = 用旧版内容创建新版本（`edit_source=revert`），可再回。

**文档级反查**（2026-11，`api/document_routes.py`）：`GET /api/v1/spaces/{space_id}/knowledge-bases/{kb_id}/documents/{document_id}/wiki-references` —— 按 source_refs 反查引用该文档的存活页（复用 retract 反查 + 逐页精确项二次防御），文档详情页「已纳入 Wiki」反向条数据源。

## Agent 工具（已剥离）

> 2026-11-15：`features/agent/`（含 wiki_tools 8 个工具）已随工作台整体剥离；wiki 的对外消费出口为 `agent_api` MCP（kb_search），wiki HTTP 端点保留。以下为历史设计存档。

类名 `WikiTool`（非 Toolset），8 个工具：

- `wiki_search(kb_id, query, limit?)` / `wiki_read_page(kb_id, slugs)` — 读（单 KB 关键词搜索；读页一次最多 5 个 slug）
- `wiki_write_page(kb_id, slug, title, content, page_type, summary?)` — 仅 synthesis/comparison 两类（跨文档综合页，Agent 专属），EDITOR+ 权限，`[[slug|...]]` 出链对已有 slug 校验
- `wiki_replace_text(kb_id, slug, old_text, new_text)` — 单页内精确文本全量替换（bump version，旧版先快照；修小错不整页覆盖）
- `wiki_rename_page(kb_id, slug, new_slug)` — 改 slug 并自动改写全 KB `[[旧slug]]` 互链（新 slug 须保持同类型前缀）
- `wiki_flag_issue(kb_id, slug, issue_type, description)` — 报问题进 `wiki_page_issues`，与人工处理共用闭环
- `wiki_read_issue(kb_id, issue_id?|slug?)` — 读单个问题，或按页列 pending 问题
- `wiki_update_issue(kb_id, issue_id, status)` — 更新问题状态（resolved/ignored/pending），闭合处理环

## 前端

- **`views/space/WikiBrowserView.vue`**（2026-12-15 双模式重构）：**图谱 / 知识 双模式**，分段开关或 G/W 按键切换（输入态防误触），替代原「浏览/图谱/问题」三页签嵌套；问题闭环（统计 + lint + 登记）收纳进带角标的侧抽屉；图谱模式顶栏工具条（ego 选择/缩放按钮/提示）与 Wiki 生成横幅按用户要求移除——ego 切换靠双击节点、缩放靠滚轮，生成失败状态去知识库配置页查看。图谱模式 = 自绘 canvas 星系图，单击节点开抽屉速读、CTA「在知识模式打开」切到知识模式定位该节点正文；知识模式 = 原浏览三栏（列表/正文/TOC）。浏览 = 左列表 + 右 MD 正文 + 来源折叠面板；`[[slug|title]]` 渲染前正则替换为 `<a data-slug>` 再 `renderMarkdownWithToc`；编辑抽屉（乐观锁 409 提示）+ 历史抽屉（行级 diff + 回滚，diff 在 `utils/wikiDiff.ts`）；生成中顶部横幅轮询 `/ingest/status`。2026-11 阅读页改造：侧栏类型筛选 chips（全部/单类型）、搜索 snippet 关键词 `<mark>` 高亮、正文页可信度条（来源数点击展开来源面板）、「引用此页的页面」反向链接折叠面板、右栏本页目录滚动高亮；KbSidebar 的 Wiki 导航项徽标（生成中 `⟳` / 待处理问题数）也由本视图供给。2026-12-15 D1 风格统一（与图谱模式同语言）：容器星云晕环境光（is-dark 成对）、知识模式去卡化 + 极简去盒化（标杆 Vite Docs/Obsidian Help 拆解：单一底色 + 竖 hairline 分列、纯文字导航、色点只标类型、无框线胶囊卡片）、34px 页头大标题 + h2 发丝线、TOC 纯排版主色激活、类型 chip 统一为「辉光色点 + 标签」图例语言（知识模式筛选与问题抽屉统计共用）、折叠件去 EP 盒框；问题抽屉统计条/工具栏/卡片玻璃化 + 待处理问题琥珀强调条 + 悬停浮起。2026-12-16 调研增补（Vite/Obsidian/GitBook/Docusaurus 实拍 + 行业盘点）：页头面包屑「类型 › 标题」、文章底部「相关页面」区（互链/反链辉光卡组，反链折叠项移除）、⌘K 走既有全局 CommandPalette（避免重复造轮子）。
- **`views/space/DocumentDetailView.vue`**：文档 meta 区「已纳入 Wiki」反向条——`documentApi.getWikiReferences` 打文档级 wiki-references 端点，点击 slug 直达 wiki 页，无引用不显示。
- **`components/knowledge/WikiGraphPanel.vue`**（2026-12-15 D1 深空发光风格重写）：自绘 canvas 力导向图，物理引擎下沉 `utils/wikiGraphPhysics.ts`（纯函数，`utils/__tests__/wikiGraphPhysics.test.ts` 单测覆盖斥力/弹簧/向心/缓动/搜索匹配）。辉光盘节点按 link_count 开方加权；悬停邻域聚光 + 玻璃预览卡（摘要取自 listPages 轻量列表）；单击节点右侧抽屉页内读全文（`getPage` 拉正文，[[slug|title]] 内链跳对应节点，「在知识模式打开」上抛 select——**行为变更：单击不再直接切页**）；标题/slug/别名搜索实时高亮 + 下拉 + Enter 直达；图例点击筛选类型层；双击节点 ego 邻域（服务端模式，语义不变）、双击空白复位；拖节点固定（4px 容差区分点击）。light/dark 双主题随 CSS 变量切换（星云晕/辉光强度成对）。停帧策略：布局收敛后 RAF 空转近零 CPU。⚠️ canvas 是 replaced element，absolute+inset:0 不会拉伸，必须显式 width/height:100%。echarts 依赖仅剩知识运营区组件使用。
- **`components/knowledge/KbWikiSection.vue`**：KB 配置「Wiki 生成」步骤（`kbConfig.ts` 的 `applyWikiConfig` / `buildWikiConfigFromForm` 双向转换）。

## slug 规范化

`normalize_slug`：小写、空白与非法符号转 `-`、**保留 `/`（层级 slug）与 CJK 原字符**（未引 pypinyin，URL 美化后续再说）。

## 相关文件

- 模型：`backend/src/features/knowledge_space/models/wiki.py`
- 管道：`backend/src/features/knowledge_space/services/wiki_ingest_service.py`
- 服务（同目录）：`wiki_page_service.py`（写/版本/回滚/问题）、`wiki_query_service.py`（列表/详情/索引/搜索）、`wiki_graph_service.py`（图谱）、`wiki_lint_service.py`（lint/autofix）、`wiki_semantic_lint.py`（语义质检，LLM 判定，2026-12-22）、`wiki_heat.py`（页面热度）、`wiki_retract_service.py`（删除回收）、`wiki_es_sync.py`（ES 同步）
- 仓储：`backend/src/features/knowledge_space/repository/wiki_repository.py`、`wiki_issue_repository.py`
- 路由：`backend/src/features/knowledge_space/api/wiki_routes.py`（`document_routes.py` 另含文档级 wiki-references 反查端点）
- 任务：`backend/src/features/knowledge_space/tasks/wiki_tasks.py`
- Agent（已剥离）：`backend/src/features/agent/tool/builtins/wiki_tools.py`（2026-11-15 移除；wiki HTTP 端点与 MCP kb_search 保留）
- 提示词：`backend/src/features/knowledge_space/prompts/templates.py`（`wiki_` 前缀 13 个模板键：candidate_slug / chunk_citation / page_modify_system+user / summary_page / dedup / taxonomy_plan / index_intro / index_intro_update + 语义质检四键 wiki_semantic_drift / wiki_semantic_facts / wiki_semantic_grounding / wiki_semantic_type_user，2026-12-23 补注册）
- 前端：`frontend/src/views/space/WikiBrowserView.vue`、`frontend/src/views/space/DocumentDetailView.vue`、`frontend/src/api/knowledge/wiki.ts`、`frontend/src/api/knowledge/document.ts`（getWikiReferences）
