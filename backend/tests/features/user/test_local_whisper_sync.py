"""单元测试：本地 ASR 档位启动期自动供给（幂等预装配）。

不变量（正反两用例）：
1. 正例：本机已下载档位 → 自动创建共享"本地 Whisper"端点 + 逐档位模型行；
   重复运行幂等；用户删除的档位行随启动重新供给（预装配语义）；
2. 反例：管理员缺失 / 本机无已下载档位 → 跳过不建行。
"""
import sys
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def db():
    """SQLite 内存库，user/实例/配置三表；BigInteger PK 挂 before_insert 分配 ID。"""
    from sqlalchemy import event as sa_event

    from novamind.core.database.base import Base
    from novamind.features.user.models.role import Role
    from novamind.features.user.models.user import User
    from novamind.features.user.models.user_model_config import UserModelConfig
    from novamind.features.user.models.user_model_instance import UserModelInstance

    tables = [
        Role.__table__,
        User.__table__,
        UserModelInstance.__table__,
        UserModelConfig.__table__,
    ]
    counters = {
        UserModelInstance.__tablename__: 0,
        UserModelConfig.__tablename__: 0,
    }

    for model in (UserModelInstance, UserModelConfig):
        @sa_event.listens_for(model, "before_insert")
        def _assign_id(mapper, conn, target, _model=model, _counters=counters):
            if target.id is None:
                _counters[_model.__tablename__] += 1
                target.id = 700 + _counters[_model.__tablename__]

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda sc: Base.metadata.create_all(sc, tables=tables))
    Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as session:
        yield session
    await engine.dispose()


@pytest.fixture
def fake_tier_dirs(monkeypatch, tmp_path):
    """伪造本机已下载档位：default_faster_whisper_cache_dir 指向临时目录。"""
    created: list[str] = []

    def fake_dir(slug: str) -> Path:
        d = tmp_path / slug
        d.mkdir(parents=True, exist_ok=True)
        if slug in created:
            (d / "model.bin").write_bytes(b"stub")
        return d

    def download(*slugs: str) -> None:
        created.extend(slugs)
        for slug in slugs:
            fake_dir(slug)

    monkeypatch.setattr(
        "novamind.engines.document.media.audio.default_faster_whisper_cache_dir",
        fake_dir,
    )
    fake_dir("large-v3")  # 目录骨架先建好（无 model.bin = 未下载）
    return download


async def _seed_admin(db) -> None:
    from novamind.features.user.models.user import User

    db.add(User(id=10, username="admin", email="a@test.local", password_hash="x", role_id=1))
    await db.flush()


class TestLocalWhisperSync:
    async def test_provisions_instance_and_tier_rows(self, db, fake_tier_dirs):
        """正例：已下载档位 → 共享端点 + 逐档位模型行；幂等；删除后重新供给。"""
        from novamind.features.user.api.startup import _sync_local_whisper_models
        from novamind.features.user.models.user_model_config import UserModelConfig
        from novamind.features.user.models.user_model_instance import UserModelInstance

        await _seed_admin(db)
        fake_tier_dirs("large-v3", "small")

        await _sync_local_whisper_models(db)

        instances = (await db.execute(select(UserModelInstance))).scalars().all()
        assert len(instances) == 1
        assert instances[0].name == "本地 Whisper"
        assert instances[0].protocol == "local"

        rows = (await db.execute(select(UserModelConfig))).scalars().all()
        assert {r.model for r in rows} == {"large-v3", "small"}
        assert all(r.protocol == "local" and r.instance_id == instances[0].id for r in rows)

        # 幂等：二次运行零新增
        await _sync_local_whisper_models(db)
        assert len((await db.execute(select(UserModelInstance))).scalars().all()) == 1
        assert len((await db.execute(select(UserModelConfig))).scalars().all()) == 2

        # 预装配语义：删除某档位行后，下次启动重新供给
        for r in (await db.execute(select(UserModelConfig))).scalars().all():
            if r.model == "small":
                await db.delete(r)
        await db.flush()
        await _sync_local_whisper_models(db)
        models = {r.model for r in (await db.execute(select(UserModelConfig))).scalars().all()}
        assert "small" in models

    async def test_skips_when_admin_missing_or_no_tiers(self, db, fake_tier_dirs):
        """反例：管理员缺失 / 本机无已下载档位 → 不建端点不建行。"""
        from novamind.features.user.api.startup import _sync_local_whisper_models
        from novamind.features.user.models.user_model_config import UserModelConfig
        from novamind.features.user.models.user_model_instance import UserModelInstance

        # 管理员缺失
        await _sync_local_whisper_models(db)
        assert (await db.execute(select(UserModelInstance))).scalars().all() == []

        # 补管理员，但无已下载档位
        await _seed_admin(db)
        await _sync_local_whisper_models(db)
        assert (await db.execute(select(UserModelInstance))).scalars().all() == []
        assert (await db.execute(select(UserModelConfig))).scalars().all() == []
