# Knowledge Base Config Structure Design

## Purpose

This document defines the proposed next-generation knowledge-base config structure for the `knowledge_space` module.

It is intended to serve as a formal design document before implementation.

The main change is:

- move from parser-centric config
- to data-type-centric config

Instead of choosing one global parsing method for all text-like files, the new structure organizes config by modality and then by document type.

## Model-Config Responsibility Boundary (2026-12-17)

Model selection is split by impact on the vector index:

- **Space level (`knowledge_spaces.config.embedding`)**: embedding only — model /
  batch_size / normalize（dimension 由后端自动回填）。Embedding 向量进入空间级
  ES 索引，维度必须全空间一致，因此 embedding 不允许知识库级覆盖。
- **KB level (`knowledge_bases.config`)**: all parsing-precision model choices —
  `parsing.text.pdf/ppt.vlm_model`、`parsing.image/video.vlm_model`、
  `parsing.video.asr_model / steps_llm_model / narrative_llm_model`、
  `parsing.audio.asr_model / clean_llm_model`、`question_generation.llm.model`、
  `wiki.llm.model`。留空统一回落用户默认模型（模型管理页设置的按类型默认），
  ASR 未选择时回落部署配置的本地 faster-whisper 档位。
  VLM 备用模型（vlm_fallback_model）已彻底退场（2026-12-17 移出配置页，
  2026-12-22 起后端 schema 亦删除该字段）：存量 KB 配置中的残留值被 schema
  静默忽略，不再有任何回退语义；配额失败行为只由 `vlm_skip_on_quota_error` 控制。
- **Removed (2026-12-17)**: space-level `config.llm / config.asr / config.vlm`
  已删除——`llm`/`vlm` 本就无后端消费方，`asr` 的唯一消费链（音频解析回退）
  改为「KB 显式选择 → 本地默认」两段。
- **Wiki 向量入库开关 (2026-12-18)**: `wiki.vector_index_enabled`（默认 True）——
  False = Wiki 页仅浏览层、不同步 ES 向量索引；True = embedding 解析/调用失败
  显式报错（error 日志 + 重试解析可重新同步），不再有无向量静默入库兜底。


## Model Config Single-Table (2026-12-18)

模型配置从「实例表 + 模型表」两层收敛为**单表**：`user_model_configs` 每行自带
`base_url` + 加密 `api_key`（`instance_id` 列与 `user_model_instances` 表已删除；
一次性回填迁移 `model_config_backfill.py` 已随 2026-12-22 厂商目录化整体删除，
迁移本身成为历史）。

- 添加模型一步完成：`POST /user/model-configs`（向导单次调用）
- embedding 保存时自动探测维度回写 `extra_config.dimension`；其余类型保存零测试
- 模型测试归模型管理页「测试连接」按钮；使用处只读配置，失败显式报错
- 厂商目录 `GET /model-providers` 改为纯目录下发（无实例统计）
- **extra_config 快照（2026-12-23/24 对齐）**：生成参数快照默认层
  （temperature/max_tokens/top_p/stop/seed，调用显式 > 快照默认 > 类默认）；
  统一键 `thinking`/`top_k` 三线一等贯通（`supports_thinking` 为 deprecated
  存量兼容键，前端已下线）；快照透传口袋 `extra_body`（三线整包并入）、
  `client`（仅 openai 兼容家族，AsyncOpenAI 构造参数）、`prompt_cache_key`
  （仅 openai 兼容家族）。前端键清单与后端消费集由
  `frontend/src/components/user/__tests__/extraConfigDocs.test.ts` 双向锁死
- 模型配置列表支持协议筛选与搜索（2026-12-24，随类型切换复位协议筛选）

## Current Project Status

The current project already has:

- knowledge-base config APIs
- backend config schema and validation
- frontend knowledge-base config page
- runtime logic for text, image, video, and audio pipelines

The current implementation has landed the modality-first structure:

