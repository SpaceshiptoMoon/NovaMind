# Knowledge Architecture Navigation

## Purpose

This document describes the current canonical backend knowledge-base structure.

## Final Structure

### Feature Layer（业务编排）

- `backend/src/features/knowledge_space/`
  - 所有权：API、业务编排、持久化、schemas、权限、任务（tasks/）
  - 管道入口与三模态共享后置尾都在 `services/document_pipeline.py` / `services/media_processing.py`
  - Wiki 生成管道在 `services/wiki_ingest_service.py`（解析完成后 LLM 整理互链页面，详见 `wiki-architecture.md`）
  - 直接消费 engines/document 的解析、切分、媒体处理与 DeepDoc 实现

### Engine Layer（纯逻辑实现）

- `backend/src/engines/document/pipeline/` — 解析管道（DocumentLoader / DocumentProcessor / DocumentRegistry）
- `backend/src/engines/document/splitters/` — 切分器（8 策略：recursive / fixed_size / markdown / semantic / delimiter / sentence_window / parent_child / hierarchical）
- `backend/src/engines/document/converters/` — 文档格式转换器
- `backend/src/engines/document/media/` — 音频（ASR）、视频（抽帧）、VLM、OCR 处理
- `backend/src/engines/document/integrations/deepdoc/` — DeepDoc 集成（vendored，自包含）
- `backend/src/engines/question_generation/` — 假设问题生成引擎（直收 LLM 客户端）
- `backend/src/engines/wiki/` — Wiki 纯函数件（linkify/dedup/handles/slug/taxonomy）
- `backend/src/engines/rag/` — 检索引擎（RetrievalEngine/QueryRewriter/SearchMode）
- 依赖方向（2026-10-29 模块化治理后）：R1 全图 import 无环（机器门禁 Tarjan SCC）；
  **engines 零 features/setting 引用**（含 TYPE_CHECKING），引擎接口签名不携带业务服务
  形状——客户端/客户端工厂/存储接口由业务层注入（R4 已反转，详见 backend/AGENTS.md）

### Shared Layer（跨 feature 复用）

- `backend/src/shared/document/readers/` — 文档读取器（PDF/DOCX/TXT/HTML/MD）
- `backend/src/shared/document/validation/` — 文件校验
- `backend/src/shared/storage/` — ES/MinIO/Redis 客户端与工厂

## Runtime Flow

```text
features/knowledge_space/services/
  ├── execute_document_pipeline (文本入口)
  ├── process_audio_document  (音频入口)
  ├── process_video_document  (视频入口)
  └── _process_image_document_static (图片入口，独立通路)

三模态（文本/音频/视频）管道形态（后置尾 helper 已下沉 `services/pipeline_steps.py`）：
  解析(转换器/deepdoc) → persist_parsed_text(MD → MinIO)
               → run_post_parse_tail(切分 → 向量化 → QG → 索引)
                   ├── split_md_text / prechunked
                   ├── build_es_chunks（统一 ES chunk 构造器）
                   ├── generate_embeddings
                   ├── generate_questions_for_chunks（由 pipeline_config 控制）
                   └── get_es_client → bulk_index_chunks

图片管道独立，不走共享后置尾（单 chunk、无 QG、es_chunk 形状不同）。

文档成功终态后（可选）触发 Wiki 生成：`tasks/document_tasks.py` → `tasks/wiki_tasks.py`
→ `services/wiki_ingest_service.py` 四阶段 Map-Reduce（候选 → 引文标注 → 写页 → 收链）。
Wiki 页面以 `chunk_type="wiki_page"` 入 ES 向量库（`services/wiki_es_sync.py`），检索时
参与加权（rerank 之后命中项分数 ×boost_factor，factor 入缓存键；详见 `wiki-architecture.md`）。
```

## Directory Guide

### `backend/src/features/knowledge_space/`

- `api/` — FastAPI 路由
- `models/` — SQLAlchemy ORM 模型
- `repository/` — 持久化查询
- `schemas/` — Pydantic schemas
- `services/` — 业务编排（管道入口、任务编排、检索、向量化、QG、成员权限、审计）
  - 检索双入口：单库 `search_service.py`（SearchService，`retrieve_for_kb` 为单库检索公共段）
    与跨空间全局 `global_search_service.py`（GlobalSearchService 继承前者，
    `POST /api/v1/search`：可访问空间解析 → 按库 fan-out → RRF 融合 → 逐空间文档级权限过滤 → 单次 LLM 回答）
