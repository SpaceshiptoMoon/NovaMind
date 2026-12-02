"""knowledge_space 单测共享替身工厂（下划线前缀，pytest 不收集）。

收编五个测试文件中逐字节重复的 ``_make_document`` / ``_make_task``：
文件名/字段差异经参数表达，字段默认值即原 image_pipeline_splitting 版。
"""
from types import SimpleNamespace


def make_document(*, doc_id: int = 61, filename: str = "x.png", file_type: str = "png") -> SimpleNamespace:
    """构造文档替身（默认值与 pipeline_steps 单测最常用形态一致）。"""
    return SimpleNamespace(
        id=doc_id,
        space_id=1,
        kb_id=1,
        file_hash="h",
        filename=filename,
        file_type=file_type,
        storage={"minio_object_name": "obj"},
        uploader_id=1,
    )


def make_task() -> SimpleNamespace:
    """构造任务生命周期替身（三钩子纯 no-op，不落库不采集）。"""
    return SimpleNamespace(
        start_step=lambda *a, **k: None,
        finish_step=lambda *a, **k: None,
        mark_completed=lambda *a, **k: None,
    )