```json
{
  "parsing": {
    "text": {
      "pdf": {
        "strategy": "default | deepdoc | external_ocr | mineru | vlm",
        "parser": "full",
        "ocr_task": "document_parsing | multi_lan",
        "vlm_model": null
      },
      "docx": { "strategy": "default | deepdoc" },
      "excel": { "strategy": "deepdoc" },
      "ppt": { "strategy": "deepdoc | vlm", "vlm_model": null },
      "epub": { "strategy": "deepdoc" },
      "markdown": { "strategy": "default | deepdoc" },
      "html": { "strategy": "default | deepdoc" },
      "txt": { "strategy": "default | deepdoc" },
      "json": { "strategy": "default | deepdoc" }
    },
    "image": {
      "strategy": "vlm | deepdoc_ocr | combined | external_ocr",
      "vlm_model": null
    },
    "video": {
      "strategy": "simple | scene | dedup | grouped | rewrite | frame_seq | video_native | adaptive",
      "frame_interval": 5.0,
      "max_frames": 60
    },
    "audio": {
      "asr_model": null,
      "language": null
    }
  }
}
```

（旧扁平键 `strategy` / `deepdoc_parser_id` / `deepdoc_pdf_mode` 仍在 schema 顶层保留
作迁移入口；`ocr_enabled` 已随 Tesseract 兜底删除、`vlm_description_enabled` 仅作旧
配置迁移键，两者均不再是现行字段。）

This document is the implementation reference for the current codebase.

## Design Goals

1. Make config easier for frontend users to understand.
2. Organize parsing settings by data source, not by internal parser implementation.
3. Avoid exposing backend-only parser IDs directly to frontend users.
4. Make it easier to extend parsing strategies for individual document types.
5. Keep runtime migration low-risk by allowing a compatibility mapping layer.

## Target Config Structure

（2026-07 迁移已完成，本节旧建议结构——含已废弃的 `ocr_enabled` / `vlm_description_enabled`——已删除，历史方案见 git 历史；现行结构见上文「Current Project Status」与下文各模态节。）

## Key Design Principle

Old model:

- choose parsing method first
- then infer which file types it applies to

New model:

- choose data type first
- then choose parsing method for that data type

This is especially important for `text`, where different document types have different parsing requirements.

## Text Parsing Structure

Text parsing is organized by document type:

```json
{
  "parsing": {
    "text": {
      "pdf": { "strategy": "default | deepdoc | external_ocr | mineru | vlm", "parser": "full", "ocr_task": "document_parsing | multi_lan", "vlm_model": null },
      "docx": { "strategy": "default | deepdoc" },
      "excel": { "strategy": "deepdoc" },
      "ppt": { "strategy": "deepdoc | vlm", "vlm_model": null },
      "epub": { "strategy": "deepdoc" },
      "markdown": { "strategy": "default | deepdoc" },
      "html": { "strategy": "default | deepdoc" },
      "txt": { "strategy": "default | deepdoc" },
      "json": { "strategy": "default | deepdoc" }
    }
  }
}
```

Note: `excel` / `epub` only support `deepdoc` — the default mode has no
reader registered in `DocumentRegistry`, so a `default`-strategy request fails
at runtime with an unsupported-file-type error. The backend schema pins these
types to `strategy = "deepdoc"`. `ppt` 另支持 `vlm`（soffice 转图后逐页 VLM
转写 markdown，版面/图表还原度高；需环境具备 soffice，缺失时任务终态失败并
给出安装指引；`vlm_model` 仅该策略消费，留空解析时报错要求显式选择）。

### Why this structure

- users think in terms of file types
- frontend forms are easier to build by document type
- per-type strategy extension becomes straightforward
- parser-specific settings stay local to the relevant type

## PDF-Specific Rules

PDF is the only text subtype that currently needs a richer config model.

Current structure:

```json
{
  "pdf": {
    "strategy": "default | deepdoc | external_ocr | mineru | vlm",
    "parser": "full",
    "ocr_task": "document_parsing | multi_lan",
    "vlm_model": null
  }
}
```

### Behavior rules

- `strategy` defaults to `deepdoc`（2026-11-25 起恢复双策略后，零配置知识库
  落 deepdoc——文字层+OCR 融合，扫描件开箱即用）。
- `strategy=default`
  - `parser` is not consumed; a stale `parser` from a previous deepdoc config is
    auto-cleared by the schema validator (not an error).
- `strategy=deepdoc`
  - `parser` is optional; currently the only valid value is `full`
    (the upstream-aligned per-box fusion pipeline). The historical `plain`
    mode lives on as a compatibility alias via `deepdoc_pdf_mode`.
