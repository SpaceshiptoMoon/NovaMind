"""D-8 Redis 停机业务路径降级：五条路径逐一断言 200 与 DB 直查数据正确。

L6 实测（docs/test-report-audit-fixes-2026-12.md D-8）：停 Redis 后登录
fail-open 可进，但 KB 检索/空间列表/详情/空间创建/模型配置创建全部
500 INTERNAL_ERROR。根因在认证黑名单查询（core/auth/dependencies.py）对
Redis 故障原样上抛 AuthBlacklistError（非 BaseAPIError → 500 兜底）；
其余缓存依赖（get_or_load / RedisCache 包装 / 各 repo 缓存）本就有降级。

修复后不变量：
1. stub Redis 全操作抛 ConnectionError → 五路径全部 200，数据来自 DB 直查；
2. Redis 正常 → 行为不回归（检索缓存正常读写、命中标记 cached=True）；
3. 降级有 warning 留痕（认证 fail-open、缓存读写降级各自记录）；
4. 写路径降级不产生脏缓存（缓存写失败即跳过，键不落库）。
"""
import json as _json
import sys
from fnmatch import fnmatchcase
from pathlib import Path
from types import SimpleNamespace

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import httpx
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

pytest.importorskip("aiosqlite")

from novamind.core.auth import dependencies as auth_deps
from novamind.core.database.base import Base
from novamind.core.database.database import get_db
from novamind.core.middleware.base_exception_handler import setup_global_exception_handlers
from novamind.engines.rag.retrieval_engine import RetrievalEngine
from novamind.features.knowledge_space.api.dependencies import (
    get_search_service,
    get_space_service,
)
from novamind.features.knowledge_space.api.exception_handlers import (
    setup_knowledge_space_exception_handlers,
)
from novamind.features.knowledge_space.api.search_routes import router as search_router
from novamind.features.knowledge_space.api.space_router import router as space_router
from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBase
from novamind.features.knowledge_space.models.knowledge_space import KnowledgeSpace
from novamind.features.knowledge_space.models.space_audit_log import SpaceAuditLog
from novamind.features.knowledge_space.models.space_member import SpaceMember
from novamind.features.knowledge_space.services.space_service import SpaceService
from novamind.features.user.api.exception_handlers import setup_user_exception_handlers
from novamind.features.user.api.model_config_routes import router as model_config_router
from novamind.features.user.models.role import Permission, Role, RolePermission
from novamind.features.user.models.user import User
from novamind.features.user.models.user_model_config import UserModelConfig
from novamind.features.user.services.auth_service import AuthService
from novamind.features.user.services.model_config_service import ModelConfigService

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

USER_ID = 7
SPACE_ID = 101
KB_ID = 201


class _Recorder:
    """模块 logger 替身：记录 (level, event) 供断言（structlog 直写 stdout，
    caplog 捕获不可靠，见 test_database_commit_error_contract.py 同款）。"""

    def __init__(self):
        self.events: list[tuple[str, str]] = []

    def _rec(self, level, event, **kw):
        self.events.append((level, event))

    def warning(self, event, **kw):
        self._rec("warning", event)

    def error(self, event, **kw):
        self._rec("error", event)

    def info(self, event, **kw):
        self._rec("info", event)

    def debug(self, event, **kw):
        self._rec("debug", event)


