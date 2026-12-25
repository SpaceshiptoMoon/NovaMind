# Elasticsearch 知识空间索引字段定义

> 来源代码：
> - Mapping 定义：`backend/src/shared/storage/index_schema.py` — `DefaultIndexSchema.build_create_body`（由 `elasticsearch_client.py` 消费）
> - 全模态 chunk 写入：`backend/src/features/knowledge_space/services/pipeline_steps.py` — `build_es_chunks()`（统一构造器，文本/图片/音频/视频四分支共用；图片已并入共享后置尾，不再有独立写入通路）
> - 搜索模式：`backend/src/shared/storage/elasticsearch_client.py` — `search_by_mode()`

---

# 当前字段（代码现状，2026-12-24 对账）

## 一、Mapping 定义（`index_schema.py` — `DefaultIndexSchema.build_create_body`）

创建索引时所有空间共有的字段（完整逐字段说明见同目录
`elasticsearch-index-structure.md`）：

```python
properties = {
    "space_id":             {"type": "long"},
    "kb_id":                {"type": "long"},
    "document_id":          {"type": "long"},
    "chunk_id":             {"type": "keyword"},          # 同时作为 doc _id
    "chunk_index":          {"type": "integer"},
    "content":              {"type": "text", ...},         # 可配 analyzer/ik 分词
    "embedding":            {"type": "dense_vector", ...}, # dims=1024默认, cosine
    "questions":            {"type": "text", ...},         # 假设问题
    "question_embeddings":  {"type": "nested", ...},       # {vector: dense_vector}
    "chunk_type":           {"type": "keyword"},           # text | image | video | audio | wiki_page ...
    "lifecycle_status":     {"type": "keyword"},           # 文档生命周期（kb-ops），检索排除 superseded/archived
    "image_url":            {"type": "keyword"},
    "media_url":            {"type": "keyword"},           # 音/视频原文 URL
    "metadata": {                                          # 显式声明 26 个子字段
        "page_number":      {"type": "integer"},           # QA 引用主键（chunk 首页）
        "parser":           {"type": "keyword"},           # 解析策略名（build_es_chunks 稳定写入）
        "parser_class":     {"type": "keyword"},           # 解析器类名
        "content_hash":     {"type": "keyword"},           # 内容哈希（document.file_hash）
        "wiki_slug":        {"type": "keyword"},           # wiki 页同步（chunk_type=wiki_page）
        "wiki_title":       {"type": "keyword"},
        "wiki_page_type":   {"type": "keyword"},
        "start_time":       {"type": "float"},             # 音/视频分段（秒）
        "end_time":         {"type": "float"},
        "speaker_id":       {"type": "keyword"},           # ASR 说话人分离
        "confidence":       {"type": "float"},             # ASR 转写置信度 0~1
        "frame_paths":      {"type": "keyword"},           # 视频帧图路径列表
        "frame_indices":    {"type": "integer"},
        "doc_tags":         {"type": "text", "fields": {"keyword": ...}},  # 用户自定义标签
        "chunk_pages":      {"type": "integer"},           # 引用溯源页码列表
        "chunk_entry_source_ids": {"type": "keyword"},
        "chunk_entry_kinds":      {"type": "keyword"},
        "chunk_entry_count":      {"type": "integer"},
        "figure_image_links":     {"type": "nested", ...}, # PDF figure 图片链接
        "figure_image_count":     {"type": "integer"},
        "chunk_role":       {"type": "keyword"},           # 句窗口/父子分块角色
        "parent_chunk_id":  {"type": "keyword"},
        "expansion_type":   {"type": "keyword"},
        "expansion_window_size": {"type": "integer"},
        "content_type":     {"type": "keyword"},
        "section_anchor_chunk_id": {"type": "keyword"},
    },
    "file_info": {
        "filename":         {"type": "keyword"},
        "file_type":        {"type": "keyword"},
    },
    "created_at":           {"type": "date"},
    "updated_at":           {"type": "date"},
}
```

> 历史注记：`section_title` / `char_start` / `char_end` / `duration` 四个子字段
> 已从 mapping 删除（2026-11-18 对账后收口）；`parser` / `parser_class` 为新增
> 显式声明（此前由 dynamic mapping 推断 text+keyword 双写）。存量索引中已动态
> 映射的同名字段不受影响。