- `strategy=external_ocr`
  - 整本 PDF 交外部 OCR 服务（配置中心 `ocr` 段，如 qwen3.5-ocr）识别；
    `ocr_task` 选 `document_parsing`（整本直传带版面结构，默认）或
    `multi_lan`（逐页渲图纯文本）。适用于文字层为空的扫描件/图片型 PDF。
- `strategy=mineru`
  - 交外部 MinerU 引擎（配置中心 `mineru` 段，独立环境 CLI 子进程）；
    引擎未安装时任务显式终态失败。
- `strategy=vlm`（2026-11-26 新增）
  - 逐页渲图 → VLM 转写 markdown；`vlm_model` 必填（留空解析时报错要求
    显式选择，不做默认回退），模型名从配置中心 `vlm` 类型解析。

### Parser ID history (2026-08/09 convergence)

The backend previously exposed multiple PDF parser ids
(`pdf_layout`, `pdf_vision`, `pdf_docling`, `pdf_mineru`, `pdf_opendataloader`,
`pdf_paddleocr`, `pdf_somark`, `pdf_tcadp`). All of them are now **legacy
values only**: the schema accepts them in `LegacyDeepDocParserId` and migrates
them to `parser = "full"` (mode `full`/`plain`). The remote-service parser
implementations were removed from the runtime; `pdf_layout`/`pdf_vision`
collapse into `full` inside the DeepDoc runtime parser. Do not expose these
legacy ids in new frontend forms.

### Why `parser` should be frontend-friendly

Frontend should not expose backend internal IDs like `pdf_full`. It should
expose stable, user-readable values and let the backend map them to internal
parser IDs.

## Backend Mapping Rule

Current mapping (in `knowledge_base_schema.py`):

```python
PdfParserName = Literal["full"]  # frontend-facing value

# legacy deepdoc_parser_id values are migrated on read, e.g.:
#   "pdf_full" | "pdf_layout" | "pdf_vision" | "pdf_docling" | "pdf_mineru"
#   | "pdf_opendataloader" | "pdf_paddleocr" | "pdf_somark" | "pdf_tcadp"
#     → ("pdf", "full")
#   "pdf_plain" → ("pdf", "plain")
```

This allows:

- frontend to remain stable and readable
- backend runtime to continue using existing parser infrastructure
- old persisted configs to keep working without a data migration

## Image Parsing Structure

Current implemented structure:

```json
{
  "parsing": {
    "image": {
      "strategy": "vlm | deepdoc_ocr | combined | external_ocr",
      "ocr_task": "document_parsing | multi_lan",
      "vlm_model": null,
      "vlm_skip_on_quota_error": false
    }
  }
}
```

### Rules

- `strategy=deepdoc_ocr` (migrated from the historical value `ocr`)
  - uses DeepDoc's OCR path; `vlm_model` is ignored.
- `strategy=vlm`
  - generates a VLM description for the image; `vlm_model` is required
    (blank fails fast, no default fallback).
  - image embedding always goes through VLM description + text embedding.
- `strategy=combined`
  - DeepDoc OCR + VLM 结构化 caption 合并入库：逐字层（图中文字/实体）双通道
    交叉校验，语义层来自 caption；重叠内容以 OCR 全文为准去重；需要 VLM 模型，
    OCR 为本地推理无配额。caption↔OCR 交叉校验产出幻觉信号（warning-only）。
- `strategy=external_ocr`
  - 外部 OCR 服务（配置中心 `ocr` 段）提取文字再走文本 embedding（无需 VLM）；
    `ocr_task` 留空按文件形态自动（PDF→document_parsing，图片→multi_lan）。
- `vlm_fallback_model` 已删除（2026-12-17 移出配置页、2026-12-22 起 schema
  亦删）：不再有备用模型回退；`vlm_skip_on_quota_error=true` 时配额失败写
  占位描述而非任务失败。

## Video Parsing Structure

Recommended structure:

```json
{
  "parsing": {
    "video": {
      "strategy": "simple | scene | dedup | grouped | rewrite | frame_seq | video_native | adaptive",
      "frame_interval": 5.0,
      "max_frames": 60,
      "vlm_model": null,
      "vlm_skip_on_quota_error": false,
      "scene_threshold": null,
      "scene_min_interval": null,
      "dedup_similarity_threshold": null,
      "group_size": null,
      "frame_seq_chunk_frames": null,
      "video_native_chunk_sec": null,
      "video_native_min_tail_sec": null,
      "video_native_concurrency": null,
      "video_native_fallback_to_frame_seq": true,
      "transcribe_audio": false,
      "asr_model": null,
      "language": null,
      "hotwords": null,
      "steps_enabled": false,
      "steps_llm_model": null,
      "steps_max_steps": 30,
      "rewrite_llm_model": null,
      "narrative_synthesis": false,
      "narrative_llm_model": null
    }
  }
}
```

### 八种策略（抽帧/去重/描述三阶段组合预设）

| strategy | 抽帧 | 描述 | 适用 | 备注 |
|---|---|---|---|---|
| `simple` | 固定间隔 | 逐帧单图 | 默认 | 采样盲区：2 秒动作 ~60% 概率漏 |
| `scene` | 场景切换点 | 逐帧单图 | 镜头分明的视频 | 切换点阈值/间隔保护可调 |
| `dedup` | 固定间隔+去重 | 逐帧单图 | 静态画面为主的视频 | 直方图相似度去重 |
| `grouped` | 固定间隔 | 多帧一组多图 | 短视频连贯描述 | 无时序感知 |
| `rewrite` | 固定间隔 | 逐帧+LLM 重写 | 逐帧结果润色 | 保留时间锚点 |
| `frame_seq` | 固定间隔 | 整段帧序列伪视频 | 全场景通用（推荐） | 需 VLM 协议 `qwen_video` |
| `video_native` | 场景切换点 | 切片直输 | 慢切换（会议/讲座/访谈） | 需 `qwen_video` + `minio.public_endpoint`；录屏不推荐 |
| `adaptive` | 粗采候选（≤1fps） | FPS 全局代表帧 | 通用（最少帧代表全片） | 预算即 `max_frames`，零调参；特征异常自动降级均匀采样 |

### S3 `frame_seq` 帧序列伪视频（2026-10）

整段帧以 `{"type":"video","video":[帧 data URL 列表],"fps":N}` 喂 VLM，模型感知时序。
真实 API 实测（qwen3.8-27b，5 场景矩阵）全场景零翻车、input token 最低。

- **协议要求**：VLM 模型的协议必须配 `qwen_video`（专用视频客户端
  `OpenAICompatibleVideoLLM`，模型管理里把所选 VLM 协议改为 `qwen_video`）。
  客户端缺 `generate_text_from_frames` 时任务直接失败并提示改协议（fail fast）。
- **只接固定间隔抽帧**：scene 帧时刻不均匀，`fps` 语义失效。
- **短视频补帧（2026-11-01）**：几秒钟的短片按固定间隔只抽得 1-3 帧、不足
  DashScope 4 张下限，请求构造时重复末帧补齐（语义中性填充，不引入新画面；
  帧时刻表与时间锚仍只描述真实帧）——doc 980 `frame_interval=2.0` 实测 3 帧
  整段被拒的回归已修（987bcf46）。
- **长视频分段**：DashScope 帧列表单次请求硬限 4-512 张，超限按
  `frame_seq_chunk_frames`（默认 512）固定 size 分段，尾段 < 8 帧并入前段；
  段间并发默认 2（伪视频请求体大，不与逐帧并发同档）。
- **时间校准**：每段 prompt 注入帧时刻表（`帧#0=12.5s ...`），修实测发现的
  ~1s 系统性偏移；chunk 时间区间仍由代码绝对时间构建，模型文本时间只给人看。

### S4 `video_native` 视频直输（2026-10）

按场景切换点聚片，每片 ffmpeg `-c copy` 流复制切出（无重编码）上传临时
MinIO 对象，模型直接看视频（`{"type":"video_url","video_url":{"url":...}}`）。
慢切换场景最优（切换定位准+结构推理+token 省）；快切换时间戳漂移 1-3s
（机制性，代码侧时间权威兜底）；录屏翻车（服务商内部分辨率压缩丢 UI 小字，
文档标注不推荐）。

