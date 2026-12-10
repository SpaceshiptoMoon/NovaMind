"""单元测试：公用本地 ASR 档位供给（幂等预装配，谁都可读可调）。

不变量（正反两用例）：
1. 正例：为每个用户独立供给——共享语义 = 每个用户都有自己的本地档位行
   （独立端点 + 逐档位模型行）；重复运行幂等；删除后重新供给（预装配）；
2. 反例：本机无已下载档位 → 零行；已存在档位行跳过。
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
    """SQLite 内存库，role/user/实例/配置四表（user.role 关系懒加载需要 roles）。"""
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
    """伪造本机已下载档位：cache_dir 指向临时目录，download() 标记已下载。"""
    from pathlib import Path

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


async def _seed_users(db, *ids: int) -> None:
    from novamind.features.user.models.user import User

    for uid in ids:
        db.add(User(id=uid, username=f"u{uid}", email=f"u{uid}@test.local", password_hash="x", role_id=1))
    await db.flush()


async def _provision(db, uid: int) -> int:
    from novamind.features.user.services.model_config_service import ModelConfigService

    return await ModelConfigService(db).provision_local_whisper_models(uid)


class TestPublicLocalModelProvisioning:
    async def test_each_user_gets_own_tiers(self, db, fake_tier_dirs):
        """公用语义：每个用户独立供给端点+档位行，互不影响。"""
        from novamind.features.user.models.user_model_config import UserModelConfig

        await _seed_users(db, 10, 11)
        fake_tier_dirs("large-v3", "small")

        assert await _provision(db, 10) == 2
        assert await _provision(db, 11) == 2

        rows10 = (
            await db.execute(
                select(UserModelConfig).where(UserModelConfig.user_id == 10)
            )
        ).scalars().all()
        rows11 = (
            await db.execute(
                select(UserModelConfig).where(UserModelConfig.user_id == 11)
            )
        ).scalars().all()
        assert {r.model for r in rows10} == {"large-v3", "small"}
        assert {r.model for r in rows11} == {"large-v3", "small"}
        # 各用户独立端点（公用 = 人手一份，互不干扰）
        assert rows10[0].instance_id != rows11[0].instance_id

    async def test_idempotent_and_reprovision_after_delete(self, db, fake_tier_dirs):
        """幂等 + 预装配：重复零新增；删除的档位行随供给恢复。"""
        from novamind.features.user.models.user_model_config import UserModelConfig

        await _seed_users(db, 10)
        fake_tier_dirs("large-v3", "small")
        await _provision(db, 10)
        before = len(
            (await db.execute(select(UserModelConfig))).scalars().all()
        )

        assert await _provision(db, 10) == 0  # 幂等
        after = len(
            (await db.execute(select(UserModelConfig))).scalars().all()
        )
        assert after == before

        # 删除一档 → 重新供给
        for r in (await db.execute(select(UserModelConfig))).scalars().all():
            if r.model == "small":
                await db.delete(r)
        await db.flush()
        assert await _provision(db, 10) == 1
        models = {r.model for r in (await db.execute(select(UserModelConfig))).scalars().all()}
        assert "small" in models

    async def test_no_downloaded_tiers_means_zero_rows(self, db, fake_tier_dirs):
        """反例：本机无已下载档位 → 零行（目录骨架不算）。"""
        from novamind.features.user.models.user_model_config import UserModelConfig

        await _seed_users(db, 10)
        await _provision(db, 10)
        rows = (await db.execute(select(UserModelConfig))).scalars().all()
        assert rows == []
