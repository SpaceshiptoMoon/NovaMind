"""
Elasticsearch 客户端封装

提供统一的向量存储和全文检索功能
每个知识空间使用独立的索引
"""

import asyncio
import re
from typing import Any

from elasticsearch import AsyncElasticsearch, NotFoundError
from elasticsearch import ConnectionError as ESConnectionError
from novamind.shared.logging import get_logger
from novamind.shared.storage.index_schema import DefaultIndexSchema, IndexSchema

logger = get_logger(__name__)

# 最大搜索结果限制（防止资源耗尽）
MAX_SEARCH_RESULTS = 100

# Elasticsearch 查询特殊字符（需要转义）
ES_SPECIAL_CHARS = re.compile(r'[+\-=&|><!(){}[\]^"~*?:\\/]')

# 进程内已知存在的索引名（ensure_index_exists 探测缓存）。
# 多 worker 各自维护，最坏各自多一次冗余探测；写入遇 index_not_found 时移除。
_known_indexes: set[str] = set()


class ElasticsearchClient:
    """
    Elasticsearch 客户端

    每个知识空间使用独立的索引
    """

    def __init__(
        self,
        hosts: list[str],
        username: str | None = None,
        password: str | None = None,
        use_ssl: bool = False,
        verify_certs: bool = True,
        ca_certs: str | None = None,
        default_embedding_dim: int = 1024,
        default_analyzer: str = "standard",
        knn_min_similarity: float | None = None,
        bm25_min_should_match: str | None = None,
        index_schema: IndexSchema | None = None,
    ):
        """归一 host 协议（按 use_ssl 强制 http/https 前缀一致）并构建带超时与重试的 AsyncElasticsearch 客户端。"""
        self.verify_certs = verify_certs
        self.ca_certs = ca_certs
        self.default_embedding_dim = default_embedding_dim
        self.default_analyzer = default_analyzer
        # CJK 单字噪声地板旋钮（None=不过滤，语义见 ElasticsearchConfig 注释）
        self.knn_min_similarity = knn_min_similarity
        self.bm25_min_should_match = bm25_min_should_match
        # 索引命名/mapping/字段名经 schema 注入；默认实现逐字复刻旧版行为
        self._schema: IndexSchema = index_schema or DefaultIndexSchema()

        if use_ssl:
            resolved_hosts = [
                h.replace("http://", "https://") if h.startswith("http://") else h
                for h in hosts
            ]
        else:
            resolved_hosts = [
                h.replace("https://", "http://") if h.startswith("https://") else h
                for h in hosts
            ]
        self.hosts = resolved_hosts

        es_kwargs = dict(
            verify_certs=verify_certs,
            ca_certs=ca_certs,
            request_timeout=30,
            max_retries=3,
            retry_on_timeout=True,
        )
        if username and password:
            self.es_client = AsyncElasticsearch(
                hosts=resolved_hosts,
                basic_auth=(username, password),
                **es_kwargs,
            )
        else:
            self.es_client = AsyncElasticsearch(
                hosts=resolved_hosts,
                **es_kwargs,
            )

        logger.info("Elasticsearch 客户端初始化成功", hosts=hosts)

    # ========== 健康检查 ==========

    async def ping(self) -> bool:
        """探活集群连通性；异常记 error 并返回 False（不抛）。"""
        try:
            return await self.es_client.ping()
        except Exception as e:
            logger.error("Elasticsearch 连接检查失败", error=str(e))
            return False

    async def close(self) -> None:
        """关闭底层 ES 连接（应用关闭期调用）。"""
        await self.es_client.close()
        logger.info("Elasticsearch 客户端已关闭")

    # ========== 索引管理 ==========

    def generate_index_name(self, space_id: int) -> str:
        """生成空间索引名称（经 schema）。

        Args:
            space_id: 空间 ID。

        Returns:
            索引名字符串（默认 schema 为 space_{space_id}）。
        """
        return self._schema.index_name(space_id)

    async def index_exists(self, space_id: int) -> bool:
        """探测空间索引是否已创建。

        Args:
            space_id: 空间 ID。

        Returns:
            索引存在返回 True；探测异常记 error 并返回 False。
        """
        index_name = self.generate_index_name(space_id)
        try:
            return bool(await self.es_client.indices.exists(index=index_name))
        except Exception as e:
            logger.error("检查索引失败", index=index_name, error=str(e))
            return False

    async def create_index(
        self,
        space_id: int,
        embedding_dim: int | None = None,
        analyzer: str | None = None,
    ) -> bool:
        """创建空间索引（幂等：索引已存在时直接返回成功）。

        Args:
            space_id: 空间 ID。
            embedding_dim: 向量维度；None 用客户端默认维度。
            analyzer: 检索分词器（如 ik_max_word）；None 用客户端默认。

        Returns:
            创建成功或已存在返回 True。

        Raises:
            Exception: 创建失败且非已存在类错误时原样抛出。
        """
        index_name = self.generate_index_name(space_id)
        dim = embedding_dim or self.default_embedding_dim
        _analyzer = analyzer or self.default_analyzer

        # mapping/settings 经 schema 构造（逐字复刻旧版 properties）
        body = self._schema.build_create_body(dim, _analyzer)

        try:
            await self.es_client.indices.create(
                index=index_name,
                settings=body["settings"],
                mappings=body["mappings"],
            )
            logger.info("创建索引成功", index=index_name, embedding_dim=dim)
            return True
        except Exception as e:
            error_str = str(e)
            if "resource_already_exists_exception" in error_str:
                logger.info("索引已存在，跳过创建", index=index_name)
                return True
            logger.error("创建索引失败", index=index_name, error=error_str)
            raise

    async def ensure_index_exists(
        self, space_id: int, embedding_dim: int | None = None
    ) -> str:
        """确保索引存在（不存在则按给定维度创建），进程内缓存已知索引。

        wiki 逐页/解析逐 chunk 写入时每次探测 ``indices.exists`` 是纯冗余往返；
        进程内 set 缓存已知存在的索引。索引被外部删除时的失效方向：本进程
        ``delete_index`` 会移出缓存；进程外删除则靠写入报错（index_not_found）
        移出缓存重探——缓存错了最多多一次探测，不会写错数据。

        Args:
            space_id: 空间 ID。
            embedding_dim: 向量维度；None 用客户端默认维度。

        Returns:
            索引名字符串。
        """
        index_name = self.generate_index_name(space_id)
        if index_name in _known_indexes:
            return index_name
        if not await self.index_exists(space_id):
            await self.create_index(space_id, embedding_dim)
        _known_indexes.add(index_name)
        return index_name

    async def delete_index(self, space_id: int) -> bool:
        """整索引删除（危险操作：空间内全部分块一并消失）。

        Args:
            space_id: 空间 ID。

        Returns:
            删除成功或索引本不存在返回 True；其他失败返回 False。
        """
        index_name = self.generate_index_name(space_id)
        _known_indexes.discard(index_name)
        try:
            await self.es_client.indices.delete(index=index_name)
            logger.info("删除索引成功", index=index_name)
            return True
        except Exception as e:
            error_str = str(e)
            if "index_not_found_exception" in error_str:
                logger.info("索引不存在，跳过删除", index=index_name)
                return True
            logger.error("删除索引失败", index=index_name, error=error_str)
            return False

    async def delete_kb_chunks(self, space_id: int, kb_id: int) -> int:
        """删除空间索引中指定知识库的所有文档。

        Args:
            space_id: 空间 ID。
            kb_id: 知识库 ID。

        Returns:
            实际删除的分块数（异常降级返回 0）。
        """
        index_name = self.generate_index_name(space_id)
        try:
            result = await self.es_client.delete_by_query(
                index=index_name,
                body={"query": {"term": {self._schema.field_names.kb_id: kb_id}}},
            )
            deleted = result.get("deleted", 0)
            logger.info("删除知识库文档成功", index=index_name, kb_id=kb_id, deleted=deleted)
            return deleted
        except Exception as e:
            logger.error("删除知识库文档失败", index=index_name, kb_id=kb_id, error=str(e))
            return 0

    # ========== 文档操作 ==========

    async def index_chunk(self, space_id: int, chunk_data: dict[str, Any]) -> bool:
        """索引单个分块（按 chunk_id 作为文档 _id 写入）。

        Args:
            space_id: 空间 ID。
            chunk_data: 分块数据 dict，须含 chunk_id 键；embedding_dim 键可选用于建索引。

        Returns:
            写入成功返回 True；失败记 error 返回 False。
        """
        index_name = await self.ensure_index_exists(
            space_id, embedding_dim=chunk_data.get("embedding_dim")
        )
        try:
            await self.es_client.index(
                index=index_name, id=chunk_data["chunk_id"], document=chunk_data
            )
            return True
        except Exception as e:
            # 索引可能已被外部删除：移出缓存让下次写入重新探测重建
            if "index_not_found_exception" in str(e):
                _known_indexes.discard(index_name)
            logger.error("索引分块失败", chunk_id=chunk_data.get("chunk_id"), error=str(e))
            return False

    async def bulk_index_chunks(
        self,
        space_id: int,
        chunks: list[dict[str, Any]],
        embedding_dim: int | None = None,
        batch_size: int = 250,
    ) -> int:
        """批量索引分块（分批 bulk 写入，逐条统计成败）。

        Args:
            space_id: 空间 ID。
            chunks: 分块 dict 列表，每项须含 chunk_id 键。
            embedding_dim: 向量维度；必须显式传入（不兜底、不从向量长度推断），缺失即抛错。
            batch_size: 每批 bulk 的 chunk 数（每 chunk 2 条 action，含 1024 维向量
                时单请求体可达数百 KB~MB 级；分批防逼近 http.max_content_length
                且把失败重试粒度从整文档缩到单批）。

        Returns:
            成功写入的分块数（整体异常降级返回 0）。

        Raises:
            RuntimeError: embedding_dim 为 None（维度缺失会让索引维度不可追踪）。
        """
        if not chunks:
            return 0

        # embedding_dim 必须由调用方显式传入（来源于 space.embedding_config["dimension"]，
        # 由 space_service 从模型 extra_config.dimension 回填）。不做任何兜底——既不
        # 静默降级 default_embedding_dim(1024)，也不从向量长度推断。兜底会让索引维度
        # 不可追踪，且与真实向量维度不符时 bulk 全部失败。维度缺失即显式抛错，要求
        # 在模型配置中补齐 dimension 或重新保存空间配置触发自动回填。
        if embedding_dim is None:
            raise RuntimeError(
                "无法确定 embedding 维度：space.embedding_config[\"dimension\"] 未配置，"
                "请在模型配置中补齐该模型的 dimension，或重新保存空间配置以触发自动回填"
            )

        index_name = await self.ensure_index_exists(
            space_id, embedding_dim=embedding_dim
        )
        effective_batch = max(1, int(batch_size))
        success_total = 0
        try:
            for start in range(0, len(chunks), effective_batch):
                batch = chunks[start : start + effective_batch]
                actions = []
                for chunk in batch:
                    actions.append({"index": {"_index": index_name, "_id": chunk["chunk_id"]}})
                    actions.append(chunk)

                result = await self.es_client.bulk(operations=actions)
                batch_success = len(
                    [
                        r
                        for r in result.get("items", [])
                        if r.get("index", {}).get("status") in (200, 201)
                    ]
                )
                success_total += batch_success
                errors = [
                    r for r in result.get("items", [])
                    if r.get("index", {}).get("status") not in (200, 201)
                ]
                if errors:
                    logger.error(
                        "批量索引部分失败",
                        index=index_name,
                        batch=f"{start // effective_batch + 1}/"
                        f"{(len(chunks) + effective_batch - 1) // effective_batch}",
                        success=batch_success,
                        failed=len(errors),
                        first_error=errors[0] if errors else None,
                    )
            if success_total == len(chunks):
                logger.info("批量索引分块成功", index=index_name, count=success_total)
            return success_total
        except Exception as e:
            logger.error("批量索引分块失败", index=index_name, error=str(e))
            return success_total

    async def get_chunk(self, space_id: int, chunk_id: str) -> dict[str, Any] | None:
        """按 chunk_id 读取分块原文；不存在或异常均返回 None。

        Args:
            space_id: 空间 ID。
            chunk_id: 分块 ID（即 ES 文档 _id）。

        Returns:
            分块 _source dict；未找到或读取失败返回 None。
        """
        index_name = self.generate_index_name(space_id)
        try:
            result = await self.es_client.get(index=index_name, id=chunk_id)
            if result.get("found"):
                return result["_source"]
            return None
        except Exception as e:
            logger.error("获取分块失败", chunk_id=chunk_id, error=str(e))
            return None

    async def delete_chunk(self, space_id: int, chunk_id: str) -> bool:
        """按 chunk_id 删除单个分块（异常降级返回 False）。

        Args:
            space_id: 空间 ID。
            chunk_id: 分块 ID（即 ES 文档 _id）。

        Returns:
            删除成功返回 True。
        """
        index_name = self.generate_index_name(space_id)
        try:
            await self.es_client.delete(index=index_name, id=chunk_id)
            return True
        except Exception as e:
            logger.error("删除分块失败", chunk_id=chunk_id, error=str(e))
            return False

    async def delete_document_chunks(self, space_id: int, document_id: int) -> int:
        """delete_by_query 清空文档全部分块，返回实际删除数。

        两态语义（审计 N-07）：索引不存在按"无可清理"降级返回 0；其余失败
        原样抛出——索引前清理/重处理前清理的"必须中止"守卫依赖真实异常，
        折叠成 0 会让守卫成死代码（残留旧 chunk 进检索的错误结果方向）。

        Args:
            space_id: 空间 ID。
            document_id: 文档 ID。

        Returns:
            实际删除的分块数；索引不存在（能力缺失方向）返回 0。

        Raises:
            Exception: delete_by_query 真实失败或响应报告部分失败时原样抛出。
        """
        index_name = self.generate_index_name(space_id)
        try:
            result = await self.es_client.delete_by_query(
                index=index_name, body={"query": {"term": {self._schema.field_names.document_id: document_id}}}
            )
        except NotFoundError:
            # ES 9.x NotFoundError 已不是 TransportError 子类，单独降级；
            # 能力缺失（索引尚未建）≠ 真失败
            logger.info("删除文档分块：索引不存在，按无可清理处理", document_id=document_id)
            return 0
        except Exception as e:
            logger.error("删除文档分块失败", document_id=document_id, error=str(e))
            raise
        # delete_by_query 的部分失败（conflicts 等）经响应内 failures 报告而非
        # 异常——不检查会折叠成"全删干净"的假成功
        if result.get("failures"):
            raise RuntimeError(f"delete_by_query 部分失败: {result['failures'][:3]}")
        return result.get("deleted", 0)

    async def chunk_exists(self, space_id: int, chunk_id: str) -> bool:
        """检查指定 chunk 是否存在于空间索引中（测评归因的索引存在性探测）。

        两态语义（审计 N-13）：确认不存在（索引尚未建或 count=0）降级返回
        False；其余查询失败原样抛出——归因层依赖三态（在/不在/探测失败），
        折叠成 False 会把 ES 故障误判成高置信度错误结论。

        Args:
            space_id: 空间 ID（决定目标索引 space_{space_id}）。
            chunk_id: 分块 ID（索引 _id，同时也是 keyword 字段）。

        Returns:
            存在返回 True；确认不存在（含索引尚未建）返回 False。

        Raises:
            Exception: ES 查询真实失败时原样抛出。
        """
        index_name = self.generate_index_name(space_id)
        try:
            result = await self.es_client.count(
                index=index_name,
                query={"term": {self._schema.field_names.chunk_id: chunk_id}},
            )
        except NotFoundError:
            logger.info("检查 chunk 存在性：索引不存在，按不在索引处理", chunk_id=chunk_id)
            return False
        return int(result.get("count", 0)) > 0

    async def count_document_chunks(self, space_id: int, document_id: int) -> int:
        """按 document_id 统计索引内分块数（归因探测专用）。

        与 ``get_document_chunks``（分页读原文，降级型消费方）不同：本探针
        供评测归因判定"解析产物是否进索引"，查询失败必须抛出而非折叠成
        0——三态（有/无/探测失败）由归因层区分，折叠会产生高置信度错误结论。

        Args:
            space_id: 空间 ID。
            document_id: 文档 ID。

        Returns:
            索引内该文档分块数；索引尚未建返回 0。

        Raises:
            Exception: ES 查询真实失败时原样抛出。
        """
        index_name = self.generate_index_name(space_id)
        try:
            result = await self.es_client.count(
                index=index_name,
                query={"term": {self._schema.field_names.document_id: document_id}},
            )
        except NotFoundError:
            logger.info("统计文档分块：索引不存在，按不在索引处理", document_id=document_id)
            return 0
        return int(result.get("count", 0))

    async def get_children_chunks(
        self, space_id: int, anchor_chunk_id: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        """按章节锚点指针拉取关联的特殊对象块（hierarchical 检索期扩展）。

        Args:
            space_id: 空间 ID（决定目标索引）。
            anchor_chunk_id: 章节锚点块的 chunk_id（metadata.section_anchor_chunk_id 值）。
            limit: 返回上限（防御历史脏指针触发全索引扫描；单章节特殊对象
                正常远小于此）。

        Returns:
            关联块列表（chunk_index 升序即阅读序）；无关联或查询失败（降级）
            返回空列表。
        """
        index_name = self.generate_index_name(space_id)
        try:
            result = await self.es_client.search(
                index=index_name,
                query={"term": {"metadata.section_anchor_chunk_id": anchor_chunk_id}},
                size=limit,
                sort=[{self._schema.field_names.chunk_index: {"order": "asc"}}],
            )
            return [
                {"chunk_id": hit["_id"], **hit["_source"]}
                for hit in result.get("hits", {}).get("hits", [])
            ]
        except Exception as e:
            logger.error(
                "拉取章节关联块失败", anchor_chunk_id=anchor_chunk_id, error=str(e)
            )
            return []

    async def get_document_chunks(
        self, space_id: int, document_id: int, skip: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        """获取文档的分块（分页），返回 ``{"items": [...], "total": int}``。

        ``total`` 来自 ES ``track_total_hits``，用于前端分页控件；不再返回全量分块。
        """
        index_name = self.generate_index_name(space_id)
        try:
            result = await self.es_client.search(
                index=index_name,
                # ES 9.2+ 默认 exclude_source_vectors，向量不随 _source 返回——
                # 用命名子句打标（minimum_should_match=0 不影响召回与排序），
                # 由 matched_queries 判定是否已向量化，版本无关。
                query={
                    "bool": {
                        "filter": [
                            {"term": {self._schema.field_names.document_id: document_id}}
                        ],
                        "should": [
                            {
                                "exists": {
                                    "field": self._schema.field_names.embedding,
                                    "_name": "has_vec",
                                }
                            }
                        ],
                        "minimum_should_match": 0,
                    }
                },
                from_=skip,
                size=limit,
                sort=[{self._schema.field_names.chunk_index: {"order": "asc"}}],
                track_total_hits=True,
            )
            hits = result.get("hits", {})
            total_obj = hits.get("total", 0)
            if isinstance(total_obj, dict):
                total_value = int(total_obj.get("value", 0))
            else:
                total_value = int(total_obj or 0)
            items = [
                {
                    "chunk_id": hit["_id"],
                    "score": hit["_score"],
                    # 该键先于 _source 展开：9.2+ 打标结果优先，_source 若含 embedding
                    # （8.x）也只是附带透传，不再作为判定依据。
                    "has_embedding": "has_vec" in hit.get("matched_queries", []),
                    **hit["_source"],
                }
                for hit in hits.get("hits", [])
            ]
            return {"items": items, "total": total_value}
        except Exception as e:
            logger.error("获取文档分块失败", document_id=document_id, error=str(e))
            return {"items": [], "total": 0}

    # ========== 搜索辅助 ==========

    def _build_kb_filter(
        self, kb_id: int | None = None, doc_tags: list[str] | None = None,
    ) -> list[dict]:
        """构建知识库过滤条件 + 文档生命周期排除式过滤（kb-ops B1）。

        Args:
            kb_id: 知识库过滤；None 不过滤。
            doc_tags: 用户标签过滤（terms，命中任一即保留）；None/空 不过滤。
                chunk 上的 metadata.doc_tags 由解析尾段从 documents.tags 冗余、
                手动改标经 update_by_query 即时同步（写入时打标原则）。


        排除式而非白名单式（must lifecycle_status=active）：存量 chunk 无该字段，
        must_not terms 对 missing 字段不命中 → 自动视为可召回，零回填；
        白名单式会把全部存量 chunk 一刀切出检索（误杀）。

        另排除父块（metadata.chunk_role=parent，parent_child 产物）：父块无
        embedding 不参与向量召回，但 BM25/全文模式会命中其全文——而父块的
        定位是检索期回带容器，直接召回来带语义重复（子块已在索引里）。同样
        排除式：missing 字段不命中 → 存量 chunk 零影响。
        """
        filters: list[dict] = []
        if kb_id is not None:
            filters.append({"term": {self._schema.field_names.kb_id: kb_id}})
        filters.append({
            "bool": {
                "must_not": [
                    {"terms": {"lifecycle_status": ["superseded", "archived"]}},
                    {"term": {"metadata.chunk_role": "parent"}},
                ]
            }
        })
        if doc_tags:
            # .keyword 子字段：标签字段在存量索引被 dynamic 映射固定为 text（中文
            # 被标准分词切成单字 token），terms 精确匹配必须走子字段；新索引显式
            # 声明同形态（见 index_schema），两态统一。
            filters.append({"terms": {"metadata.doc_tags.keyword": doc_tags}})
        return filters

    # ========== 搜索功能 ==========

    async def vector_search(
        self, space_id: int, query_vector: list[float], top_k: int = 5,
        kb_id: int | None = None,
        doc_tags: list[str] | None = None,
        field: str | None = None,
        chunk_type_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        """向量相似度搜索（统一入口，支持 embedding 字段）。

        Args:
            space_id: 空间 ID。
            query_vector: 查询向量。
            top_k: 返回条数上限（自动截断到 MAX_SEARCH_RESULTS）。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。
            field: 向量字段名；None 用 schema 默认 embedding 字段。
            chunk_type_filter: 分块类型过滤（如 wiki_page）；None 表示不过滤。

        Returns:
            结果列表，每项含 chunk_id、score、source（分块原文 dict）；失败返回空表。

        Raises:
            elasticsearch.ConnectionError: ES 连接类基础设施异常原样抛出（不静默吞）。
        """
        top_k = min(top_k, MAX_SEARCH_RESULTS)
        index_name = self.generate_index_name(space_id)
        # 字段名经 schema 解析；默认 embedding 字段
        field = field or self._schema.field_names.embedding
        filters = self._build_kb_filter(kb_id, doc_tags=doc_tags)
        if chunk_type_filter:
            filters.append({"term": {self._schema.field_names.chunk_type: chunk_type_filter}})

        try:
            knn_query = {
                "field": field,
                "query_vector": query_vector,
                "k": top_k,
                "num_candidates": top_k * 3,
            }
            # 绝对相似度地板：kNN 对任意 query 恒返回 k 近邻，不设地板时
            # 零相关 query 也会有结果（噪声进入 RRF 融合）
            if self.knn_min_similarity is not None:
                knn_query["similarity"] = self.knn_min_similarity
            if filters:
                knn_query["filter"] = {"bool": {"filter": filters}}

            result = await self.es_client.search(
                index=index_name,
                size=top_k,
                knn=knn_query,
            )
            return [
                {
                    "chunk_id": hit["_id"],
                    "score": hit["_score"],
                    "source": hit["_source"],
                }
                for hit in result.get("hits", {}).get("hits", [])
            ]
        except NotFoundError:
            return []
        except ESConnectionError as e:
            logger.error("ES 搜索异常（基础设施问题）", index=index_name, error=str(e))
            raise
        except Exception as e:
            logger.warning("向量搜索失败", index=index_name, error=str(e))
            return []

    @staticmethod
    def _escape_query(query: str) -> str:
        """转义查询串中的 ES 保留字符，防特殊字符破坏 query_string 语法。"""
        if not query:
            return ""
        return ES_SPECIAL_CHARS.sub(r"\\\g<0>", query)

    async def _execute_search(
        self, index_name: str, body: dict, log_label: str, top_k: int = 10,
    ) -> list[dict[str, Any]]:
        """通用搜索执行：查询 ES → 结果解析 → 异常处理"""
        try:
            result = await self.es_client.search(index=index_name, size=top_k, **body)
            return [
                {"chunk_id": hit["_id"], "score": hit["_score"], "source": hit["_source"]}
                for hit in result.get("hits", {}).get("hits", [])
            ]
        except NotFoundError:
            return []
        except ESConnectionError as e:
            logger.error("ES 搜索异常（基础设施问题）", index=index_name, error=str(e))
            raise
        except Exception as e:
            logger.warning("%s失败", log_label, index=index_name, error=str(e))
            return []

    async def text_search(
        self, space_id: int, query: str, top_k: int = 5,
        kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """全文搜索（match 查询 content 字段，保留字符已转义）。

        Args:
            space_id: 空间 ID。
            query: 查询文本。
            top_k: 返回条数上限（自动截断到 MAX_SEARCH_RESULTS）。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            结果列表，每项含 chunk_id、score、source；失败返回空表。
        """
        top_k = min(top_k, MAX_SEARCH_RESULTS)
        index_name = self.generate_index_name(space_id)
        filters = self._build_kb_filter(kb_id, doc_tags=doc_tags)
        safe_query = self._escape_query(query)

        match_clause: dict[str, Any] = {"query": safe_query}
        # minimum_should_match：滤 BM25 OR 语义的单字噪声命中（None=ES 默认 1）
        if self.bm25_min_should_match:
            match_clause["minimum_should_match"] = self.bm25_min_should_match
        search_query = {"match": {self._schema.field_names.content: match_clause}}
        body = {"query": {"bool": {"must": [search_query], "filter": filters}}} if filters else {"query": search_query}
        return await self._execute_search(index_name, body, "全文搜索", top_k)

    async def hybrid_search(
        self,
        space_id: int,
        query: str,
        query_vector: list[float],
        top_k: int = 5,
        vector_weight: float = 0.7,
        text_weight: float = 0.3,
        rrf_k: int = 60,
        kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """混合搜索（向量 + 全文），使用加权 RRF 融合。

        Args:
            space_id: 空间 ID。
            query: 查询文本。
            query_vector: 查询向量。
            top_k: 融合后返回条数上限。
            vector_weight: 向量路权重。
            text_weight: 全文路权重。
            rrf_k: RRF 平滑常数（默认 60）。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            融合排序后的结果列表，每项含 chunk_id、score、source、hit_sources。
        """
        top_k = min(top_k, MAX_SEARCH_RESULTS)

        vector_results, text_results = await asyncio.gather(
            self.vector_search(space_id, query_vector, top_k * 2, kb_id=kb_id, doc_tags=doc_tags),
            self.text_search(space_id, query, top_k * 2, kb_id=kb_id, doc_tags=doc_tags),
        )

        return self.rrf_fuse(
            [vector_results, text_results],
            weights=[vector_weight, text_weight],
            k=rrf_k,
            top_k=top_k,
        )

    # ========== RRF 融合算法 ==========

    def rrf_fuse(
        self,
        result_sets: list[list[dict[str, Any]]],
        weights: list[float] | None = None,
        k: int = 60,
        top_k: int = 10,
    ) -> list[dict[str, Any]]:
        """加权 RRF 融合去重（score = sum(weight / (k + rank))）。

        Args:
            result_sets: 多路结果列表，每路为含 chunk_id/source 的 dict 列表。
            weights: 与各路一一对应的权重；None 或缺位按 1.0。
            k: RRF 平滑常数（排名越靠前贡献越大）。
            top_k: 融合后保留条数。

        Returns:
            按融合分降序的结果列表，每项含 chunk_id、score、source、hit_sources。
        """
        chunk_scores: dict[str, float] = {}
        chunk_data: dict[str, dict] = {}
        chunk_hit_sources: dict[str, list[str]] = {}

        for set_idx, results in enumerate(result_sets):
            if not results:
                continue
            source_name = f"search_{set_idx}"
            w = weights[set_idx] if weights and set_idx < len(weights) else 1.0
            for rank, item in enumerate(results, start=1):
                chunk_id = item.get("chunk_id")
                if not chunk_id:
                    continue

                if chunk_id not in chunk_scores:
                    chunk_scores[chunk_id] = 0.0
                    chunk_data[chunk_id] = item.get("source", item)
                    chunk_hit_sources[chunk_id] = []

                chunk_scores[chunk_id] += w / (k + rank)
                if source_name not in chunk_hit_sources[chunk_id]:
                    chunk_hit_sources[chunk_id].append(source_name)

        sorted_results = sorted(chunk_scores.items(), key=lambda x: x[1], reverse=True)[
            :top_k
        ]

        return [
            {
                "chunk_id": chunk_id,
                "score": round(score, 4),
                "source": chunk_data[chunk_id],
                "hit_sources": chunk_hit_sources[chunk_id],
            }
            for chunk_id, score in sorted_results
        ]

    # ========== 多模式检索方法 ==========

    async def content_bm25_search(
        self, space_id: int, query: str, top_k: int = 10,
        kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """内容 BM25 检索（text_search 的语义别名）。

        Args:
            space_id: 空间 ID。
            query: 查询文本。
            top_k: 返回条数上限。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            结果列表，每项含 chunk_id、score、source。
        """
        return await self.text_search(space_id, query, top_k, kb_id=kb_id, doc_tags=doc_tags)

    async def content_vector_search(
        self, space_id: int, query_vector: list[float], top_k: int = 10,
        kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """内容向量检索（vector_search 的语义别名）。

        Args:
            space_id: 空间 ID。
            query_vector: 查询向量。
            top_k: 返回条数上限。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            结果列表，每项含 chunk_id、score、source。
        """
        return await self.vector_search(space_id, query_vector, top_k, kb_id=kb_id, doc_tags=doc_tags)

    async def content_hybrid_search(
        self, space_id: int, query: str, query_vector: list[float],
        top_k: int = 10, vector_weight: float = 0.7, bm25_weight: float = 0.3,
        rrf_k: int = 60, kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """内容混合检索（BM25 + 向量，RRF 融合）。

        Args:
            space_id: 空间 ID。
            query: 查询文本。
            query_vector: 查询向量。
            top_k: 融合后返回条数上限。
            vector_weight: 向量路权重。
            bm25_weight: BM25 路权重。
            rrf_k: RRF 平滑常数。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            融合排序后的结果列表，每项含 chunk_id、score、source、hit_sources。
        """
        return await self.hybrid_search(
            space_id, query, query_vector, top_k, vector_weight, bm25_weight, rrf_k, kb_id=kb_id, doc_tags=doc_tags
        )

    async def question_bm25_search(
        self, space_id: int, query: str, top_k: int = 10,
        kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """问题 BM25 检索（match 查询 questions 字段）。

        Args:
            space_id: 空间 ID。
            query: 查询文本。
            top_k: 返回条数上限。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            结果列表，每项含 chunk_id、score、source。
        """
        top_k = min(top_k, MAX_SEARCH_RESULTS)
        index_name = self.generate_index_name(space_id)
        safe_query = self._escape_query(query)
        filters = self._build_kb_filter(kb_id, doc_tags=doc_tags)

        match_query = {"match": {self._schema.field_names.questions: safe_query}}
        body = {"query": {"bool": {"must": [match_query], "filter": filters}}} if filters else {"query": match_query}
        return await self._execute_search(index_name, body, "问题 BM25 检索", top_k)

    async def question_vector_search(
        self, space_id: int, query_vector: list[float], top_k: int = 10,
        kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """问题向量检索（nested 路径下 vector 子字段的 knn 查询）。

        Args:
            space_id: 空间 ID。
            query_vector: 查询向量。
            top_k: 返回条数上限。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            结果列表，每项含 chunk_id、score、source。
        """
        top_k = min(top_k, MAX_SEARCH_RESULTS)
        index_name = self.generate_index_name(space_id)
        filters = self._build_kb_filter(kb_id, doc_tags=doc_tags)
        fn = self._schema.field_names
        nested_path = fn.question_embeddings
        nested_field = f"{fn.question_embeddings}.{fn.question_embeddings_vector}"

        nested_query = {
            "nested": {
                "path": nested_path,
                "query": {
                    "knn": {
                        "field": nested_field,
                        "query_vector": query_vector,
                        "k": top_k,
                        "num_candidates": top_k * 3,
                    }
                },
                "score_mode": "max",
            }
        }
        body = {"query": {"bool": {"must": [nested_query], "filter": filters}}} if filters else {"query": nested_query}
        return await self._execute_search(index_name, body, "问题向量检索", top_k)

    async def question_hybrid_search(
        self, space_id: int, query: str, query_vector: list[float],
        top_k: int = 10, vector_weight: float = 0.7, bm25_weight: float = 0.3,
        rrf_k: int = 60, kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """问题混合检索（BM25 + 向量，RRF 融合）。

        Args:
            space_id: 空间 ID。
            query: 查询文本。
            query_vector: 查询向量。
            top_k: 融合后返回条数上限。
            vector_weight: 向量路权重。
            bm25_weight: BM25 路权重。
            rrf_k: RRF 平滑常数。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            融合排序后的结果列表，每项含 chunk_id、score、source、hit_sources。
        """
        top_k = min(top_k, MAX_SEARCH_RESULTS)

        vector_results, text_results = await asyncio.gather(
            self.question_vector_search(space_id, query_vector, top_k * 2, kb_id=kb_id, doc_tags=doc_tags),
            self.question_bm25_search(space_id, query, top_k * 2, kb_id=kb_id, doc_tags=doc_tags),
        )

        return self.rrf_fuse(
            [vector_results, text_results],
            weights=[vector_weight, bm25_weight],
            k=rrf_k,
            top_k=top_k,
        )

    async def all_bm25_search(
        self, space_id: int, query: str, top_k: int = 10,
        content_weight: float = 0.6, question_weight: float = 0.4,
        kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """全字段 BM25 检索（内容 + 问题，should 加权求和）。

        Args:
            space_id: 空间 ID。
            query: 查询文本。
            top_k: 返回条数上限。
            content_weight: content 字段 boost 权重。
            question_weight: questions 字段 boost 权重。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            结果列表，每项含 chunk_id、score、source；失败返回空表。
        """
        top_k = min(top_k, MAX_SEARCH_RESULTS)
        index_name = self.generate_index_name(space_id)
        safe_query = self._escape_query(query)
        filters = self._build_kb_filter(kb_id, doc_tags=doc_tags)

        try:
            fn = self._schema.field_names
            should_query = {
                "bool": {
                    "should": [
                        {"match": {fn.content: {"query": safe_query, "boost": content_weight}}},
                        {"match": {fn.questions: {"query": safe_query, "boost": question_weight}}},
                    ]
                }
            }
            if filters:
                body = {"query": {"bool": {"must": [should_query], "filter": filters}}}
            else:
                body = {"query": should_query}

            result = await self.es_client.search(index=index_name, size=top_k, **body)
            return [
                {
                    "chunk_id": hit["_id"],
                    "score": hit["_score"],
                    "source": hit["_source"],
                }
                for hit in result.get("hits", {}).get("hits", [])
            ]
        except Exception as e:
            logger.warning("全字段 BM25 检索失败", index=index_name, error=str(e))
            return []

    async def all_vector_search(
        self, space_id: int, query_vector: list[float], top_k: int = 10,
        content_weight: float = 0.6, question_weight: float = 0.4,
        kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """全字段向量检索（内容向量 + 问题向量，RRF 融合）。

        Args:
            space_id: 空间 ID。
            query_vector: 查询向量。
            top_k: 融合后返回条数上限。
            content_weight: 内容向量路权重。
            question_weight: 问题向量路权重。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            融合排序后的结果列表，每项含 chunk_id、score、source、hit_sources。
        """
        top_k = min(top_k, MAX_SEARCH_RESULTS)

        content_results, question_results = await asyncio.gather(
            self.content_vector_search(space_id, query_vector, top_k * 2, kb_id=kb_id, doc_tags=doc_tags),
            self.question_vector_search(space_id, query_vector, top_k * 2, kb_id=kb_id, doc_tags=doc_tags),
        )

        return self.rrf_fuse(
            [content_results, question_results],
            weights=[content_weight, question_weight],
            k=60,
            top_k=top_k,
        )

    async def all_hybrid_search(
        self, space_id: int, query: str, query_vector: list[float],
        top_k: int = 10, vector_weight: float = 0.7, bm25_weight: float = 0.3,
        content_weight: float = 0.6, question_weight: float = 0.4,
        rrf_k: int = 60, kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """全字段全算法融合检索（BM25/向量 x 内容/问题 四路 RRF）。

        Args:
            space_id: 空间 ID。
            query: 查询文本。
            query_vector: 查询向量。
            top_k: 融合后返回条数上限。
            vector_weight: 向量算法权重。
            bm25_weight: BM25 算法权重。
            content_weight: 内容侧权重。
            question_weight: 问题侧权重。
            rrf_k: RRF 平滑常数。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            融合排序后的结果列表（单路失败自动剔除该路，不整体失败）。
        """
        top_k = min(top_k, MAX_SEARCH_RESULTS)

        results = await asyncio.gather(
            self.content_bm25_search(space_id, query, top_k * 2, kb_id=kb_id, doc_tags=doc_tags),
            self.content_vector_search(space_id, query_vector, top_k * 2, kb_id=kb_id, doc_tags=doc_tags),
            self.question_bm25_search(space_id, query, top_k * 2, kb_id=kb_id, doc_tags=doc_tags),
            self.question_vector_search(space_id, query_vector, top_k * 2, kb_id=kb_id, doc_tags=doc_tags),
            return_exceptions=True,
        )

        valid_results = []
        valid_weights = []
        raw_weights = [
            bm25_weight * content_weight,
            vector_weight * content_weight,
            bm25_weight * question_weight,
            vector_weight * question_weight,
        ]
        for i, r in enumerate(results):
            if isinstance(r, Exception):
                logger.warning(f"检索 {i} 失败", error=str(r))
            elif r:
                valid_results.append(r)
                valid_weights.append(raw_weights[i])

        return self.rrf_fuse(valid_results, weights=valid_weights, k=rrf_k, top_k=top_k)

    # ========== 统一检索入口 ==========

    async def search_by_mode(
        self,
        space_id: int,
        mode: str,
        query: str,
        query_vector: list[float] | None = None,
        top_k: int = 10,
        vector_weight: float = 0.7,
        bm25_weight: float = 0.3,
        content_weight: float = 0.6,
        question_weight: float = 0.4,
        rrf_k: int = 60,
        kb_id: int | None = None,
        doc_tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """根据模式路由到对应的检索方法（统一入口）。

        Args:
            space_id: 空间 ID。
            mode: 检索模式（content_bm25/content_vector/content_hybrid/question_bm25/
                question_vector/question_hybrid/all_bm25/all_vector/all_hybrid）；
                未知模式回退 content_hybrid。
            query: 查询文本。
            query_vector: 查询向量；向量类模式缺省时降级为对应 BM25 或返回空表。
            top_k: 返回条数上限。
            vector_weight: 向量算法权重。
            bm25_weight: BM25 算法权重。
            content_weight: 内容侧权重。
            question_weight: 问题侧权重。
            rrf_k: RRF 平滑常数。
            kb_id: 知识库过滤；None 表示不过滤。
            doc_tags: 文档标签过滤（terms，命中任一即保留）；None/空 不过滤。

        Returns:
            结果列表，形状同具体模式方法。

        Raises:
            elasticsearch.ConnectionError: ES 连接类基础设施异常原样抛出。
        """
        mode_handlers = {
            "content_bm25": lambda: self.content_bm25_search(space_id, query, top_k, kb_id=kb_id, doc_tags=doc_tags),
            "content_vector": lambda: (
                self.content_vector_search(space_id, query_vector, top_k, kb_id=kb_id, doc_tags=doc_tags)
                if query_vector else []
            ),
            "content_hybrid": lambda: (
                self.content_hybrid_search(
                    space_id, query, query_vector, top_k, vector_weight, bm25_weight, rrf_k, kb_id=kb_id, doc_tags=doc_tags
                )
                if query_vector else self.content_bm25_search(space_id, query, top_k, kb_id=kb_id, doc_tags=doc_tags)
            ),
            "question_bm25": lambda: self.question_bm25_search(space_id, query, top_k, kb_id=kb_id, doc_tags=doc_tags),
            "question_vector": lambda: (
                self.question_vector_search(space_id, query_vector, top_k, kb_id=kb_id, doc_tags=doc_tags)
                if query_vector else []
            ),
            "question_hybrid": lambda: (
                self.question_hybrid_search(
                    space_id, query, query_vector, top_k, vector_weight, bm25_weight, rrf_k, kb_id=kb_id, doc_tags=doc_tags
                )
                if query_vector else self.question_bm25_search(space_id, query, top_k, kb_id=kb_id, doc_tags=doc_tags)
            ),
            "all_bm25": lambda: self.all_bm25_search(
                space_id, query, top_k, content_weight, question_weight, kb_id=kb_id, doc_tags=doc_tags
            ),
            "all_vector": lambda: (
                self.all_vector_search(
                    space_id, query_vector, top_k, content_weight, question_weight, kb_id=kb_id, doc_tags=doc_tags
                )
                if query_vector else []
            ),
            "all_hybrid": lambda: (
                self.all_hybrid_search(
                    space_id, query, query_vector, top_k,
                    vector_weight, bm25_weight, content_weight, question_weight,
                    rrf_k, kb_id=kb_id, doc_tags=doc_tags,
                )
                if query_vector else self.all_bm25_search(
                    space_id, query, top_k, content_weight, question_weight, kb_id=kb_id, doc_tags=doc_tags
                )
            ),
        }

        handler = mode_handlers.get(mode)
        if not handler:
            logger.warning("未知的检索模式，使用默认 content_hybrid", mode=mode)
            handler = mode_handlers.get("content_hybrid")

        try:
            return await handler()
        except NotFoundError:
            return []
        except ESConnectionError as e:
            logger.error("ES 搜索异常（基础设施问题）", mode=mode, error=str(e))
            raise
        except Exception as e:
            logger.warning("检索失败", mode=mode, error=str(e))
            return []
