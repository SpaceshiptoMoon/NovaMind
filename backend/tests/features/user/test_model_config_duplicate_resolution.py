"""同名快照行唯一性回归（2026-12-24 搜索 QA 实测疑问：同名模型如何区分）。

用户疑问：调用只传模型名，若内部有同名快照行如何分辨？
代码级答案：DB 层 UNIQUE (user_id, model_type, model) 硬约束——同类型内
同名只有一行，不存在歧义；跨类型同名（llm 与 vlm 各绑同名）按 model_type
过滤后互不冲突。本测试锁死该约束。
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def db():
    """SQLite 内存库，只建配置表（唯一约束随表 DDL 一并生效）；挂 before_insert 分配自增 ID。"""
    from novamind.core.database.base import Base
    from novamind.features.user.models.user_model_config import UserModelConfig

    tables = [UserModelConfig.__table__]
    counter = {"n": 0}

    @event.listens_for(UserModelConfig, "before_insert")
    def _assign_id(mapper, conn, target):
        if target.id is None:
            counter["n"] += 1
            target.id = 600 + counter["n"]

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda sc: Base.metadata.create_all(sc, tables=tables))
    Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as session:
        yield session
    await engine.dispose()


def _make_row(user_id, model, *, model_type=1, base_url="http://ep", updated_offset_min=0):
    from novamind.features.user.models.user_model_config import UserModelConfig

    row = UserModelConfig(
        user_id=user_id, model_type=model_type, protocol="ollama",
        model=model, base_url=base_url, api_key=None, extra_config=None,
        is_default=True,
    )
    row.updated_at = datetime(2026, 1, 1) + timedelta(minutes=updated_offset_min)
    return row


@pytest.mark.asyncio
async def test_duplicate_same_type_same_name_rejected_by_db(db):
    """同类型同名重复绑定 → DB 唯一约束拒绝（歧义在写入层就被杜绝）。"""

    db.add(_make_row(1, "qwen3.5:0.8b", base_url="http://ep-a"))
    await db.flush()
    db.add(_make_row(1, "qwen3.5:0.8b", base_url="http://ep-b"))

    with pytest.raises(IntegrityError):
        await db.flush()


@pytest.mark.asyncio
async def test_same_name_across_types_coexists(db):
    """跨类型同名（llm 与 vlm_image 各绑同名）合法共存——调用按 model_type 过滤互不冲突。"""
    row_llm = _make_row(1, "qwen3.5:0.8b", model_type=1, updated_offset_min=0)
    db.add(row_llm)
    row_vlm = _make_row(1, "qwen3.5:0.8b", model_type=4, updated_offset_min=5)
    db.add(row_vlm)
    await db.flush()

    from novamind.features.user.repository.model_config_repository import ModelConfigRepository

    repo = ModelConfigRepository(db)
    llm_row = await repo.get_by_user_and_model(1, "llm", "qwen3.5:0.8b")
    vlm_row = await repo.get_by_user_and_model(1, "vlm_image", "qwen3.5:0.8b")

    assert llm_row is not None and vlm_row is not None
    assert llm_row.id != vlm_row.id


@pytest.mark.asyncio
async def test_same_name_different_users_coexists(db):
    """跨用户同名合法共存（快照按用户隔离）。"""
    db.add(_make_row(1, "qwen3.5:0.8b"))
    db.add(_make_row(2, "qwen3.5:0.8b"))
    await db.flush()

    from novamind.features.user.repository.model_config_repository import ModelConfigRepository

    repo = ModelConfigRepository(db)
    assert (await repo.get_by_user_and_model(1, "llm", "qwen3.5:0.8b")) is not None
    assert (await repo.get_by_user_and_model(2, "llm", "qwen3.5:0.8b")) is not None
