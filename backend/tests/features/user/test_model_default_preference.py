"""单元测试：显式默认模型偏好（真实 SQLite 定向建表）。

验证不变量（正反两用例）：
1. get_default_config：显式 is_default 行优先于 created_at 排序；
2. 无任何标记时回落 created_at 最近一行（历史行为不变）；
3. set_default_model：设新默认原子清同类型旧标记，响应回显 is_default；
4. 类型不符 / 他人配置 → ModelConfigNotFoundError（归属与一致性校验）。
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture(scope="session", autouse=True)
def _configure_crypto():
    """注入测试用加密密钥（服务构造依赖，本组测试不实际加解密）。"""
    from novamind.shared.utils.crypto import configure_encryption_key

    configure_encryption_key("test-encryption-key-for-default-tests")


@pytest_asyncio.fixture
async def db():
    """SQLite 内存库，只建 user/实例/配置三表；挂 before_insert 分配自增 ID。"""
    from novamind.core.database.base import Base
    from novamind.features.user.models.user import User
    from novamind.features.user.models.user_model_config import UserModelConfig
    from novamind.features.user.models.user_model_instance import UserModelInstance

    tables = [User.__table__, UserModelInstance.__table__, UserModelConfig.__table__]
    counter = {"n": 0}

    @event.listens_for(UserModelConfig, "before_insert")
    def _assign_id(mapper, conn, target):
        if target.id is None:
            counter["n"] += 1
            target.id = 100 + counter["n"]

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda sc: Base.metadata.create_all(sc, tables=tables))
    Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as session:
        yield session
    await engine.dispose()


def _make_row(user_id, model, *, model_type=1, created_offset_min=0, is_default=False):
    from novamind.features.user.models.user_model_config import UserModelConfig

    row = UserModelConfig(
        user_id=user_id, model_type=model_type, protocol="openai",
        model=model, base_url=None, api_key=None, extra_config=None,
        instance_id=None, is_default=is_default,
    )
    row.created_at = datetime(2026, 1, 1) + timedelta(minutes=created_offset_min)
    row.updated_at = row.created_at
    return row


class TestGetDefaultConfig:
    async def test_explicit_default_beats_recency(self, db):
        """正例：is_default 行优先于 created_at 排序。"""
        from novamind.features.user.repository.model_config_repository import ModelConfigRepository

        db.add(_make_row(10, "older-default", created_offset_min=0, is_default=True))
        db.add(_make_row(10, "newer-plain", created_offset_min=10))
        await db.flush()

        repo = ModelConfigRepository(db)
        got = await repo.get_default_config(10, "llm")
        assert got.model == "older-default"

    async def test_recency_fallback_without_mark(self, db):
        """正例（不误伤）：无标记时回落 created_at 最近一行。"""
        from novamind.features.user.repository.model_config_repository import ModelConfigRepository

        db.add(_make_row(10, "older", created_offset_min=0))
        db.add(_make_row(10, "newer", created_offset_min=10))
        await db.flush()

        repo = ModelConfigRepository(db)
        got = await repo.get_default_config(10, "llm")
        assert got.model == "newer"

    async def test_no_configs_returns_none(self, db):
        """反例：该类型无配置返回 None。"""
        from novamind.features.user.repository.model_config_repository import ModelConfigRepository

        repo = ModelConfigRepository(db)
        assert await repo.get_default_config(10, "embedding") is None

    async def test_type_scoped(self, db):
        """正例：默认按类型隔离（llm 的默认不影响 embedding）。"""
        from novamind.features.user.repository.model_config_repository import ModelConfigRepository

        db.add(_make_row(10, "llm-model", model_type=1, created_offset_min=0, is_default=True))
        db.add(_make_row(10, "emb-model", model_type=2, created_offset_min=1))
        await db.flush()

        repo = ModelConfigRepository(db)
        assert (await repo.get_default_config(10, "llm")).model == "llm-model"
        assert (await repo.get_default_config(10, "embedding")).model == "emb-model"


class TestSetDefaultModel:
    async def test_set_default_clears_previous(self, db):
        """正例：设新默认原子清同类型旧标记。"""
        from novamind.features.user.models.user_model_config import UserModelConfig
        from novamind.features.user.services.model_config_service import ModelConfigService

        db.add(_make_row(10, "model-a", created_offset_min=0))
        db.add(_make_row(10, "model-b", created_offset_min=5))
        await db.flush()
        rows = {r.model: r for r in (await db.execute(select(UserModelConfig))).scalars().all()}

        svc = ModelConfigService(db)
        resp = await svc.set_default_model(10, rows["model-a"].id, "llm")

        assert resp.is_default is True
        refreshed = {r.model: r for r in (await db.execute(select(UserModelConfig))).scalars().all()}
        assert refreshed["model-a"].is_default is True
        assert refreshed["model-b"].is_default is False

        # 再切到 model-b：旧标记被清（单默认不变量）
        await svc.set_default_model(10, rows["model-b"].id, "llm")
        refreshed = {r.model: r for r in (await db.execute(select(UserModelConfig))).scalars().all()}
        assert refreshed["model-b"].is_default is True
        assert refreshed["model-a"].is_default is False

    async def test_type_mismatch_rejected(self, db):
        """反例：请求类型与配置行类型不符 → 404 语义错误。"""
        from novamind.features.user.exceptions import ModelConfigNotFoundError
        from novamind.features.user.models.user_model_config import UserModelConfig
        from novamind.features.user.services.model_config_service import ModelConfigService

        db.add(_make_row(10, "llm-only", model_type=1))
        await db.flush()
        row = (await db.execute(select(UserModelConfig))).scalars().first()

        svc = ModelConfigService(db)
        with pytest.raises(ModelConfigNotFoundError):
            await svc.set_default_model(10, row.id, "embedding")

    async def test_foreign_config_rejected(self, db):
        """反例：他人配置按不存在处理（归属校验）。"""
        from novamind.features.user.exceptions import ModelConfigNotFoundError
        from novamind.features.user.models.user_model_config import UserModelConfig
        from novamind.features.user.services.model_config_service import ModelConfigService

        db.add(_make_row(10, "mine"))
        await db.flush()
        row = (await db.execute(select(UserModelConfig))).scalars().first()

        svc = ModelConfigService(db)
        with pytest.raises(ModelConfigNotFoundError):
            await svc.set_default_model(11, row.id, "llm")
