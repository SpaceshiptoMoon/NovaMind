"""单元测试：存量模型行协议改名迁移（启动期幂等数据迁移）。

验证不变量（正反两用例）：
1. 正例：rerank+openai → cohere；vlm+openai_video → qwen_video（各自精确命中）；
2. 反例：llm 行的 openai 不动；rerank/vlm 行的其他协议值不动；
3. 幂等：二次运行零改动。
"""
import sys
from datetime import datetime
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def db():
    """SQLite 内存库，只建 user + 配置表；BigInteger PK 挂 before_insert 分配 ID。"""
    from sqlalchemy import event

    from novamind.core.database.base import Base
    from novamind.features.user.models.user import User
    from novamind.features.user.models.user_model_config import UserModelConfig

    tables = [User.__table__, UserModelConfig.__table__]
    counters = {UserModelConfig.__tablename__: 0}

    @event.listens_for(UserModelConfig, "before_insert")
    def _assign_id(mapper, conn, target):
        if target.id is None:
            counters[UserModelConfig.__tablename__] += 1
            target.id = 500 + counters[UserModelConfig.__tablename__]

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(lambda sc: Base.metadata.create_all(sc, tables=tables))
    Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as session:
        yield session
    await engine.dispose()


async def _seed(db) -> None:
    """插入正反两面的行。"""
    from novamind.features.user.models.user import User
    from novamind.features.user.models.user_model_config import UserModelConfig
    from novamind.features.user.repository.model_config_repository import (
        MODEL_TYPE_MAP,
    )

    t = {k: v.value for k, v in MODEL_TYPE_MAP.items()}

    def _row(user_id, model, protocol, model_type):
        r = UserModelConfig(
            user_id=user_id, model_type=model_type, protocol=protocol,
            model=model, base_url=None, api_key=None, extra_config=None,
            instance_id=None, is_default=False,
        )
        r.created_at = datetime(2026, 1, 1)
        return r

    db.add(User(id=10, username="u10", email="u10@test.local", password_hash="x", role_id=1))
    # 正例：协议改名两条 + 类型重分类一条（vlm_image+qwen_video → vlm_video）
    db.add(_row(10, "bge-reranker", "openai", t["rerank"]))
    db.add(_row(10, "qwen-vl-max", "openai_video", t["vlm_image"]))
    db.add(_row(10, "qwen-vl-plus", "qwen_video", t["vlm_image"]))
    # 反例：同名旧协议在其他类型上语义不同；其他协议值不动；图片协议不重分类
    db.add(_row(10, "gpt-4o-mini", "openai", t["llm"]))
    db.add(_row(10, "bge-m3", "ollama", t["embedding"]))
    db.add(_row(10, "weird-reranker", "anthropic", t["rerank"]))
    db.add(_row(10, "llava", "ollama", t["vlm_image"]))
    db.add(_row(10, "gpt-4o", "openai", t["vlm_image"]))
    await db.flush()


async def _rows(db) -> dict[str, tuple[str, str]]:
    from novamind.features.user.models.user_model_config import UserModelConfig

    rows = (await db.execute(select(UserModelConfig))).scalars().all()
    return {r.model: (r.protocol, str(r.model_type)) for r in rows}


class TestLegacyProtocolValueMigration:
    async def test_renames_hit_only_exact_pairs(self, db):
        """正例+反例：协议改名/类型重分类只命中各自精确组合。"""
        from novamind.features.user.api.startup import (
            _migrate_legacy_protocol_values,
        )
        from novamind.features.user.repository.model_config_repository import (
            MODEL_TYPE_MAP,
        )

        await _seed(db)
        await _migrate_legacy_protocol_values(db)

        video_t = str(MODEL_TYPE_MAP["vlm_video"].value)
        rows = await _rows(db)
        assert rows["bge-reranker"] == ("cohere", rows["bge-reranker"][1])  # 协议改名
        assert rows["bge-reranker"][1] == str(MODEL_TYPE_MAP["rerank"].value)
        assert rows["qwen-vl-max"] == ("qwen_video", rows["qwen-vl-max"][1])  # 协议改名
        assert rows["qwen-vl-plus"] == ("qwen_video", video_t)  # 正例：重分类入视频池
        assert rows["gpt-4o-mini"] == ("openai", str(MODEL_TYPE_MAP["llm"].value))  # 反例
        assert rows["bge-m3"] == ("ollama", rows["bge-m3"][1])  # 反例：其他协议不动
        assert rows["weird-reranker"] == ("anthropic", rows["weird-reranker"][1])  # 反例
        # 反例：图片协议的 vlm 行保持图片池（编号 4），不被重分类
        assert rows["llava"] == ("ollama", str(MODEL_TYPE_MAP["vlm_image"].value))
        assert rows["gpt-4o"] == ("openai", str(MODEL_TYPE_MAP["vlm_image"].value))

    async def test_idempotent_second_run_noop(self, db):
        """幂等：二次运行零改动。"""
        from novamind.features.user.api.startup import (
            _migrate_legacy_protocol_values,
        )

        await _seed(db)
        await _migrate_legacy_protocol_values(db)
        before = await _rows(db)

        await _migrate_legacy_protocol_values(db)
        assert await _rows(db) == before
