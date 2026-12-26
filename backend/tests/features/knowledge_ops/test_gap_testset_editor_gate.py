"""审计 F1 回归：gap-report/test-set 路由必须声明 EDITOR 门。

原缺陷：路由文档声明「空间 editor 权限」，实际守卫却是 validate_space_member——
VIEWER 可通过权限门（被 body/参数校验拦下属偶然）。统一对齐 evaluation 侧
测试集创建的 EDITOR 门槛。
"""
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from fastapi import FastAPI

from novamind.features.knowledge_ops.api.routes import router
from novamind.features.knowledge_space.api.dependencies import (
    validate_space_editor,
    validate_space_member,
)

ROUTE_PATH = "/spaces/{space_id}/gap-report/test-set"


def _find_route():
    app = FastAPI()
    app.include_router(router)
    # starlette 1.x：include_router 产出 _IncludedRouter 包装——真实 APIRoute
    # 在其 original_router.routes 下（与 test_global_search.py 同口径）
    candidates = []
    for r in app.routes:
        wrapper_routes = getattr(r, "original_router", None)
        if wrapper_routes is not None:
            candidates.extend(wrapper_routes.routes)
        elif getattr(r, "path", ""):
            candidates.append(r)
    for r in candidates:
        if getattr(r, "path", "").endswith("gap-report/test-set"):
            return r
    raise AssertionError(f"路由 {ROUTE_PATH} 未注册")


def test_gap_testset_route_declares_editor_gate():
    """路由守卫必须含 validate_space_editor，且不得再用成员门顶替。"""
    route = _find_route()
    dep_calls = [d.call for d in route.dependant.dependencies]
    assert validate_space_editor in dep_calls, (
        "gap-report/test-set 必须声明 validate_space_editor 门（对齐文档与评测侧门槛）"
    )
    assert validate_space_member not in dep_calls, (
        "成员门不得与 EDITOR 门并存（降级守卫的回归标志）"
    )