## 二、实际写入的字段

统一入口 `pipeline_steps.py` `build_es_chunks()`；`questions`/`question_embeddings`
初始为 `[]`、由 `run_post_parse_tail` 问题生成步骤填充，`embedding` 由向量化步骤
追加。四个分支（text/image/audio/video）共用同一骨架字段，metadata 按分支携带
各自子集；未知自定义切分元数据收进 `metadata.custom`（白名单外键，sanitize 限长
限深防 mapping 膨胀；`entry_bboxes` 显式排除不入 ES）。

### 公共骨架（四分支都写）

```
space_id / kb_id / document_id / chunk_id（{doc_id}_{i}）/ chunk_index / content
chunk_type（text | image | video | audio）
lifecycle_status   ✅  文档生命周期冗余（上传即 active；kb-ops 检索排除式过滤依赖）
media_url          ✅  MinIO 对象名（parse/媒体产物）
file_info.filename ✅
file_info.file_type ✅
metadata.content_hash ✅（document.file_hash）
metadata.doc_tags  ✅（文档级用户标签冗余到 chunk，检索 pre-filter 即时生效）
questions / question_embeddings ✅（[]，QG 开启时填充）
created_at         ✅（now_china().isoformat()）
embedding          ✅（向量化步骤追加）
updated_at         ❌ 不写入
```

### 文本 chunk 的 metadata 追加

`parser` / `file_type` / `parse_summary` 展开 / `chunk_entry_kinds` /
`chunk_entry_source_ids` / `chunk_pages` / `chunk_entry_count`（引用溯源链）、
`page_number`（有页码时 = chunk_pages 首元素）、`figure_image_links` +
`figure_image_count`（文档级 PDF figure 全集，便于检索时提供完整图文上下文）、
关系元数据（`chunk_role` / `parent_chunk_id` / `expansion_type` /
`expansion_window_size`——sentence_window/parent_child；`content_type` /
`section_anchor_chunk_id`——hierarchical 章节锚点）、其余自定义键收进
`metadata.custom`。

```
image_url           ❌ 文本分支不写
```

### 图片 chunk

已并入共享后置尾：走 `build_es_chunks(chunk_type=IMAGE)`（图片解析产出描述文本
后照常切分/向量化/问题生成/索引），不再是"单 chunk、无 QG"的独立通路。

```
image_url           ✅（== media_url，图片文件本身）
metadata            ✅ 关系元数据同样可携带（line_aware=False 的切分产物）；无 start_time/end_time
```

### 音频 chunk

```
metadata.start_time / end_time ✅（分段秒；出口统一 float）
metadata.confidence / speaker_id ✅（有数据才写键）
image_url           ❌ 不写（历史分支曾填音频文件路径，已被删除——预览源由 media_url 单独承担）
```

### 视频 chunk

```
metadata.start_time / end_time ✅
metadata.frame_paths ✅（按 chunk 的 frame_indices 映射抽帧产物路径）
image_url           ✅（该 chunk 首帧的 MinIO path 作缩略图；无首帧时为空串——非 media_url）
```

> QG 由 `pipeline_config["question_generation"]["enabled"]` 控制，四模态统一经
> `run_post_parse_tail` 生成（见 `knowledge-architecture-navigation.md`）。QG 关闭时
> `questions`/`question_embeddings` 保持 `[]`。

## 三、搜索模式与字段对应

### 已注册到 `search_by_mode()` 的 9 种模式（`elasticsearch_client.py:1155` 起）

| 模式 | 搜索字段 | 算法 |
|------|---------|------|
| `content_bm25` | `content` | BM25 |
| `content_vector` | `embedding` | KNN |
| `content_hybrid` | `content` + `embedding` | RRF 融合 |
| `question_bm25` | `questions` | BM25 |
| `question_vector` | `question_embeddings.vector` | KNN（nested） |
| `question_hybrid` | `questions` + `question_embeddings.vector` | RRF 融合 |
| `all_bm25` | `content` + `questions` | BM25 加权 |
| `all_vector` | `embedding` + `question_embeddings.vector` | RRF 融合 |
| `all_hybrid` | 全部 4 个字段 | 4 路 RRF 全融合 |
