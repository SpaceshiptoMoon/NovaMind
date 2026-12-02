# Backend Shared Knowledge Finalization Plan

> **状态**：已完成。其"终态"`shared/knowledge/*` 结构后来又被二次重构为 `engines/document/*` 与 `shared/document/`，现行归属见 [`../../knowledge-space/current/knowledge-architecture-navigation.md`](../../knowledge-space/current/knowledge-architecture-navigation.md)。
> 本文已压缩为存根（2026-12-03 文档整理），原全文（终态目录树 / 新旧路径映射 / 迁移批次 / 验收清单）见 git 历史。

## 兼容层五路径删除清单（已完成）

`backend/src/shared/utils/deepdoc/`、`backend/src/shared/utils/document_readers/`、`backend/src/shared/utils/media_utils.py`、`backend/src/shared/utils/vlm_utils.py`、`backend/src/shared/utils/file_validator.py`——在所有 import、lazy export 映射、CLI 入口、测试与字符串引用迁至新归处后删除（删除而非仅废弃）。
