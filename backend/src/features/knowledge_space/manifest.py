"""knowledge_space feature 清单：路由注册、模型加载与初始化钩子的声明入口。"""
from __future__ import annotations

from novamind.core.middleware.manifest import API_V1_PREFIX, FeatureManifest, RouterSpec


def _import_models() -> None:
    """导入全部 ORM 模型以注册建表元数据（仅副作用，无返回值）。"""
    from novamind.features.knowledge_space.models.document import Document  # noqa: F401
    from novamind.features.knowledge_space.models.document_task import DocumentTask  # noqa: F401
    from novamind.features.knowledge_space.models.document_task_batch import (
        DocumentTaskBatch,  # noqa: F401
    )
    from novamind.features.knowledge_space.models.document_task_item import (
        DocumentTaskItem,  # noqa: F401
    )
    from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBase  # noqa: F401
    from novamind.features.knowledge_space.models.knowledge_space import (
        KnowledgeSpace,  # noqa: F401
    )
    from novamind.features.knowledge_space.models.space_audit_log import SpaceAuditLog  # noqa: F401
    from novamind.features.knowledge_space.models.space_member import SpaceMember  # noqa: F401
    from novamind.features.knowledge_space.models.video_narrative import (
        VideoNarrative,  # noqa: F401
    )
    from novamind.features.knowledge_space.models.wiki import (  # noqa: F401
        WikiIngestRecord,
        WikiPage,
        WikiPageIssue,
        WikiPageRevision,
    )


async def _init(app) -> None:
    """feature 初始化钩子：委托 api/startup 的组件初始化。"""
    from novamind.features.knowledge_space.api.startup import init_knowledge_space_components

    await init_knowledge_space_components(app)


def manifest() -> FeatureManifest:
    """声明 feature 路由表、依赖与加载顺序（惰性 import 路由防环）。"""
    from novamind.features.knowledge_space.api.document_routes import (
        flat_router as document_flat_router,
    )
    from novamind.features.knowledge_space.api.document_routes import router as document_router
    from novamind.features.knowledge_space.api.global_search_routes import (
        router as global_search_router,
    )
    from novamind.features.knowledge_space.api.knowledge_base_routes import (
        router as knowledge_base_router,
    )
    from novamind.features.knowledge_space.api.member_routes import router as member_router
    from novamind.features.knowledge_space.api.search_routes import router as search_router
    from novamind.features.knowledge_space.api.space_router import router as space_router
    from novamind.features.knowledge_space.api.space_stats_routes import (
        router as space_stats_router,
    )
    from novamind.features.knowledge_space.api.wiki_routes import router as wiki_router

    return FeatureManifest(
        name="knowledge_space",
        routers=[
            RouterSpec("space", space_router, f"{API_V1_PREFIX}/spaces", "知识空间"),
            RouterSpec(
                "space_stats",
                space_stats_router,
                f"{API_V1_PREFIX}/spaces/{{space_id}}/stats",
                "空间统计",
            ),
            RouterSpec(
                "space_kb",
                knowledge_base_router,
                f"{API_V1_PREFIX}/spaces/{{space_id}}/knowledge-bases",
                "知识库管理",
            ),
            RouterSpec(
                "space_document",
                document_router,
                f"{API_V1_PREFIX}/spaces/{{space_id}}/knowledge-bases",
                "文档管理",
            ),
            RouterSpec(
                "space_document_flat",
                document_flat_router,
                f"{API_V1_PREFIX}/spaces/{{space_id}}",
                "文档管理",
            ),
            RouterSpec(
                "space_member",
                member_router,
                f"{API_V1_PREFIX}/spaces/{{space_id}}/members",
                "空间成员",
            ),
            RouterSpec(
                "space_search",
                search_router,
                f"{API_V1_PREFIX}/spaces/{{space_id}}/knowledge-bases/{{kb_id}}/search",
                "知识检索",
            ),
            RouterSpec(
                "global_search",
                global_search_router,
                f"{API_V1_PREFIX}/search",
                "全局检索",
            ),
            RouterSpec(
                "space_wiki",
                wiki_router,
                f"{API_V1_PREFIX}/spaces/{{space_id}}/knowledge-bases/{{kb_id}}/wiki",
                "知识库 Wiki",
            ),
        ],
        depends_on=["user"],
        order=20,
        route_order=30,
        init_hook=_init,
        models_loader=_import_models,
    )


__all__ = ["manifest"]