class OutageRedis:
    """双形状 Redis 替身：RedisCache 包装面（业务缓存）+ 裸 redis-py 面（黑名单）。

    fail=True 时所有操作抛 ConnectionError，模拟「运行中掉线」——不是
    「未装配」（那条路已有 None 降级），L6 实测的正是前者。
    """

    def __init__(self, *, fail: bool = True):
        # fail 默认 True：harness 语义 = 停机窗口内被测（L6 实测场景）；
        # 对照用例显式切回 False
        self.store: dict[str, object] = {}
        self.fail = fail
        self.redis_client = self  # get_raw_redis 直取裸客户端属性

    def _check(self):
        if self.fail:
            raise ConnectionError("redis down")

    # ===== RedisCache 包装面（业务缓存路径） =====

    async def get(self, key):
        self._check()
        raw = self.store.get(key)
        if raw is None:
            return None
        if isinstance(raw, str):
            try:
                return _json.loads(raw)
            except Exception:
                return raw
        return raw

    async def set(self, key, value, expire=None):
        self._check()
        self.store[key] = (
            value if isinstance(value, (str, bytes))
            else _json.dumps(value, ensure_ascii=False)
        )
        return True

    async def delete(self, *keys):
        self._check()
        n = 0
        for k in keys:
            if self.store.pop(k, None) is not None:
                n += 1
        return n

    async def delete_by_pattern(self, pattern, batch_size=100):
        self._check()
        matched = [k for k in list(self.store) if fnmatchcase(k, pattern)]
        for k in matched:
            self.store.pop(k, None)
        return len(matched)

    async def connect(self):
        return None

    # ===== 裸 redis-py 面（认证黑名单 pipeline，get_raw_redis 复用本实例） =====

    async def exists(self, key):
        self._check()
        return 1 if key in self.store else 0

    def pipeline(self, transaction=True):
        owner = self

        class _Pipe:
            def __init__(self):
                self.ops: list[tuple[str, str]] = []

            def exists(self, key):
                self.ops.append(("exists", key))
                return self

            def get(self, key):
                self.ops.append(("get", key))
                return self

            async def execute(self):
                owner._check()
                return [
                    (1 if key in owner.store else 0) if op == "exists"
                    else owner.store.get(key)
                    for op, key in self.ops
                ]

        return _Pipe()


class OutageRedisFactory:
    """client_factory 单例口替身：业务代码经 get_redis_client() 拿到同一假实例。"""

    def __init__(self, fake: OutageRedis):
        self.fake = fake

    async def connect(self):
        return None


def _stub_es_client(space_id: int, kb_id: int):
    """ES 客户端替身：检索返回一条 canned 命中，建索引成功（ES 维度不在本测试范围）。"""

    async def search_by_mode(**kwargs):
        return [{
            "chunk_id": "c1",
            "score": 0.9,
            "source": {
                "chunk_id": "c1", "content": "redis 停机降级命中的内容",
                "document_id": 11, "chunk_index": 0,
                "kb_id": kb_id, "space_id": space_id, "metadata": {},
                "file_info": None, "questions": None,
            },
        }]

    async def create_index(**kwargs):
        return True

    async def _noop(*args, **kwargs):
        return None

    return SimpleNamespace(
        search_by_mode=search_by_mode,
        create_index=create_index,
        get_chunk=_noop,
        get_children_chunks=_noop,
        get_document_chunks=_noop,
    )