- **协议/网络要求**：VLM 协议 `qwen_video`；`minio.public_endpoint` 必须配置
  （外部 VLM 服务下载切片用）。2026-11-01 起为前置判定：未配置时一次
  video_native 请求都不发——`video_native_fallback_to_frame_seq=true`（默认）
  直接降级 frame_seq 并告警，false 则永久错误直达配置项（57a554e3；此前只
  告警不阻断，URL 400 不命中降级判据、白耗重试后 FAILED，doc 980 实测）。
- **聚片**：场景切换点作片边界（片内单一场景段）；切换点间距超
  `video_native_chunk_sec`（默认 540s，DashScope 10min 硬限留 60s 裕量）的
  区间均分切小；尾片 < `video_native_min_tail_sec`（默认 30s）并入前片。
- **临时对象生命周期**：`{base}_vtmp/` 前缀即用即删（无论成败 finally 清理）。
- **降级链**：两条路共用同一 frame_seq 降级实现——① 服务商明确拒绝视频输入
  （`VideoInputNotSupportedError`）；② `minio.public_endpoint` 未配置（前置判定，
  不发请求）。二者均在 `video_native_fallback_to_frame_seq=true`（默认）时告警
  并自动降级 frame_seq 全套；其它错误不降级（fail fast）。
- **时间权威在代码侧**：chunk 时间区间全部由代码绝对时间构建；prompt 注入
  `{t0}` 片起始绝对秒做双重校正，但模型输出的时间只给人看不参与对齐。

### S5 `adaptive` 自适应代表帧（2026-11）

以「最少帧代表整个视频」为目标的全局选帧策略（学术口径：keyframe selection 的
聚类/覆盖法，最远点采样 FPS）。两遍法：第一遍流式粗采候选（步长默认
`max(1.0, duration/200)`，即 ≤1fps）逐候选算 **pHash**（32x32 灰度 DCT 低频
64bit，纯 numpy 零模型）→ FPS 全局选代表帧（预算 = `max_frames`）→ 第二遍只
对选中时间戳精抽全尺寸 JPEG。

- **覆盖保证**：FPS 性质保证每个未选候选都与某已选帧相近；时间间隔约束
  （默认 1s，引擎常量）保证代表帧时间分布下限。
- **冗余塌缩**：最近距离 ≤ `_ADAPTIVE_COVERAGE_DISTANCE`(=6) 即提前终止——
  静态内容所有候选互为近邻，自然塌缩为极少帧；量级标定见常量注释（合成静态
  视频实测 seek/编码噪声 0~4，场景切换 ≥10）。
- **零调参**：预算复用 `max_frames`，无阈值旋钮（对比 scene_threshold 的
  参数敏感性）；`frame_interval` 不消费。
- **失败方向安全**：特征/选帧异常降级候选均匀采样（覆盖不劣于 fixed）；
  直读失败走归一化兜底（同 scene）。
- **下游零改动**：产物与 fixed/scene 同构（jpeg/ts/idx），描述策略
  （逐帧/分组/序列/叙事合成）全部可用。

### Rules

- `frame_interval` and `max_frames` work together (except `scene` / `video_native` / `adaptive`).
- `vlm_model` 必选：留空任务直接失败（不回退用户默认、不串用 image 的模型）。
- `vlm_fallback_model` 已删除（同图片节，2026-12-22 起 schema 无此字段）。
- `vlm_skip_on_quota_error=true` 时全帧配额失败写占位描述而非任务失败。
- `rewrite_llm_model`：rewrite 策略的润色 LLM 模型名（严格模式：strategy=rewrite
  时必填，留空解析期直接报错，不回落用户默认）。
- 所有策略共用音轨 ASR 融合（`transcribe_audio`）与步骤综合（`steps_enabled`）——
  S3/S4 的段/片产出与 grouped 同构（`frame_groups` 锚点展开），下游零改动复用。
- `narrative_synthesis=true` 时视频解析完成后自动合成章节化叙事文档
  （Map-Reduce；`narrative_llm_model` 严格模式：启用时必填，缺失显式报错、
  任务显式失败，无用户默认回落；与 `rewrite` 策略叠加会双重连贯化——注意：
  前端配置表单当前只透传该配置、未渲染专属开关 UI，也无互斥告警）。

