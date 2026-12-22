"""VLM 页图预签名端点单元测试（DocumentQueryService.get_document_pages）。

覆盖：storage.pages 清单逐页换签并按页序返回、无清单/空文档返回空列表、
缺 object_name 或 page 的脏记录跳过、单页签名失败整批回退空列表（端点
语义：空 = 前端走 PDF 现场渲染分支）。

隔离约束（audit G-9）：页图签名同走 presigned_get_url → get_or_load(
"presign:*", TTL≈expires-600)，各用例共用桶名 novamind-dev 与相同页图对象
名（base_pages/page_000X.jpg）；全量跑中装配型测试把 ClientFactory 单例接
到真实 Redis 后，同文件首条用例写入的签名会被末尾 fail 用例命中（预埋脏值
实证 test_pages_presigned_in_page_order 断言失败）。故以 autouse 夹具把缓存
路由到用例级 fake_redis（每用例独立空存储）。
"""
from types import SimpleNamespace

import pytest
from novamind.features.knowledge_space.services.document_query_service import (
    DocumentQueryService,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _presign_cache_isolation(fake_redis):
    """把 presign 签名缓存路由到用例级 fake_redis，隔离真实 Redis。

    presign 键按 (bucket, object, expires) 命名且跨用例重复（base_pages/
    page_0001.jpg 在首条用例与 fail 用例中同名），TTL 长达 expires-600 秒；
    放行真实 Redis 时首条用例的成功签名会被末尾签名失败用例命中，产生同文
    件内的顺序依赖失败。夹具注入后签名缓存每用例独立，同时解除对真实 Redis
    的隐性依赖。
    """
    yield fake_redis


def _fake_minio():
    calls: list[str] = []

    async def get_file_url(bucket, object_name, expires=3600):
        calls.append(object_name)
        return f"https://signed/{bucket}/{object_name}"

    return SimpleNamespace(default_bucket="novamind-dev", get_file_url=get_file_url, calls=calls)


def _svc(minio_client):
    logger = SimpleNamespace(warning=lambda *a, **k: None)
    doc_repo = SimpleNamespace(
        get_by_id=_async_get_doc
    )
    service = object.__new__(DocumentQueryService)
    service.minio_client = minio_client
    service.doc_repo = doc_repo
    service.logger = logger
    return service


_DOC = SimpleNamespace(id=1)


async def _async_get_doc(document_id):
    return _DOC


class TestGetDocumentPages:
    @pytest.mark.asyncio
    async def test_pages_presigned_in_page_order(self):
        """storage.pages 逐页换签，按页号升序返回。"""
        client = _fake_minio()
        svc = _svc(client)
        # 乱序写入模拟 storage 实际形态
        svc.doc_repo = SimpleNamespace(
            get_by_id=_async_get_doc_with(
                SimpleNamespace(
                    id=1,
                    get_storage_info=lambda: {
                        "pages": [
                            {"page": 2, "object_name": "base_pages/page_0002.jpg"},
                            {"page": 1, "object_name": "base_pages/page_0001.jpg"},
                        ]
                    },
                )
            )
        )
        result = await DocumentQueryService.get_document_pages(svc, 1)
        assert result["total"] == 2
        assert [p["page"] for p in result["pages"]] == [1, 2]
        assert "page_0001.jpg" in result["pages"][0]["url"]
        assert client.calls[0].endswith("page_0001.jpg"), "排序后应先签第 1 页"

    @pytest.mark.asyncio
    async def test_no_pages_returns_empty(self):
        """非 VLM 文档（无 pages 清单）→ 空列表，前端据此走 PDF 渲染。"""
        svc = _svc(_fake_minio())
        svc.doc_repo = SimpleNamespace(
            get_by_id=_async_get_doc_with(
                SimpleNamespace(id=1, get_storage_info=lambda: {"minio_object_name": "a.pdf"})
            )
        )
        result = await DocumentQueryService.get_document_pages(svc, 1)
        assert result == {"pages": [], "total": 0}

    @pytest.mark.asyncio
    async def test_missing_document_returns_empty(self):
        """文档不存在 → 空列表不抛错。"""
        svc = _svc(_fake_minio())
        svc.doc_repo = SimpleNamespace(get_by_id=_async_get_doc_none)
        result = await DocumentQueryService.get_document_pages(svc, 999)
        assert result == {"pages": [], "total": 0}

    @pytest.mark.asyncio
    async def test_dirty_records_skipped(self):
        """缺 object_name 或 page 的脏记录跳过，合法记录照常。"""
        svc = _svc(_fake_minio())
        svc.doc_repo = SimpleNamespace(
            get_by_id=_async_get_doc_with(
                SimpleNamespace(
                    id=1,
                    get_storage_info=lambda: {
                        "pages": [
                            {"page": 1, "object_name": "base_pages/page_0001.jpg"},
                            {"object_name": "base_pages/page_0002.jpg"},
                            {"page": 3},
                        ]
                    },
                )
            )
        )
        result = await DocumentQueryService.get_document_pages(svc, 1)
        assert result["total"] == 1
        assert result["pages"][0]["page"] == 1

    @pytest.mark.asyncio
    async def test_presign_failure_returns_empty(self):
        """签名失败整批回退空列表（端点语义：空 = 前端走 PDF 渲染分支）。"""
        class _FailingMinio:
            default_bucket = "novamind-dev"

            async def get_file_url(self, bucket, object_name, expires=3600):
                raise RuntimeError("presign down")

        svc = _svc(_FailingMinio())
        svc.minio_client = _FailingMinio()
        svc.doc_repo = SimpleNamespace(
            get_by_id=_async_get_doc_with(
                SimpleNamespace(
                    id=1,
                    get_storage_info=lambda: {
                        "pages": [{"page": 1, "object_name": "base_pages/page_0001.jpg"}]
                    },
                )
            )
        )
        result = await DocumentQueryService.get_document_pages(svc, 1)
        assert result == {"pages": [], "total": 0}

    @pytest.mark.asyncio
    async def test_presign_cache_routed_to_case_local_store(self, fake_redis):
        """隔离护栏（audit G-9 回归）：presign 缓存读写必须落在用例级 fake store。

        正例：页图签名经生产路径（get_document_pages → presigned_get_url →
        get_or_load）按生产 TTL（expires - PRESIGN_CACHE_MARGIN）回填 fake
        store；反例：工厂单例口即 fake，任何绕过（直连真实 Redis 或前序用例
        残留）都在本用例断言处暴露。
        """
        from novamind.shared.storage.client_factory import ClientFactory
        from novamind.shared.storage.url_signing import PRESIGN_CACHE_MARGIN

        # 夹具注入后，生产代码取到的客户端就是本用例的 fake（隔离路由生效）
        assert ClientFactory._instances.get("redis") is fake_redis
        # 反例面：用例开始时不得有前序残留的 presign 键
        residual = [k for k in fake_redis.store if k.startswith("presign:")]
        assert residual == [], f"前序用例残留 presign 键，隔离失效: {residual}"

        svc = _svc(_fake_minio())
        svc.doc_repo = SimpleNamespace(
            get_by_id=_async_get_doc_with(
                SimpleNamespace(
                    id=1,
                    get_storage_info=lambda: {
                        "pages": [{"page": 1, "object_name": "guard_pages/guard.jpg"}]
                    },
                )
            )
        )
        result = await DocumentQueryService.get_document_pages(svc, 1)

        # 正例面：签名正确，且键按生产 TTL 写入 fake store（cache-aside 路径真实走到）
        assert result["pages"][0]["url"] == "https://signed/novamind-dev/guard_pages/guard.jpg"
        assert set(fake_redis.store) == {"presign:novamind-dev:guard_pages/guard.jpg:3600"}
        assert (
            fake_redis.ttls["presign:novamind-dev:guard_pages/guard.jpg:3600"]
            == 3600 - PRESIGN_CACHE_MARGIN
        )


def _async_get_doc_with(doc):
    async def _get(document_id):
        return doc
    return _get


async def _async_get_doc_none(document_id):
    return None
