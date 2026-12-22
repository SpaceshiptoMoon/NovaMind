"""检索结果帧图预签名单元测试（search_service._presign_frame_urls）。

覆盖：frame_paths → frame_urls 写回、非 video hit 不动、单条失败跳过、
上限截断、非 dict hit 容错。

隔离约束（audit G-9）：委托链终点 presigned_get_url 经 get_or_load("presign:*"，
TTL≈expires-600) 缓存签名，各用例共用桶名 novamind-dev 与相同对象名；全量跑
中装配型测试（test_asr_lease 等）把 ClientFactory 单例接到真实 Redis 后，本
文件用例会把假签名写进真实 Redis，也会吃到前序残留签名（实证：预埋脏值后
test_frame_urls_written_for_video_hit 断言失败）。故以 autouse 夹具把缓存
路由到用例级 fake_redis（每用例独立空存储）。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from novamind.features.knowledge_space.services import search_service as ss_module
from novamind.features.knowledge_space.services.search_service import SearchService

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _presign_cache_isolation(fake_redis):
    """把 presign 签名缓存路由到用例级 fake_redis，隔离真实 Redis。

    presign 键按 (bucket, object, expires) 命名且跨用例重复（a_frames/*、
    ok*.jpg、p_XX.jpg 与 test_document_frame_presign.py 共用对象名），TTL 长
    达 expires-600 秒；放行真实 Redis 时上一用例/上一轮写入的签名会被后续
    用例命中，产生顺序依赖的随机失败。夹具注入后签名缓存每用例独立，同时
    解除对真实 Redis 的隐性依赖。
    """
    yield fake_redis


def _fake_minio(fail_paths: set[str] | None = None):
    fail_paths = fail_paths or set()

    async def get_file_url(bucket, object_name, expires=3600):
        if object_name in fail_paths:
            raise RuntimeError("presign boom")
        return f"https://signed/{bucket}/{object_name}"

    return SimpleNamespace(default_bucket="novamind-dev", get_file_url=get_file_url)


def _make_service() -> SearchService:
    """最小构造（构造函数只建 repository，传 AsyncMock session 即可）。"""
    from unittest.mock import MagicMock

    return SearchService(session=MagicMock(), es_client=MagicMock())


@pytest.mark.asyncio
async def test_frame_urls_written_for_video_hit(monkeypatch):
    hit = {
        "chunk_id": "1_0",
        "content": "描述",
        "metadata": {"frame_paths": ["a_frames/frame_0001.jpg", "a_frames/frame_0002.jpg"]},
    }
    monkeypatch.setattr(ss_module, "get_minio_client", AsyncMock(return_value=_fake_minio()))
    await _make_service()._presign_frame_urls([hit])
    assert hit["metadata"]["frame_urls"] == [
        "https://signed/novamind-dev/a_frames/frame_0001.jpg",
        "https://signed/novamind-dev/a_frames/frame_0002.jpg",
    ]


@pytest.mark.asyncio
async def test_text_hit_untouched(monkeypatch):
    hit = {"chunk_id": "1_1", "metadata": {"parser": "deepdoc"}}
    monkeypatch.setattr(ss_module, "get_minio_client", AsyncMock(return_value=_fake_minio()))
    await _make_service()._presign_frame_urls([hit])
    assert "frame_urls" not in hit["metadata"]


@pytest.mark.asyncio
async def test_failed_frame_skipped_others_kept(monkeypatch):
    hit = {
        "metadata": {"frame_paths": ["ok1.jpg", "boom.jpg", "ok2.jpg"]},
    }
    monkeypatch.setattr(
        ss_module, "get_minio_client", AsyncMock(return_value=_fake_minio(fail_paths={"boom.jpg"}))
    )
    await _make_service()._presign_frame_urls([hit])
    assert hit["metadata"]["frame_urls"] == [
        "https://signed/novamind-dev/ok1.jpg",
        "https://signed/novamind-dev/ok2.jpg",
    ]


@pytest.mark.asyncio
async def test_capped_at_max(monkeypatch):
    hit = {"metadata": {"frame_paths": [f"p_{i:02d}.jpg" for i in range(15)]}}
    monkeypatch.setattr(ss_module, "get_minio_client", AsyncMock(return_value=_fake_minio()))
    await _make_service()._presign_frame_urls([hit])
    assert len(hit["metadata"]["frame_urls"]) == SearchService._MAX_FRAME_URLS


@pytest.mark.asyncio
async def test_non_dict_and_bad_metadata_tolerated(monkeypatch):
    monkeypatch.setattr(ss_module, "get_minio_client", AsyncMock(return_value=_fake_minio()))
    # 不应抛异常：非 dict hit、metadata 非 dict 都跳过
    await _make_service()._presign_frame_urls(["oops", {"metadata": "not-a-dict"}, 42])


@pytest.mark.asyncio
async def test_presign_cache_routed_to_case_local_store(fake_redis, monkeypatch):
    """隔离护栏（audit G-9 回归）：presign 缓存读写必须落在用例级 fake store。

    正例：经检索侧完整委托链（_presign_frame_urls → presign_frame_urls →
    presigned_get_url → get_or_load）签名后按生产 TTL（expires -
    PRESIGN_CACHE_MARGIN）回填 fake store；反例：工厂单例口即 fake，任何
    绕过（直连真实 Redis 或前序用例残留）都在本用例断言处暴露。
    """
    from novamind.shared.storage.client_factory import ClientFactory
    from novamind.shared.storage.url_signing import PRESIGN_CACHE_MARGIN

    # 夹具注入后，生产代码取到的客户端就是本用例的 fake（隔离路由生效）
    assert ClientFactory._instances.get("redis") is fake_redis
    # 反例面：用例开始时不得有前序残留的 presign 键
    residual = [k for k in fake_redis.store if k.startswith("presign:")]
    assert residual == [], f"前序用例残留 presign 键，隔离失效: {residual}"

    hit = {"metadata": {"frame_paths": ["guard.jpg"]}}
    monkeypatch.setattr(ss_module, "get_minio_client", AsyncMock(return_value=_fake_minio()))
    await _make_service()._presign_frame_urls([hit])

    # 正例面：签名正确，且键按生产 TTL 写入 fake store（cache-aside 路径真实走到）
    assert hit["metadata"]["frame_urls"] == ["https://signed/novamind-dev/guard.jpg"]
    assert set(fake_redis.store) == {"presign:novamind-dev:guard.jpg:3600"}
    assert (
        fake_redis.ttls["presign:novamind-dev:guard.jpg:3600"] == 3600 - PRESIGN_CACHE_MARGIN
    )
