"""单元测试：存量内联凭据行 → 实例的启动期回填（真实 SQLite 定向建表）。

验证不变量（正反两用例）：
1. 同 (user_id, protocol, base_url, 明文key) 的多行归组为一个实例，行绑定
   实例并清空内联 base_url/api_key；
2. 目录内 base_url 精确匹配厂商（openai.com → OpenAI）；未命中 URL 按协议
   回落目录键（openai → openai_compatible），实例始终在目录内；
3. 解密失败的行跳过并保持内联可用（失败方向安全）；
4. 幂等：二次运行零改动；同名 label 冲突自动加后缀。
"""
import sys
from datetime import datetime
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
    """注入测试用加密密钥（回填需真实加解密往返）。"""
    from novamind.shared.utils.crypto import configure_encryption_key

    configure_encryption_key("test-encryption-key-for-backfill-tests")


@pytest_asyncio.fixture
async def db():
    """SQLite 内存库，只建 user/实例/配置三表；SQLite BigInteger PK 无自增，挂 before_insert 分配 ID。"""
    from novamind.core.database.base import Base
    from novamind.features.user.models.user import User
    from novamind.features.user.models.user_model_config import UserModelConfig
    from novamind.features.user.models.user_model_instance import UserModelInstance

    tables = [User.__table__, UserModelInstance.__table__, UserModelConfig.__table__]
    counters = {UserModelInstance.__tablename__: 0, UserModelConfig.__tablename__: 0}

    for model in (UserModelInstance, UserModelConfig):
        @event.listens_for(model, "before_insert")
        def _assign_id(mapper, conn, target, _model=model, _counters=counters):
            if target.id is None:
                _counters[_model.__tablename__] += 1
                target.id = 1000 + _counters[_model.__tablename__]

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

    # 注：不开 PRAGMA foreign_keys（users.role_id 指向未建的 roles 表会报
    # no such table）；本组测试断言的是回填分组行为，不依赖 DB 级 FK 强制。

    async with engine.begin() as conn:
        await conn.run_sync(lambda sc: Base.metadata.create_all(sc, tables=tables))
    Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as session:
        yield session
    await engine.dispose()


def _insert_user(db) -> None:
    from novamind.features.user.models.user import User

    db.add(User(id=10, username="u10", email="u10@test.local", password_hash="x", role_id=1))
    db.add(User(id=11, username="u11", email="u11@test.local", password_hash="x", role_id=1))


def _make_row(user_id, model, *, protocol="openai", base_url=None, api_key=None, model_type=1):
    from novamind.features.user.models.user_model_config import UserModelConfig

    row = UserModelConfig(
        user_id=user_id, model_type=model_type, protocol=protocol,
        model=model, base_url=base_url, api_key=api_key, extra_config=None,
        instance_id=None, is_default=False,
    )
    row.created_at = datetime(2026, 1, 1)
    return row