- `tasks/` — arq worker 任务定义与异常处理
- `prompts/` — Feature 专属 prompt 模板

### `backend/src/engines/document/`

- `pipeline/` — DocumentLoader / DocumentProcessor / DocumentRegistry（按文件类型路由 Reader）
- `splitters/` — chunk 切分器
- `converters/` — 文档格式转换器
- `media/` — audio / video / vlm / OCR 多模态处理（`media/image/` 仅占位，图片理解在 `media/vlm/`）
- `integrations/deepdoc/` — DeepDoc 集成（vendored，详见 `docs/deepdoc/deepdoc-integration.md`）

### `backend/src/shared/document/`

- `readers/` — 跨 feature 文档读取器
- `validation/` — 跨 feature 文件校验（FileValidator）

### `backend/src/shared/storage/`

- `client_factory/` — ES/MinIO/Redis 客户端工厂
- `elasticsearch_client.py` — ES 操作封装
- `minio_client.py` — MinIO 操作封装

## Pipeline Node Names（统一后）

| 节点 | 文本 | 音频 | 视频 |
|------|------|------|------|
| 解析/转换 | `parsed` | `transcription_done` | `frames_extracted` → `descriptions_generated` |
| 切分 | `split` | `split` | `split` |
| 向量化 | `embedded` | `embedded` | `embedded` |
| 问题生成 | `question_generation` | `question_generation` | `question_generation` |
| 索引 | `indexed` | `indexed` | `indexed` |

后四个节点（split/embedded/question_generation/indexed）三模态统一由 `run_post_parse_tail`（`services/pipeline_steps.py`）管理。

## Import Guidance

- `novamind.features.knowledge_space.services...` — 业务编排
- `novamind.engines.document...` — 解析管道、切分器、媒体处理、DeepDoc
- `novamind.shared.document.readers...` — 跨 feature 读取器
- `novamind.shared.storage...` — 存储客户端
- `novamind.shared.utils...` — 仅通用工具

## 切分策略选型

8 种切分策略的行为与检索质量实测矩阵见 [`docs/splitting-strategy-matrix.md`](../../splitting-strategy-matrix.md)（含按文档形态的选型建议与检索质量 A/B 数据）；检索质量回归门禁：`backend/scripts/eval_regression_baseline.py`。

## 缓存键/TTL 速查

> 来源：缓存优化交接（[`../../handover/historical/cache-optimization-handover-2026-11-14.md`](../../handover/historical/cache-optimization-handover-2026-11-14.md)），
> 事实时点 2026-11-14；「位置」列的文件行号以当时代码为准，接手时按键前缀全文检索核对。
> 命中率观测入口：`/health/detailed` 的 `cache_stats`（进程内计数，多 worker 各计各的）。

| 前缀 | TTL | 失效 | 位置 |
|---|---|---|---|
| `auth:status:{uid}` | 60s | 写入口统一失效 + 提交后二次删 | user_repository:297 |
| `sesscenter:{uid}:{limit}` | 60s | 无（每轮对话 touch updated_at） | agent_service:527 |
| `notif:unread:{uid}` | 30s | send/mark_read/mark_all_read 即时 | notification_service |
| `kbstats:{kb_id}` / `kbstats:batch:{sig}` | 60s | 无（前端轮询场景容忍） | document_repository |
| `gapstats:{space}:{sig}` | 300s | 无 | space_stats_service |
| `wikistats:{space_id}` | 60s | 无 | wiki_repository |
| `presign:{bucket}:{object}:{expires}` | expires-600 | 无（路径不可变） | url_signing |
| `emb:{md5(model)}:{md5(text)}` | 1800s | 无（确定性调用） | retrieval_engine._embed_cached |
| `rw:{strategy}:{config_sig}:{query}` | 600s | 无（TTL 收敛模板变更） | search_service |
| `search:{kb_id}:...` | 3600s | 文档生命周期/标签/wiki 重建显式清扫（存量） | retrieval_engine |
| 用户/空间/哈希去重/RBAC/AppGate | 存量不变 | 见各仓储 | 存量 |

`emb`/`rw` 缓存键中的客户端身份不是裸模型名，而是 `client_cache_signature()`（`base_model.py`）
＝ md5(base_url | model | 子类追加配置)——同名模型跨提供商/归一化开关不同不静默串键；
新增影响输出的构造级配置时往 `self._cache_sig_extra` 追加。
