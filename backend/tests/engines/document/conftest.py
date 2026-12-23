"""engines/document 域共享守卫：DeepDoc 视觉模型缓存就绪性探测（单一来源）。

判定信号只认 DeepDoc 引擎自带的 ``vision_runtime`` 状态（依赖包齐备 + 模型组
文件按 deepdoc 既有模型路径 ``default_model_dir()``（``DEEPDOC_MODEL_DIR``
可覆盖）实际存在），不设第二套探针。CI 与新环境缺视觉模型缓存时，走 full
流水线的金样类测试经 ``deepdoc_vision_models`` fixture 统一 SKIP（诚实标记
而非降级跑完产出与基线漂移的产物）；模型在位的机器照常执行。模型目录布局
与获取方式见 ``docs/deepdoc/deepdoc-integration.md`` 模型管理节。
"""
from __future__ import annotations

import pytest

# full 流水线硬依赖的模型组：_fuse_page 首页无条件实例化 OCR(autoload=True)
# （det.onnx/rec.onnx/ocr.res 缺失且无网时直接 LookupError）；layout.onnx 缺失
# 时分栏/阅读序静默退化启发式，金样锁定的宏观行为随之漂移。TSR 缺失是软降级
# （pdf_artifacts 按健康检查返回 None），不属于硬依赖，不参与守卫。
REQUIRED_MODEL_GROUPS = ("ocr", "layout")


@pytest.fixture
def deepdoc_vision_models():
    """守卫 fixture：DeepDoc 依赖包与视觉模型组文件齐备才放行，否则 SKIP。

    Returns:
        vision_runtime 完整状态 dict（需要进一步判定模型子组时复用）。

    Skips:
        依赖包缺失，或 REQUIRED_MODEL_GROUPS 中任一模型组文件不在
        deepdoc 既有模型路径下——skip 原因带缺失文件清单与手册指引。
    """
    from novamind.engines.document.integrations.deepdoc.vision_runtime import (
        get_vision_runtime_status,
    )

    status = get_vision_runtime_status()
    if not status["available"]:
        pytest.skip(
            "DeepDoc vision runtime unavailable: missing "
            + ", ".join(status["missing_required"])
        )
    groups = status["model_status"]["groups"]
    missing = {
        group: groups[group]["missing"]
        for group in REQUIRED_MODEL_GROUPS
        if groups[group]["missing"]
    }
    if missing:
        detail = "; ".join(f"{name}: {', '.join(files)}" for name, files in missing.items())
        pytest.skip(
            "需 DeepDoc 视觉模型缓存（缺失 " + detail + "）——模型目录与获取方式"
            "见 docs/deepdoc/deepdoc-integration.md 模型管理节"
        )
    return status
