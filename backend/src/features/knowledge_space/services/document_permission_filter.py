"""文档级检索权限过滤（kb-ops backlog：permission_boundary 的检索侧地基）。

语义：SpaceMember.custom_permissions.documents.hidden_doc_ids 列出对该成员
不可见的文档 ID；检索结果在宿主侧（SearchService）剔除这些文档的 chunk。
引擎保持「不做权限校验」的端口边界（R4）；缓存键已按 user_id 分段（引擎
_get_search_cache_key 预留），过滤不会串用户。

设计取舍：过滤做在结果层而非 ES 查询层——hidden 清单可短会话缓存、引擎
零改动、权限语义集中在宿主；top_k 截断在过滤前发生，意味着隐藏文档的
chunk 会占掉名额（边缘情况：全被隐藏时可能空结果）——可接受（安全方向：
宁可少给不给错）。
"""
from __future__ import annotations

from typing import Any

from novamind.core.middleware.structured_logging import get_logger

logger = get_logger(__name__)

# custom_permissions.documents 下新增的键（与 SpaceAccessChecker.CAPABILITY_KEYS
# 的能力型键并存；文档 ID 清单型，语义不同故单独维护）
HIDDEN_DOC_IDS_KEY = "hidden_doc_ids"


def extract_hidden_doc_ids(custom_permissions: dict | None) -> list[int]:
    """从 custom_permissions 提取 hidden_doc_ids（容错：坏类型剔除，bool 是
    int 子类须显式排除——True/False 不是合法文档 ID）。"""
    if not custom_permissions or not isinstance(custom_permissions, dict):
        return []
    docs = custom_permissions.get("documents")
    if not docs or not isinstance(docs, dict):
        return []
    raw = docs.get(HIDDEN_DOC_IDS_KEY)
    if not isinstance(raw, list):
        return []
    return [
        int(x) for x in raw
        if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0
    ]


def filter_results_by_permission(
    results: list[dict[str, Any]],
    hidden_doc_ids: list[int],
) -> list[dict[str, Any]]:
    """按隐藏文档清单剔除检索结果（就地语义的纯函数版本，返回新列表）。"""
    if not hidden_doc_ids or not results:
        return results
    hidden = set(hidden_doc_ids)
    return [r for r in results if r.get("document_id") not in hidden]


async def get_hidden_doc_ids_for_member(
    session,
    *,
    space_id: int,
    user_id: int,
) -> list[int]:
    """查成员的隐藏文档清单（无成员行/无 custom_permissions 返回空 = 全可见）。

    短会话调用（请求级 session 传入）；公开空间匿名访问（无成员行）不限制
    ——文档级权限只作用于显式成员。查询失败向上抛异常，由调用方决定降级
    形态（检索侧走 fail-closed 丢弃，见 apply_document_permission_filter）。
    """
    from novamind.features.knowledge_space.models.space_member import (
        MemberStatus,
        SpaceMember,
    )
    from sqlalchemy import and_, select

    row = (await session.execute(
        select(SpaceMember.custom_permissions).where(and_(
            SpaceMember.space_id == space_id,
            SpaceMember.user_id == user_id,
            SpaceMember.status == MemberStatus.ACTIVE,
        ))
    )).scalar_one_or_none()
    if row is None:
        return []
    return extract_hidden_doc_ids(row)


async def get_hidden_doc_ids_strict(
    session,
    *,
    space_id: int,
    user_id: int,
) -> list[int] | None:
    """查成员隐藏文档清单（fail-closed 版，文档读路径专用）。

    与 :func:`get_hidden_doc_ids_for_member` 同判定语义，差异仅在失败方向：
    查询/解析失败不返回"全可见"，而是返回 None 并 error 告警——调用方必须
    按「判定不可得 ⇒ 拒绝或空结果」处理（宁可少给不给错），不得当作全可见。

    Returns:
        清单（空 = 全可见）；判定不可得返回 None。
    """
    from novamind.features.knowledge_space.models.space_member import (
        MemberStatus,
        SpaceMember,
    )
    from sqlalchemy import and_, select

    try:
        row = (await session.execute(
            select(SpaceMember.custom_permissions).where(and_(
                SpaceMember.space_id == space_id,
                SpaceMember.user_id == user_id,
                SpaceMember.status == MemberStatus.ACTIVE,
            ))
        )).scalar_one_or_none()
    except Exception as e:
        logger.error(
            "文档权限清单查询失败（fail-closed：判定不可得）",
            space_id=space_id, user_id=user_id, error=str(e),
        )
        return None
    if row is None:
        return []
    return extract_hidden_doc_ids(row)


async def get_hidden_doc_ids_map(
    session,
    user_id: int,
    space_ids: list[int],
) -> dict[int, list[int]]:
    """批量查用户在多个空间的隐藏文档清单（全局检索 DB 预取用）。

    一次 IN 查询替代逐空间往返；无成员行的空间不入返回 map（缺键 = 空
    清单 = 全可见）。单空间路径继续走 get_hidden_doc_ids_for_member。
    """
    if not space_ids:
        return {}
    from novamind.features.knowledge_space.models.space_member import (
        MemberStatus,
        SpaceMember,
    )
    from sqlalchemy import select

    rows = (await session.execute(
        select(SpaceMember.space_id, SpaceMember.custom_permissions).where(
            SpaceMember.user_id == user_id,
            SpaceMember.space_id.in_(space_ids),
            SpaceMember.status == MemberStatus.ACTIVE,
        ))
    ).all()
    return {space_id: extract_hidden_doc_ids(cp) for space_id, cp in rows}


async def apply_document_permission_filter(
    session,
    *,
    space_id: int,
    user_id: int,
    results: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """检索结果过滤入口：查清单 → 剔除。清单为空零成本返回原列表。

    失败方向安全：清单判定不可得（查询失败）时 fail-closed——丢弃本空间
    全部结果并 error 告警（宁可少给不给错），绝不放行未过滤结果。
    """
    hidden = await get_hidden_doc_ids_strict(
        session, space_id=space_id, user_id=user_id,
    )
    if hidden is None:
        logger.error(
            "文档权限清单判定不可得，本次检索结果按 fail-closed 丢弃",
            space_id=space_id, user_id=user_id, dropped=len(results),
        )
        return []
    filtered = filter_results_by_permission(results, hidden)
    if len(filtered) != len(results):
        logger.info(
            "文档级权限过滤生效",
            space_id=space_id, user_id=user_id,
            before=len(results), after=len(filtered),
        )
    return filtered