class _Harness:
    """五路径 ASGI 装配：真实路由 + 真实认证链 + sqlite + 可注入故障的 Redis。"""

    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch
        self.redis = OutageRedis()
        self.auth_logger = _Recorder()
        self.engine_logger = _Recorder()
        self.repo_logger = _Recorder()
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.maker = async_sessionmaker(self.engine, expire_on_commit=False)

    async def setup(self):
        from novamind.shared.storage.client_factory import ClientFactory

        monkeypatch = self.monkeypatch
        # Redis 单例口：auth 黑名单 / get_redis_cache / 各 repo 缓存全部命中此假实例
        monkeypatch.setitem(ClientFactory._instances, "redis", self.redis)
        # 降级 warning 留痕：structlog 直写 stdout，caplog 不可靠 → 换录制桩
        monkeypatch.setattr(auth_deps, "logger", self.auth_logger, raising=False)
        import novamind.features.knowledge_space.repository.space_repository as sr_mod
        monkeypatch.setattr(sr_mod, "get_logger", lambda name: self.repo_logger)

        # sqlite 对 BigInteger 主键不自增（已知建表陷阱）：路由内插入的行
        # （空间/成员/模型配置/审计）无法显式赋 id，建表期把这些 PK 换成
        # Integer（rowid 别名自增），create_all 完成即还原共享 metadata
        from sqlalchemy import Integer

        swap_tables = [
            KnowledgeSpace.__table__, SpaceMember.__table__,
            UserModelConfig.__table__, SpaceAuditLog.__table__,
        ]
        swapped = [(t.c.id, t.c.id.type) for t in swap_tables]
        for col, _ in swapped:
            col.type = Integer()
        try:
            async with self.engine.begin() as conn:
                await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=[
                    Role.__table__, Permission.__table__, RolePermission.__table__,
                    User.__table__, KnowledgeSpace.__table__, SpaceMember.__table__,
                    KnowledgeBase.__table__, UserModelConfig.__table__,
                    SpaceAuditLog.__table__,
                ]))
        finally:
            for col, original_type in swapped:
                col.type = original_type
        async with self.maker() as session:
            session.add(Role(id=1, code="user", name="普通用户"))
            session.add(User(
                id=USER_ID, username="alice", email="alice@test.dev",
                password_hash="x", role_id=1, status=1,
            ))
            # embedding 模型配置（空间创建严格校验路径的维度来源）
            session.add(UserModelConfig(
                id=1, user_id=USER_ID, model_type=2, protocol="openai",
                model="emb-x", base_url="http://stub/v1", api_key=None,
                extra_config={"dimension": 4}, is_default=True,
            ))
            session.add(KnowledgeSpace(
                id=SPACE_ID, name="停机空间", owner_id=USER_ID, visibility=0,
                status=1, config={"embedding": {"model": "emb-x", "dimension": 4}},
            ))
            session.add(SpaceMember(
                id=1, space_id=SPACE_ID, user_id=USER_ID, status=1,
            ))
            session.add(KnowledgeBase(
                id=KB_ID, space_id=SPACE_ID, name="停机库", creator_id=USER_ID,
                config={"embedding": {}}, status=1,
            ))
            await session.commit()

        # 模型配置创建的上游探针不在本测试范围（D-8 只关注 Redis 维度）
        async def _no_verify(self_):
            return None

        monkeypatch.setattr(ModelConfigService, "_verify_model_connection", _no_verify)

        # 审计写走独立会话（get_db_session，生产连主库）：测试内改道 sqlite，
        # 不改审计「独立会话、不随业务回滚」的设计语义
        import contextlib

        import novamind.features.knowledge_space.services.audit_service as audit_mod

        @contextlib.asynccontextmanager
        async def _fake_audit_session():
            async with self.maker() as session:
                yield session

        monkeypatch.setattr(audit_mod, "get_db_session", _fake_audit_session)

        # 配置单例可能在 collection 期 import 时已加载（无测试 env）→ 置空重载，
        # 让 SECRET_KEY/ENCRYPTION_KEY 解析到 conftest 注入的强随机值
        import novamind.setting.yaml_config.loader as cfg_loader
        monkeypatch.setattr(cfg_loader, "_config", None)
        monkeypatch.setattr(cfg_loader, "_config_dict", None)
        monkeypatch.setattr(cfg_loader, "_loader", None)

        # api_key 加密走启动装配点注入的密钥（ensure_crypto_key 幂等）；
        # 重载配置后从新配置装配一次，供加密模块取到测试密钥
        import novamind.core.bootstrap as bootstrap_mod
        from novamind.core.bootstrap import ensure_crypto_key
        bootstrap_mod._crypto_ready = False
        ensure_crypto_key()
        monkeypatch.setattr(bootstrap_mod, "_crypto_ready", True)

        self.token = await AuthService.create_access_token(
            user_id=USER_ID, username="alice", email="alice@test.dev",
            role_code="user",
        )

        # ===== 装配 app：真实路由 + 真实认证链 =====
        app = FastAPI()
        app.include_router(space_router, prefix="/api/v1/spaces")
        app.include_router(
            search_router,
            prefix="/api/v1/spaces/{space_id}/knowledge-bases/{kb_id}/search",
        )
        app.include_router(model_config_router, prefix="/api/v1/user")
        setup_global_exception_handlers(app)
        setup_knowledge_space_exception_handlers(app)
        setup_user_exception_handlers(app)

        async def override_db():
            # 对齐生产 get_db_session 契约：正常退出提交、异常回滚
            async with self.maker() as session:
                try:
                    yield session
                    await session.commit()
                except Exception:
                    await session.rollback()
                    raise

        async def override_space_service(db: AsyncSession = Depends(get_db)):
            return SpaceService(
                db,
                es_client=_stub_es_client(SPACE_ID, KB_ID),
                minio_client=SimpleNamespace(),
                model_config_service=ModelConfigService(db),
            )

        async def override_search_service(db: AsyncSession = Depends(get_db)):
            engine = RetrievalEngine(
                _stub_es_client(SPACE_ID, KB_ID), self.engine_logger,
                cache_port=self.redis,
            )
            from novamind.features.knowledge_space.services.search_service import (
                SearchService,
            )
            return SearchService(
                session=db,
                es_client=_stub_es_client(SPACE_ID, KB_ID),
                model_config_service=ModelConfigService(db),
                retrieval_engine=engine,
            )

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_space_service] = override_space_service
        app.dependency_overrides[get_search_service] = override_search_service
        self.app = app

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test"
        )

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


