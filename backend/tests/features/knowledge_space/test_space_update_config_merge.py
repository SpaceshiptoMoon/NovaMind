"""update_space 的 config 深合并保护回归。

历史行为：PUT /spaces/{id} 的 config 经 repo setattr 整体替换，而前端基本
信息保存只携带 {description, tags}——embedding 等未携带键会被静默冲掉。
embedding 承载空间向量口径（ES 索引维度绑定），误删会让解析/检索回落默认
模型造成维度漂移。修复后 config 一级按键深合并：未携带键保留，嵌套子键
（如 embedding.model 更新时保留 dimension）不互踩；键级删除仍走 PATCH
/config 的专用门槛。
"""
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from novamind.core.database.base import Base
from novamind.features.knowledge_space.models.knowledge_space import KnowledgeSpace
from novamind.features.knowledge_space.services.space_service import SpaceService

pytestmark = pytest.mark.unit

SPACE_ID = 1


async def _make_session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: Base.metadata.create_all(
                sync_conn, tables=[KnowledgeSpace.__table__]
            )
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    return maker()


async def _seed_space(session: AsyncSession) -> None:
    session.add(KnowledgeSpace(
        id=SPACE_ID, name="合并测试空间", owner_id=10,
        config={
            "description": "旧描述",
            "embedding": {"model": "old-model", "dimension": 1024, "normalize": True},
        },
    ))
    await session.commit()


@pytest.mark.asyncio
async def test_update_space_config_merge_preserves_unspecified_keys():
    """基本信息保存只传 description 时，embedding 等未携带键必须原样保留。"""
    session = await _make_session()
    await _seed_space(session)
    service = SpaceService(session)

    await service.update_space(SPACE_ID, user_id=10, data={"config": {"description": "新描述"}})
    await session.commit()

    space = await session.get(KnowledgeSpace, SPACE_ID)
    assert space.config["description"] == "新描述"
    assert space.config["embedding"]["model"] == "old-model", "embedding 不得被整体替换冲掉"
    assert space.config["embedding"]["dimension"] == 1024


@pytest.mark.asyncio
async def test_update_space_config_merge_updates_nested_key_without_dropping_siblings():
    """正例不误伤：显式携带的嵌套子键正常更新，同层兄弟键保留。"""
    session = await _make_session()
    await _seed_space(session)
    service = SpaceService(session)

    await service.update_space(
        SPACE_ID, user_id=10,
        data={"config": {"embedding": {"model": "new-model"}}},
    )
    await session.commit()

    space = await session.get(KnowledgeSpace, SPACE_ID)
    assert space.config["embedding"]["model"] == "new-model"
    assert space.config["embedding"]["dimension"] == 1024, "同层未携带的 dimension 不得丢失"
    assert space.config["description"] == "旧描述"


@pytest.mark.asyncio
async def test_update_space_without_config_key_untouched():
    """不误伤：不带 config 的更新（如改名）不影响既有 config。"""
    session = await _make_session()
    await _seed_space(session)
    service = SpaceService(session)

    await service.update_space(SPACE_ID, user_id=10, data={"name": "改名空间"})
    await session.commit()

    space = await session.get(KnowledgeSpace, SPACE_ID)
    assert space.name == "改名空间"
    assert space.config["embedding"]["model"] == "old-model"