## Audio Parsing Structure

Current implemented structure:

```json
{
  "parsing": {
    "audio": {
      "asr_model": null,
      "language": null,
      "hotwords": null,
      "clean_enabled": false,
      "clean_llm_model": null,
      "split_mode": null,
      "pause_gap_seconds": null,
      "diarization_enabled": false,
      "speaker_count": null
    }
  }
}
```

### Rules

- `asr_model` and `language` are not mutually exclusive.
- `language=null` means auto-detect.
- `asr_model=null`（默认）走本地 faster-whisper（引擎档位由 YAML
  `knowledge_base.parsing.local_whisper_model` 决定，留空时按推理设备自动选默认档：
  有 GPU 用 large-v3，否则用 small）；云端模型名
  （如 whisper-1 / paraformer-v2）须在模型管理中配置同名凭证。历史默认
  `whisper-1` 已修正为 None——旧值会让未显式选模型的 KB 去查不存在的云端凭证。
- `clean_enabled`/`clean_llm_model`：LLM 逐批清洗转写文本（双产物 raw+clean，
  入库检索用 clean）；`split_mode="pause_topic"` + `pause_gap_seconds`（默认
  0.8s）：停顿边界优先切分；`diarization_enabled`/`speaker_count`（2~100）：
  说话人分离，仅 DashScope 协议生效。详见 audio-asr-pipeline.md。

## Splitting Structure

The current splitting model is mostly reusable and does not require a major redesign.

Current implemented structure:

- top-level text splitting (`splitting`，八种策略见下节)
- 音频切分模式在 `parsing.audio`（`split_mode` / `pause_gap_seconds`），不在
  `splitting` 下——schema 无 `splitting.audio` / `splitting.video` 子节
- 媒体转写（`[HH:MM:SS#idx]` 锚点行）在切分层自动走 line-aware 路径

Current image splitting overrides were previously removed and should not be reintroduced without a concrete runtime need.

### Splitting strategies (2026-10)

`splitting.strategy` supports eight values: `recursive` (default), `fixed_size`,
`markdown`, `semantic`, `delimiter`, `sentence_window`, `parent_child`,
`hierarchical`.

- `sentence_window` — one sentence per indexed chunk; at retrieval time a hit is
  expanded with `chunk_index ± window_size` neighbor sentences. Params:
  `window_size` (0-10, default 2; 0 = no expansion). Cost: chunk count equals
  sentence count, so embedding cost grows accordingly.
- `parent_child` — small children (`chunk_size` / `chunk_overlap`) are embedded
  and retrievable; large parents (`parent_chunk_size`, must be >= `chunk_size`)
  act as context containers only: excluded from recall
  (`must_not metadata.chunk_role=parent`), no embedding, no question generation.
  At retrieval time a child hit returns the parent's full text.
- `hierarchical` — chunk tree with two-way retrieval-time expansion: child hits
  can expand to siblings/parents per `expansion_type` metadata; params follow the
  same self-describing metadata pattern below (see
  `backend/src/engines/document/splitters/hierarchical_splitter.py`).

Both strategies mark their chunks with self-describing metadata
(`expansion_type` / `chunk_role` / `parent_chunk_id` / `expansion_window_size`),
so retrieval-time behavior follows the indexed chunk, not the (possibly changed)
KB config. Media transcripts with `[HH:MM:SS#idx]` anchors fall back to
line-aware splitting (no expansion metadata → no retrieval expansion).

## Wiki Generation Structure

The `wiki` config section (2026-09) controls post-parse wiki page generation
(see `docs/knowledge-space/current/wiki-architecture.md` for the full pipeline).

```json
{
  "wiki": {
    "enabled": false,
    "llm": null,
    "vector_index_enabled": true,
    "granularity": "focused | standard | exhaustive",
    "max_pages_per_ingest": 50,
    "content_instructions": null,
    "extraction_instructions": null
  }
}
```

Rules:

- `enabled` gates the whole feature; documents ingested while disabled never
  trigger wiki generation (re-enabling only affects future parses; use
  `POST .../wiki/rebuild` to backfill existing documents).