@pytest_asyncio.fixture
async def harness(monkeypatch):
    h = _Harness(monkeypatch)
    await h.setup()
    yield h
    # aiosqlite 连接线程不回收会让 pytest 进程在会话收尾挂起
    await h.engine.dispose()


# ========== 1. 降级：五路径逐一 200 + DB 直查数据正确 ==========

async def test_kb_search_degrades_with_and_without_cache(harness):
    """路径1：KB 检索（use_cache 有/无）Redis 停机 → 200 且结果来自 DB 直查段。"""
    async with harness.client() as client:
        for use_cache in (True, False):
            r = await client.post(
                f"/api/v1/spaces/{SPACE_ID}/knowledge-bases/{KB_ID}/search",
                json={"query": "停机", "search_mode": "content_bm25",
                      "top_k": 5, "use_cache": use_cache},
                headers=harness.headers(),
            )
            assert r.status_code == 200, f"use_cache={use_cache}: {r.text[:200]}"
            body = r.json()
            assert body["total"] == 1
            assert body["results"][0]["chunk_id"] == "c1"
            assert body["cached"] is False
    # 降级留痕：认证 fail-open 与检索缓存读降级均有 warning
    assert any("认证黑名单查询失败" in ev for _, ev in harness.auth_logger.events)
    assert any("读取检索缓存失败" in ev for _, ev in harness.engine_logger.events)
    # 写路径降级无脏缓存：缓存写失败即跳过，search: 键不落库
    assert not any(k.startswith("search:") for k in harness.redis.store)


async def test_space_list_degrades(harness):
    """路径2：GET /spaces 列表 Redis 停机 → 200，DB 直查数据正确。"""
    async with harness.client() as client:
        r = await client.get("/api/v1/spaces", headers=harness.headers())
    assert r.status_code == 200, r.text[:200]
    body = r.json()
    assert body["total"] >= 1
    assert any(s["id"] == SPACE_ID and s["name"] == "停机空间" for s in body["items"])
    assert any("认证黑名单查询失败" in ev for _, ev in harness.auth_logger.events)


async def test_space_detail_degrades(harness):
    """路径3：GET /spaces/{id} 详情 Redis 停机 → 200（空间缓存读降级直查 DB）。"""
    async with harness.client() as client:
        r = await client.get(f"/api/v1/spaces/{SPACE_ID}", headers=harness.headers())
    assert r.status_code == 200, r.text[:200]
    assert r.json()["id"] == SPACE_ID
    # 降级留痕：空间缓存读取失败 warning（repo 层降级直查 DB）
    assert any("读取空间缓存失败" in ev for _, ev in harness.repo_logger.events)
    assert any("认证黑名单查询失败" in ev for _, ev in harness.auth_logger.events)


