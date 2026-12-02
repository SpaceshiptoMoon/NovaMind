# 知识库重组记录（2026-09）

> **合并注记（2026-12-03）**：重组已全部落地。本文由原三篇过程文档合并而成——重组计划
> （`knowledge-reorg-plan.md`）、完成状态（`knowledge-reorg-status.md`）、迁移摘要
> （`knowledge-reorg-migration-summary.md`）。
> **注意**：重组宣称的目标结构 `shared/knowledge/*` 后来又被二次重构取代——文档处理实现
> 下沉到 `backend/src/engines/document/`（pipeline/splitters/converters/media/
> integrations/deepdoc），跨 feature 读取器与校验收敛到 `backend/src/shared/document/`。
> 现行权威结构见 [`../current/knowledge-architecture-navigation.md`](../current/knowledge-architecture-navigation.md)；
> 下文路径与模块名以成文时为准。

## 一、背景与三原则

本次重组的目标不是单纯调整目录外观，而是把知识库相关代码的组织方式，从"按历史实现堆叠"调整为"按能力域分组"。

重组遵循三条原则：

1. 业务代码保留在 `features/knowledge_space`
2. 通用处理能力下沉到 `shared`
3. 外部引擎或大型适配层单独收敛到 `integrations`

当时诊断出的六类问题（精华）：

1. **`shared/utils` 已成为知识库工具混合区**：文档解析、文本切分、媒体处理、VLM 工具与通用工具混放，知识库处理链路入口不直观。
2. **`deepdoc` 内部职责混杂**：运行时编排、解析器实现、视觉解析、服务端接口、健康诊断、上游兼容全部平铺在一级目录，`parser.py` / `runtime_parser.py` / `parser/` 边界不清。
3. **解析器命名与分布不统一**：`ragflow_xxx_parser.py` 与 `parser/xxx_parser.py` 两套并存，适配层与上游镜像层未在目录上区分。
4. **文本切分被埋在 `document_readers/splitters`**：切分是独立能力，不是 reader 的附属。
5. **feature 模块少量文件位置不直观**：如 `knowledge_space_prompts.py` 直接位于 feature 根目录。
6. **`docs/` 目录过于平铺**：DeepDoc 文档、配置设计、handover、重构计划混在一层。

## 二、目标结构与迁移方案（第一跳，后被 engines/document 二次重构取代）

> ⚠ 本节为重组时的目标快照。该结构（`shared/knowledge/*`）后来又被二次重构为
> `engines/document/*` + `shared/document/`，现行归属见
> [`../current/knowledge-architecture-navigation.md`](../current/knowledge-architecture-navigation.md)。

按三个层次组织：

1. **业务层**：`backend/src/features/knowledge_space/`（API/业务服务/模型/仓储/schema/提示词）
2. **通用处理层**：`backend/src/shared/`（文档读取、文本切分、媒体处理、通用多模态）
3. **引擎适配层**：`backend/src/shared/integrations/`（DeepDoc、远程解析器适配、视觉解析引擎、诊断工具）

目标目录（成文时方案）：

```text
backend/src/
  features/knowledge_space/{api,models,repository,schemas,services,prompts}/
  shared/
    document_processing/{readers,splitters,pipeline,validation}/
    media_processing/{image,video,audio,vlm}/
    integrations/deepdoc/{core,parsers,vision,server,diagnostics,compat}/
```

实施分三期：

- **一期（低风险归类）**：prompts 迁入 `prompts/` 子目录；新建 `document_processing/`
  （readers/splitters/pipeline/validation）承接 `document_readers/*` 与 `file_validator.py`；
  新建 `media_processing/` 拆分 `media_utils.py` / `vlm_utils.py`；`docs/` 分组为
  knowledge-space / deepdoc / handover / plans。兼容策略：旧文件保留薄封装、
  `__init__.py` re-export、旧 import 可用、测试逐步迁移。
- **二期（DeepDoc 按职责拆分）**：core（engine/factory/runtime_parser/models）与 parsers
  （本地实现 + remote/ 远程适配器）分离；server、diagnostics（doctor/dependencies）、
  compat（compat/upstream/constants）各自独立目录；统一 parser 命名。
- **三期（彻底收口）**：清理 `shared/utils` 残留、移除 `backend/src/src/...` 兼容 shim、
  测试 import 批量切换、清理历史 re-export、补架构导航文档。

前端配套：`components/knowledge/` 承载知识库配置组件；API 按 `api/knowledge/` 域聚合。

## 三、完成状态与验证

> 本节为 2026-09 完成时的实测快照。其中 "Final Structure" 宣称的 `shared/knowledge/*`
> 已被二次重构取代（见顶部注记）；「删除的过渡期路径」清单与验证记录实测仍然准确。

### 删除的过渡期路径（Removed Legacy Paths）

- `backend/src/shared/utils/document_readers/`
- `backend/src/shared/utils/media_utils.py`
- `backend/src/shared/utils/vlm_utils.py`
- `backend/src/shared/utils/file_validator.py`
- `backend/src/shared/utils/deepdoc/`
- `backend/src/src/`

### 验证记录

- `pytest tests/test_knowledge_reorg_compat.py tests/test_knowledge_config_runtime.py -q`
  - `13 passed`
- `pytest tests/test_deepdoc_imports.py tests/test_deepdoc_cli.py tests/test_deepdoc_integration_light.py tests/test_deepdoc_serve_smoke.py tests/test_deepdoc_runtime.py tests/test_knowledge_reorg_compat.py tests/test_deepdoc_upstream_mapping.py tests/test_deepdoc_packaging.py -q`
  - `140 passed, 29 skipped`
- `python -m novamind.shared.knowledge.integrations.deepdoc capabilities --indent 0`
  - canonical DeepDoc CLI entrypoint runs successfully

完成判定（成文时）：`shared/knowledge/` 为知识处理实现唯一归属；`shared/utils/` 降回真通用工具；
旧兼容层删除而非永久 shim；测试与 CLI 使用正式 import；主要文档反映最终结构。主要架构与
运维文档同步更新：[`../current/knowledge-architecture-navigation.md`](../current/knowledge-architecture-navigation.md)、
[`../../deepdoc/deepdoc-integration.md`](../../deepdoc/deepdoc-integration.md)、
[`../../plans/historical/backend-shared-knowledge-restructure-finalization.md`](../../plans/historical/backend-shared-knowledge-restructure-finalization.md)。

## 四、前端移动清单

API 从平铺文件按知识库域聚合（域导出入口 `frontend/src/api/knowledge/index.ts`）：

- `api/knowledgeBase.ts` → `api/knowledge/knowledgeBase.ts`
- `api/document.ts` → `api/knowledge/document.ts`
- `api/search.ts` → `api/knowledge/search.ts`
- `api/evaluation.ts` → `api/knowledge/evaluation.ts`

知识库专属 UI 移入新域目录 `frontend/src/components/knowledge/`：

- `components/common/KbSidebar.vue` → `components/knowledge/KbSidebar.vue`
- `utils/document.ts` → `components/knowledge/document.ts`
- 域内后续沉淀：`KbTextParsingSection.vue` / `KbMultimodalParsingSection.vue` /
  `KbSplittingSection.vue` / `KbQuestionGenerationSection.vue` / `kbConfig.ts` / `navigation.ts` 等

文档同步：`docs/FRONTEND-MULTIMODAL-DESIGN.md` → `docs/frontend/`、`项目结构导航.md` →
`docs/project-structure-navigation.md`；消费方（`views/space/` 各页面、`ChatView`、
`SessionConfigDialog` 等）改走域入口。