- `llm` reuses `QuestionLLMConfig`; when null the KB-level default LLM applies.
- `granularity` controls candidate extraction density (focused=main topics
  only, standard=substantive entities/concepts, exhaustive=exhaustive).
- `content_instructions` / `extraction_instructions` only steer tone, structure
  and extraction focus. Citation grounding, merge and dedup rules are NOT
  user-configurable.
- Wiki pages live in MySQL (source of truth) and, once **published**, are synced into Elasticsearch as `chunk_type=wiki_page` documents (`services/wiki_es_sync.py`, 2026-09 批5 起), participating in retrieval with wiki `boost_factor` weighting (default 1.3).

## What Already Exists in the Project

（本节所列「已有可复用逻辑」均已随 2026-07 迁移落地，清单已删除，历史方案见 git 历史；现行能力见上文「Current Project Status」与下文「Current Implementation Status」及各模态节。原「Relevant files」关键实现文件清单已并入「Current Implementation Status」。）

## Current Implementation Status

The following parts are now implemented:

- nested `parsing.text.<document_type>` config
- per-document-type `strategy`
- PDF-specific conditional validation
- frontend-friendly PDF parser names
- new-structure-to-old-runtime compatibility mapping
- frontend form sections grouped by modality and document type

The following parts still need ongoing polish rather than structural redesign:

- full frontend regression verification across the whole app
- broader integration coverage for live API environments

Key implementation files:

- [backend/src/features/knowledge_space/api/knowledge_base_routes.py](../../../backend/src/features/knowledge_space/api/knowledge_base_routes.py)
- [backend/src/features/knowledge_space/schemas/knowledge_base_schema.py](../../../backend/src/features/knowledge_space/schemas/knowledge_base_schema.py)
- [backend/src/features/knowledge_space/services/knowledge_base_service.py](../../../backend/src/features/knowledge_space/services/knowledge_base_service.py)
- [backend/src/features/knowledge_space/services/document_pipeline.py](../../../backend/src/features/knowledge_space/services/document_pipeline.py)
- [backend/src/features/knowledge_space/services/media_processing.py](../../../backend/src/features/knowledge_space/services/media_processing.py)
- [frontend/src/views/space/KbConfigView.vue](../../../frontend/src/views/space/KbConfigView.vue)
- [frontend/src/api/types.ts](../../../frontend/src/api/types.ts)

## Required Refactor Scope

（2026-07 迁移已完成：前后端改造与测试补齐均已落地，本节改造清单已删除，历史方案见 git 历史。相关测试现存于 `backend/tests/integration/test_knowledge_space_api.py`、`backend/tests/features/knowledge_space/test_knowledge_config_runtime.py`、`backend/tests/engines/document/deepdoc/test_deepdoc_runtime.py`。）

## Recommended Migration Strategy

（2026-07 迁移已按「先兼容层保运行时稳定、再迁前端表单与测试」的策略执行完毕，本节已删除，历史方案见 git 历史。）

## Suggested Validation Rules

Minimum rules to enforce:

- `pdf.strategy` must be one of `default | deepdoc | external_ocr | mineru | vlm`
- `pdf.strategy=default` does not consume `parser`（残留旧值由 schema 校验器自动清空）
- `pdf.strategy=deepdoc` allows `parser` (only `full` is currently valid)
- `excel` / `epub` / `zip` / `eml` / `msg` / `ofd` are pinned to `strategy=deepdoc`（容器/邮件族只有 deepdoc 认识：容器递归与附件解析都在 deepdoc 路径，配置域不设独立策略项）；`ppt` = `deepdoc | vlm`
- `image.strategy` must be one of `vlm | deepdoc_ocr | combined | external_ocr`
- `video.frame_interval` must remain in `0.5 ~ 60.0`
- `video.max_frames` must remain in `1 ~ 1000`

## Implementation Recommendation

This design should be treated as a real implementation plan, not just a note.

It should be used when the team is ready to refactor knowledge-base config from:

- flat parser-oriented config

to:

- nested data-type-oriented config

## Summary

Current project status:

- logic foundation exists
- target structure exists in backend schema and frontend config page
- runtime compatibility layer exists
- backend config/runtime tests have been added
- integration verification still benefits from continued expansion

This document is the formal reference for that refactor.