async def test_space_create_degrades_with_embedding_strict_validation(harness):
    """路径4：空间创建 Redis 停机 → 200；embedding 严格校验（维度回填）照常工作。"""
    payload = {
        "name": "停机新建空间",
        "visibility": 0,
        "config": {"embedding": {"model": "emb-x"}},
    }
    async with harness.client() as client:
        r = await client.post("/api/v1/spaces", json=payload, headers=harness.headers())
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    new_id = body["id"]
    # DB 直查：空间落库、embedding 维度从模型配置回填、创建者成员行存在
    async with harness.maker() as session:
        space = await session.get(KnowledgeSpace, new_id)
        assert space is not None
        assert space.embedding_model == "emb-x"
        assert space.embedding_dimension == 4
        members = (await session.execute(
            select(SpaceMember).where(SpaceMember.space_id == new_id)
        )).scalars().all()
        assert any(m.user_id == USER_ID for m in members)
    assert any("认证黑名单查询失败" in ev for _, ev in harness.auth_logger.events)


async def test_model_config_create_degrades(harness):
    """路径5：模型配置创建 Redis 停机 → 200，配置落库且密钥不落明文。"""
    payload = {
        "model_type": "llm", "protocol": "openai", "model": "gpt-x",
        "base_url": "http://stub/v1", "api_key": "sk-outage-test",
    }
    async with harness.client() as client:
        r = await client.post(
            "/api/v1/user/model-configs", json=payload, headers=harness.headers()
        )
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    async with harness.maker() as session:
        cfg = await session.get(UserModelConfig, body["id"])
        assert cfg is not None and cfg.model == "gpt-x"
        assert cfg.api_key != "sk-outage-test"  # 加密落库，不落明文
    assert any("认证黑名单查询失败" in ev for _, ev in harness.auth_logger.events)


# ========== 2. 对照：Redis 正常 → 行为不回归 ==========

async def test_healthy_redis_no_regression(harness):
    """对照：Redis 正常时五路径 200 且检索缓存正常读写（第二轮 cached=True）。"""
    harness.redis.fail = False  # 对照窗口：恢复 Redis（默认 harness 处于停机态）
    async with harness.client() as client:
        # 空间列表 / 详情
        r = await client.get("/api/v1/spaces", headers=harness.headers())
        assert r.status_code == 200 and r.json()["total"] >= 1
        r = await client.get(f"/api/v1/spaces/{SPACE_ID}", headers=harness.headers())
        assert r.status_code == 200
        # 空间创建
        r = await client.post("/api/v1/spaces", json={
            "name": "对照空间", "visibility": 0,
            "config": {"embedding": {"model": "emb-x"}},
        }, headers=harness.headers())
        assert r.status_code == 200, r.text[:200]
        # 模型配置创建
        r = await client.post("/api/v1/user/model-configs", json={
            "model_type": "llm", "protocol": "openai", "model": "gpt-y",
            "base_url": "http://stub/v1", "api_key": "sk-healthy-test",
        }, headers=harness.headers())
        assert r.status_code == 200, r.text[:200]
        # 检索：第一轮 miss，第二轮命中缓存（cached=True，无检索调用）
        search_url = f"/api/v1/spaces/{SPACE_ID}/knowledge-bases/{KB_ID}/search"
        payload = {"query": "正常", "search_mode": "content_bm25",
                   "top_k": 5, "use_cache": True}
        r1 = await client.post(search_url, json=payload, headers=harness.headers())
        assert r1.status_code == 200 and r1.json()["cached"] is False
        r2 = await client.post(search_url, json=payload, headers=harness.headers())
        assert r2.status_code == 200, r2.text[:200]
        assert r2.json()["cached"] is True
    # 缓存键确实落库（写路径正常）
    assert any(k.startswith("search:") for k in harness.redis.store)
    # 正常路径无认证降级告警
    assert not any("认证黑名单查询失败" in ev for _, ev in harness.auth_logger.events)


# ========== 3. 服务层单点：认证依赖降级留痕（详细断言在 core 单测） ==========

async def test_outage_auth_warning_present(harness):
    """停机窗口内认证链 warning 恰好存在（fail-open 降级留痕，D-8 验收点）。"""
    harness.redis.fail = True
    async with harness.client() as client:
        r = await client.get("/api/v1/spaces", headers=harness.headers())
    assert r.status_code == 200
    warn_events = [ev for lv, ev in harness.auth_logger.events if lv == "warning"]
    assert any("认证黑名单查询失败，降级直查 DB 用户状态（fail-open）" in ev
               for ev in warn_events)