class TestBackfill:
    async def test_grouping_binds_and_clears_inline(self, db):
        """正例：同凭据组共享实例；不同 URL 分实例；内联列清空。"""
        from novamind.features.user.models.user_model_config import UserModelConfig
        from novamind.features.user.services.model_config_backfill import (
            backfill_inline_configs_to_instances,
        )
        from novamind.shared.utils.crypto import encrypt_api_key_async

        _insert_user(db)
        same_key = await encrypt_api_key_async("sk-shared")
        db.add(_make_row(10, "gpt-4o", base_url="https://api.openai.com/v1", api_key=same_key))
        db.add(_make_row(10, "gpt-4o-mini", base_url="https://api.openai.com/v1", api_key=same_key))
        db.add(_make_row(10, "other", base_url="https://other.example.com/v1", api_key=same_key))
        await db.flush()

        bound, skipped = await backfill_inline_configs_to_instances(db)
        assert (bound, skipped) == (3, 0)

        instances = (await db.execute(select(UserModelConfig.__table__.c.instance_id))).scalars().all()
        rows = (await db.execute(select(UserModelConfig))).scalars().all()
        # 前两行同实例，第三行另一实例
        assert instances[0] == instances[1]
        assert instances[2] != instances[0]
        for row in rows:
            assert row.instance_id is not None
            assert row.base_url is None  # 内联列已清空
            assert row.api_key is None

    async def test_provider_matched_by_url_then_protocol_fallback(self, db):
        """正例：URL 精确匹配目录厂商；未命中 URL 的 openai 协议回落自定义兼容。"""
        from novamind.features.user.models.user_model_instance import UserModelInstance
        from novamind.features.user.services.model_config_backfill import (
            backfill_inline_configs_to_instances,
        )
        from novamind.shared.utils.crypto import encrypt_api_key_async

        _insert_user(db)
        key = await encrypt_api_key_async("sk-x")
        db.add(_make_row(10, "gpt-4o", base_url="https://api.openai.com/v1", api_key=key))
        db.add(_make_row(10, "deepseek-chat", base_url="https://api.deepseek.com", api_key=key))
        await db.flush()

        await backfill_inline_configs_to_instances(db)
        instances = (await db.execute(select(UserModelInstance))).scalars().all()
        providers = {i.provider: i for i in instances}
        assert providers["openai"].provider == "openai"  # URL 精确匹配
        # deepseek.com 未在目录（目录里是 /v1 结尾）→ 协议回落 openai_compatible
        assert providers["openai_compatible"].provider == "openai_compatible"

    async def test_undecryptable_key_skipped_and_kept_inline(self, db, monkeypatch):
        """反例：解密失败行跳过，保持内联凭据可用（失败方向安全）。"""
        from novamind.features.user.models.user_model_config import UserModelConfig
        from novamind.features.user.services import model_config_backfill as bf
        from novamind.features.user.services.model_config_backfill import (
            backfill_inline_configs_to_instances,
        )

        real_decrypt = bf.decrypt_api_key_async

        async def selective_decrypt(value):
            if value == "BROKEN-CIPHERTEXT":
                raise ValueError("bad ciphertext")
            return await real_decrypt(value)

        monkeypatch.setattr(bf, "decrypt_api_key_async", selective_decrypt)

        _insert_user(db)
        db.add(_make_row(10, "ok-model", base_url="https://api.openai.com/v1", api_key="BROKEN-CIPHERTEXT"))
        await db.flush()

        bound, skipped = await backfill_inline_configs_to_instances(db)
        assert (bound, skipped) == (0, 1)
        row = (await db.execute(select(UserModelConfig))).scalar_one()
        assert row.instance_id is None
        assert row.api_key == "BROKEN-CIPHERTEXT"  # 内联保持原状

    async def test_idempotent_second_run_noop(self, db):
        """正例：二次运行零改动（instance_id IS NULL 过滤天然幂等）。"""
        from novamind.features.user.models.user_model_instance import UserModelInstance
        from novamind.features.user.services.model_config_backfill import (
            backfill_inline_configs_to_instances,
        )
        from novamind.shared.utils.crypto import encrypt_api_key_async

        _insert_user(db)
        db.add(_make_row(10, "gpt-4o", base_url="https://api.openai.com/v1", api_key=await encrypt_api_key_async("sk")))
        await db.flush()

        await backfill_inline_configs_to_instances(db)
        count_before = len((await db.execute(select(UserModelInstance))).scalars().all())

        bound, skipped = await backfill_inline_configs_to_instances(db)
        assert (bound, skipped) == (0, 0)
        count_after = len((await db.execute(select(UserModelInstance))).scalars().all())
        assert count_after == count_before == 1

    async def test_duplicate_label_gets_suffix(self, db):
        """正例：同名 label 已被占用时自动加后缀（label-2）。"""
        from novamind.features.user.models.user_model_instance import UserModelInstance
        from novamind.features.user.services.model_config_backfill import (
            backfill_inline_configs_to_instances,
        )
        from novamind.shared.utils.crypto import encrypt_api_key_async

        _insert_user(db)
        key = await encrypt_api_key_async("sk-x")
        db.add(_make_row(10, "a", base_url="https://unknown-a.example.com", api_key=key))
        db.add(_make_row(10, "b", base_url="https://unknown-b.example.com", api_key=key))
        await db.flush()

        await backfill_inline_configs_to_instances(db)
        names = sorted(
            i.name for i in (await db.execute(select(UserModelInstance))).scalars().all()
        )
        # 两行 URL 不同 → 各建实例；同 label 冲突 → 后者加 -2 后缀
        assert names[0] == names[1].rsplit("-", 1)[0]
        assert names[1].endswith("-2")
