"""检索服务：向量/全文/混合检索与多目标检索，分块数据仅存 Elasticsearch。

embedding 模型从知识库字段获取，rerank 模型从请求参数获取，凭证经 ModelConfigService 解析。
"""

import hashlib
import time
from collections.abc import Awaitable, Callable
from typing import Any

from novamind.core.middleware.structured_logging import get_logger
from novamind.engines.rag import (
    RetrievalEngine,
    RetrievalQuery,
    RetrievalResult,
)
from novamind.engines.rag.errors import (
    EmbeddingError as RagEmbeddingError,
)
from novamind.engines.rag.errors import (
    SearchError as RagSearchError,
)
from novamind.features.knowledge_space.exceptions import (
    EmbeddingError,
    InvalidSearchModeError,
    InvalidSearchWeightError,
    KnowledgeBaseAccessDeniedError,
    KnowledgeBaseArchivedError,
    KnowledgeBaseNotFoundError,
    SearchError,
    SpaceAccessDeniedError,
)
from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBase
from novamind.features.knowledge_space.models.knowledge_space import SpaceVisibility
from novamind.features.knowledge_space.repository.knowledge_base_repository import (
    KnowledgeBaseRepository,
)
from novamind.features.knowledge_space.repository.member_repository import MemberRepository
from novamind.features.knowledge_space.repository.space_repository import SpaceRepository
from novamind.features.knowledge_space.schemas.search_schema import (
    SEARCH_MODE_FALLBACK,
    QueryRewriteConfig,
    SearchLLMConfig,
    SearchRequest,
)
from novamind.features.knowledge_space.services.document_query_service import (
    DocumentQueryService,
)
from novamind.features.user.exceptions import ModelConfigNotFoundError
from novamind.features.user.services.model_config_service import ModelConfigService
from novamind.shared.ai_models.base_model import BaseLLM
from novamind.shared.ai_models.embedding import BaseEmbedding
from novamind.shared.ai_models.rerank import BaseRerank
from novamind.shared.cache.helpers import get_or_load
from novamind.shared.storage.client_factory import get_minio_client
from novamind.shared.storage.elasticsearch_client import ElasticsearchClient
from sqlalchemy.ext.asyncio import AsyncSession

# 默认配置常量
DEFAULT_TOP_K = 10
DEFAULT_VECTOR_WEIGHT = 0.7
DEFAULT_BATCH_SIZE = 32


class SearchService:
    """
    检索服务

    使用 Elasticsearch 统一向量检索和全文检索
    支持多租户和知识库层级

    注意: 分块数据仅存储在 Elasticsearch 中

    模型配置支持：
    - Embedding 模型：从知识库的 embedding_model 字段获取
    - Rerank 模型：从请求的 rerank.model 字段获取
    - 使用 ModelConfigService 获取凭证并创建客户端
    """

    def __init__(
        self,
        session: AsyncSession,
        es_client: ElasticsearchClient,
        model_config_service: ModelConfigService | None = None,  # ModelConfigService
        retrieval_engine: RetrievalEngine | None = None,
    ):
        """构造注入会话与 ES 客户端；embedding 凭证取自 KB 字段、rerank 取自请求参数。"""
        self.session = session
        self.kb_repo = KnowledgeBaseRepository(session)
        self.member_repo = MemberRepository(session)
        self.space_repo = SpaceRepository(session)
        self.es_client = es_client
        self.model_config_service = model_config_service
        self.logger = get_logger(__name__)
        self._retrieval_engine = retrieval_engine

    @property
    def retrieval_engine(self) -> RetrievalEngine:
        """延迟获取检索引擎（构造函数中不强制要求）"""
        if self._retrieval_engine is None:
            # 同步 property 不能 await：注入惰性缓存包装（首个缓存操作时才解析
            # Redis 单例，Redis 不可用降级 no-op——原 HostCachePort 语义平移）
            from novamind.features.knowledge_space.services.lazy_cache import LazyRedisCache
            self._retrieval_engine = RetrievalEngine(
                self.es_client, self.logger, cache_port=LazyRedisCache()
            )
        return self._retrieval_engine

    async def get_knowledge_base(self, kb_id: int):
        """获取知识库信息（公开方法，供路由层调用）。

        Args:
            kb_id: 知识库 ID。

        Returns:
            命中返回知识库实例；未命中返回 None。
        """
        return await self.kb_repo.get_by_id(kb_id)

    async def _get_embedding_client(
        self,
        user_id: int,
        model: str
    ) -> BaseEmbedding:
        """
        获取文本 Embedding 客户端

        通过 ModelConfigService 从数据库解析凭证，无配置时抛异常。

        Args:
            user_id: 用户 ID
            model: 模型名称

        Returns:
            Embedding 客户端

        Raises:
            EmbeddingError: 未找到模型配置
        """
        if self.model_config_service and model:
            try:
                return await self.model_config_service.get_embedding_client_by_model(
                    user_id, model
                )
            except Exception as e:
                raise EmbeddingError(f"获取 Embedding 客户端失败: {e}")

        # model 为 None 时，尝试获取用户默认模型
        if self.model_config_service:
            default_model = await self.model_config_service.get_user_default_model_name(user_id, "embedding")
            if default_model:
                return await self.model_config_service.get_embedding_client_by_model(
                    user_id, default_model
                )

        raise EmbeddingError("未配置 Embedding 模型，请在模型配置中添加")

    async def _get_rerank_client(
        self,
        user_id: int,
        model: str
    ) -> BaseRerank | None:
        """
        获取 Rerank 客户端

        通过 ModelConfigService 从数据库解析凭证

        Args:
            user_id: 用户 ID
            model: 模型名称

        Returns:
            Rerank 客户端，无配置时返回 None
        """
        if not model and self.model_config_service:
            model = await self.model_config_service.get_user_default_model_name(user_id, "rerank")

        if self.model_config_service and model:
            return await self.model_config_service.get_rerank_client_by_model(
                user_id, model
            )

        return None

    async def _get_llm_client(
        self,
        user_id: int,
        model: str
    ) -> BaseLLM:
        """获取 LLM 客户端（委托 ModelConfigService 统一解析）。

        Args:
            user_id: 用户 ID
            model: 模型名称，空值回退用户默认模型

        Returns:
            LLM 客户端

        Raises:
            SearchError: 模型配置缺失或本服务未装配配置服务
        """
        client, _ = await self._get_llm_client_with_model(user_id, model)
        return client

    async def _get_llm_client_with_model(
        self,
        user_id: int,
        model: str
    ) -> tuple[BaseLLM, str]:
        """获取 LLM 客户端及解析后的实际模型名（供回答面板回显）。"""
        if not self.model_config_service:
            raise SearchError("未配置 LLM 模型，请在模型配置中添加")
        try:
            return await self.model_config_service.resolve_llm_with_model(user_id, model or None)
        except ModelConfigNotFoundError as e:
            raise SearchError(str(e)) from e

    async def _generate_llm_answer(
        self,
        query: str,
        results: list[dict[str, Any]],
        llm_config: SearchLLMConfig,
        user_id: int,
    ) -> dict[str, Any]:
        """
        使用 LLM 基于检索结果生成回答

        Args:
            query: 用户查询
            results: 检索结果
            llm_config: LLM 配置
            user_id: 用户 ID

        Returns:
            包含 answer, model, elapsed_ms 的字典
        """
        start_time = time.time()

        try:
            # 获取 LLM 客户端与解析后的实际模型名（llm_config.model 为请求参数，
            # 未显式指定时为空——回答面板需回显实际使用的模型而非请求参数）
            llm_client, resolved_model = await self._get_llm_client_with_model(user_id, llm_config.model)

            # 构建上下文
            context_parts = []
            for i, r in enumerate(results[:5], 1):  # 最多使用 Top 5 结果
                content = r.get("content", "")
                if content:
                    context_parts.append(f"[文档{i}]\n{content}")

            context = "\n\n".join(context_parts)

            # 构建提示词
            from novamind.shared.prompts.sanitize import sanitize_prompt_input
            from novamind.shared.prompts.templates import PromptManager
            # 净化用户 query，剥离 markdown 标题/分隔标签，降低 prompt 注入风险
            safe_query = sanitize_prompt_input(query)
            prompt = PromptManager.format_prompt(
                "search_answer",
                context=context,
                query=safe_query,
            )

            # 调用 LLM 生成回答
            answer = await llm_client.generate_text(
                prompt=prompt,
                max_tokens=llm_config.max_tokens,
                temperature=llm_config.temperature,
                top_p=llm_config.top_p,
            )

            elapsed_ms = (time.time() - start_time) * 1000

            if not answer:
                # 思考型模型（如 glm-5.3-flash 经 Anthropic 端点，思考不可关）可能把
                # max_tokens 预算全部花在思考上，正文 0 字符。空串按失败降级而非
                # 静默当成功——调用方（API/MCP）据此返回 answer_error 提示。
                self.logger.warning(
                    "LLM 回答为空（疑似思考 token 耗尽 max_tokens 预算）",
                    model=llm_config.model,
                    max_tokens=llm_config.max_tokens,
                    elapsed_ms=round(elapsed_ms, 2),
                )
                return {
                    "answer": None,
                    "answer_error": "回答生成为空（可能思考预算耗尽），请调大 max_tokens 或换非思考模型",
                    "model": resolved_model,
                    "elapsed_ms": elapsed_ms,
                    "error": "empty answer",
                }

            self.logger.info(
                "LLM 回答生成成功",
                model=llm_config.model,
                elapsed_ms=round(elapsed_ms, 2),
                answer_length=len(answer),
            )

            return {
                "answer": answer,
                "model": resolved_model,
                "elapsed_ms": elapsed_ms,
            }

        except Exception as e:
            elapsed_ms = (time.time() - start_time) * 1000
            self.logger.error(
                "LLM 回答生成失败",
                query=query[:50],
                model=llm_config.model,
                error=str(e),
            )
            return {
                "answer": None,
                "answer_error": str(e),
                "model": resolved_model,
                "elapsed_ms": elapsed_ms,
                "error": str(e),
            }

    # 改写结果缓存：同模型同配置同查询 10 分钟内复用 LLM 结果
    QUERY_REWRITE_CACHE_TTL = 600

    async def _rewrite_query(
        self,
        query: str,
        rewrite_config: "QueryRewriteConfig",
        user_id: int,
    ) -> dict[str, Any]:
        """
        查询改写（带缓存）。

        temperature=0.3 的改写输出非确定，缓存的定位是「同一查询短时间内
        不重复付 LLM 费用」，不是确定性保证。键含三层隔离：QueryRewriteConfig
        全量（策略/模型名/子问题数）、LLM 客户端配置签名（同名模型不同提供商
        输出不同）、查询文本——任一变更即换键。prompt 模板变更属部署事件，
        由 TTL 在 10 分钟内自然收敛。

        策略语义见 :meth:`_rewrite_query_uncached`。
        """
        # 客户端先解析：键需要它的配置签名（模型名相同、提供商不同 → 输出不同）
        llm_client = await self._get_llm_client(user_id, rewrite_config.llm_model)
        config_sig = hashlib.md5(rewrite_config.model_dump_json().encode("utf-8")).hexdigest()
        key = (
            f"rw:{rewrite_config.strategy}:{llm_client.cache_signature()}:"
            f"{config_sig}:{hashlib.md5(query.encode('utf-8')).hexdigest()}"
        )
        return await get_or_load(
            key,
            self.QUERY_REWRITE_CACHE_TTL,
            lambda: self._rewrite_query_uncached(query, rewrite_config, llm_client),
        )

    async def _rewrite_query_uncached(
        self,
        query: str,
        rewrite_config: "QueryRewriteConfig",
        llm_client: "BaseLLM",
    ) -> dict[str, Any]:
        """
        查询改写

        支持两种策略：
        - hyde: 生成假设性文档，用于向量检索
        - sub_query: 拆分子问题，多路检索后合并

        Args:
            query: 原始查询文本
            rewrite_config: 查询改写配置
            llm_client: 已解析的 LLM 客户端（配置签名已并入缓存键）

        Returns:
            {
                "search_query": 用于实际检索的查询文本（hyde 时为假设性文档）,
                "rewritten_queries": 返回给前端的改写问题列表,
                "sub_queries": sub_query 时的子问题列表（内部使用，用于多路检索）
            }
        """
        import json

        from novamind.shared.prompts.templates import PromptManager

        strategy = rewrite_config.strategy

        # LLM 客户端由缓存外壳解析传入（键已含其配置签名）

        if strategy == "hyde":
            # HyDE: 生成假设性回答文档
            system_prompt = PromptManager.get_template(
                "query_rewrite_hyde_system"
            )
            user_prompt = PromptManager.format_prompt(
                "query_rewrite_hyde_user",
                query=query,
            )

            hyde_document = await llm_client.generate_text(
                prompt=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=1024,
                temperature=0.3,
            )

            hyde_document = hyde_document.strip() if hyde_document else query

            self.logger.info(
                "HyDE 查询改写完成",
                original_query=query[:50],
                hyde_length=len(hyde_document),
            )

            return {
                "search_query": hyde_document,
                "rewritten_queries": [hyde_document],
                "sub_queries": None,
            }

        elif strategy == "sub_query":
            # Sub Query: 拆分子问题
            system_prompt = PromptManager.get_template(
                "query_rewrite_sub_query_system"
            )
            user_prompt = PromptManager.format_prompt(
                "query_rewrite_sub_query_user",
                query=query,
                count=rewrite_config.sub_query_count,
            )

            response_text = await llm_client.generate_text(
                prompt=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=1024,
                temperature=0.3,
                response_format={"type": "json_object"},
            )

            # 解析子问题列表
            sub_queries = []
            try:
                parsed = json.loads(response_text.strip())
                if isinstance(parsed, list):
                    sub_queries = [str(q).strip() for q in parsed if str(q).strip()]
                elif isinstance(parsed, dict):
                    # 兼容可能的 {"questions": [...]} 格式
                    for key in ("questions", "sub_queries", "queries"):
                        if key in parsed and isinstance(parsed[key], list):
                            sub_queries = [str(q).strip() for q in parsed[key] if str(q).strip()]
                            break
            except (json.JSONDecodeError, TypeError):
                # JSON 解析失败，尝试按行提取
                self.logger.warning("子问题 JSON 解析失败，尝试按行提取")
                for line in response_text.strip().split("\n"):
                    line = line.strip().strip("-").strip().strip('"').strip("'").strip()
                    if line and not line.startswith("[") and not line.startswith("]"):
                        sub_queries.append(line)

            if not sub_queries:
                self.logger.warning("子问题拆分为空，使用原始查询")
                sub_queries = [query]

            self.logger.info(
                "Sub Query 查询改写完成",
                original_query=query[:50],
                sub_query_count=len(sub_queries),
            )

            return {
                "search_query": query,  # sub_query 仍使用原始查询（仅用于 fallback）
                "rewritten_queries": sub_queries,
                "sub_queries": sub_queries,
            }

        return {
            "search_query": query,
            "rewritten_queries": None,
            "sub_queries": None,
        }

    async def _attach_narrative_chapters(self, results: list[dict]) -> list[dict]:
        """命中的视频块附加所在章节的连贯摘要（narrative_synthesis 产物）。

        轻量：只对 chunk_role/type 为视频族且有 narrative 命中的文档查一次
        叙事表；无叙事文档的结果原样返回。附加字段 narrative_chapter =
        {"title", "start_time", "end_time", "summary"}。
        """
        if not results:
            return results
        # 筛视频族命中（chunk_id 形如 {doc}_{idx}，靠 file_info.file_type 判定）
        video_doc_ids: set[int] = set()
        for r in results:
            fi = r.get("file_info") or {}
            ft = (fi.get("file_type") or "").lower()
            if ft in ("mp4", "mov", "avi", "mkv", "webm") and r.get("document_id"):
                video_doc_ids.add(int(r["document_id"]))
        if not video_doc_ids:
            return results

        from novamind.core.database.database import get_db_session
        from novamind.features.knowledge_space.models.video_narrative import (
            VideoNarrative,
            VideoNarrativeStatus,
        )
        from sqlalchemy import select

        async with get_db_session() as session:
            rows = (await session.execute(
                select(VideoNarrative).where(
                    VideoNarrative.document_id.in_(video_doc_ids),
                    VideoNarrative.status == VideoNarrativeStatus.COMPLETED,
                )
            )).scalars().all()
        narratives = {n.document_id: n for n in rows}
        if not narratives:
            return results

        for r in results:
            doc_id = r.get("document_id")
            n = narratives.get(int(doc_id)) if doc_id else None
            if n is None or not isinstance(n.chapters, list):
                continue
            ci = r.get("chunk_index")
            if ci is None:
                continue
            idx_str = str(ci).rsplit("_", 1)[-1]
            try:
                block_idx = int(idx_str)
            except ValueError:
                continue
            for ch in n.chapters:
                if block_idx in (ch.get("chunk_indices") or []):
                    r["narrative_chapter"] = {
                        "title": ch.get("title"),
                        "start_time": ch.get("start_time"),
                        "end_time": ch.get("end_time"),
                        "summary": ch.get("summary"),
                        "overview": n.overview,
                    }
                    break
        return results

    async def retrieve_for_kb(
        self,
        kb: KnowledgeBase,
        user_id: int,
        request: SearchRequest,
        *,
        search_mode: str | None = None,
        effective_query: str | None = None,
        sub_queries: list[str] | None = None,
        sub_query_merge_mode: str = "rrf",
        space_lookup: Callable[[int], Awaitable[Any]] | None = None,
        embedding_client_resolver=None,
        rerank_client_resolver=None,
    ) -> RetrievalResult:
        """单库检索与结果富化（扩窗/叙事），空间内检索与全局 fan-out 的共用段。

        权限过滤与 LLM 回答不在内（调用方职责）。默认懒解析 embedding/rerank
        客户端（缓存命中不解析，对齐原内联段时序）；外部可注入预构建客户端
        与空间查询函数——全局 fan-out 并发调用时不能经请求级 session 做懒
        查询，须以预取数据闭合。上下文扩展先于权限过滤执行：扩展只取命中
        同文档内容，先扩后滤与先滤后扩等价。

        Args:
            kb: 目标知识库（调用方已校验归属与状态）。
            user_id: 触发用户（模型凭证解析与引擎缓存键分段用）。
            request: 检索请求（query/top_k/weights/rerank/filters/expansion/use_cache）。
            search_mode: 实际执行的模式（调用方已按 KB 能力回退；缺省取请求值）。
            effective_query: 改写后的检索文本（无改写时缺省同请求 query）。
            sub_queries: 子问题多路检索列表（改写策略产物，可空）。
            sub_query_merge_mode: 子问题结果合并方式。
            space_lookup: space_id → KnowledgeSpace 的异步查询（预取缓存，可空）。
            embedding_client_resolver: 预构建 embedding 客户端解析器（可空）。
            rerank_client_resolver: 预构建 rerank 客户端解析器（可空）。

        Returns:
            RetrievalResult（results 已含扩展与叙事富化，cached 透传）。

        Raises:
            EmbeddingError: 向量客户端解析或调用失败。
            SearchError: 引擎检索失败。
        """
        mode = search_mode or (
            str(request.search_mode.value)
            if hasattr(request.search_mode, "value")
            else str(request.search_mode)
        )
        rerank = request.rerank
        rerank_enabled = rerank.enabled if rerank else False

        # 客户端 resolver（懒解析：engine 仅在非缓存命中 / 有结果时才调用，
        # 缓存命中不解析 embedding，避免配置缺失误报）
        needs_vector = "vector" in mode or "hybrid" in mode
        if embedding_client_resolver is None and needs_vector:
            async def _resolve_embedding() -> BaseEmbedding | None:
                if space_lookup is not None:
                    space = await space_lookup(kb.space_id)
                else:
                    space = await self.space_repo.get_by_id(kb.space_id, use_cache=True)
                embedding_model = space.embedding_model if space else None
                return await self._get_embedding_client(user_id, embedding_model)
            embedding_client_resolver = _resolve_embedding
        if rerank_client_resolver is None and rerank_enabled:
            rerank_model = rerank.model if rerank else None
            async def _resolve_rerank() -> BaseRerank | None:
                return await self._get_rerank_client(user_id, rerank_model)
            rerank_client_resolver = _resolve_rerank

        # wiki 页加权（对齐 WeKnora wiki_boost ×1.3）：KB 启用 wiki 且 KB 级
        # 未显式关闭时生效；factor 入缓存键（见引擎 _generate_query_hash）
        wiki_boost_factor = 1.0
        try:
            kb_cfg = kb.get_config() or {}
            wiki_cfg = kb_cfg.get("wiki") or {}
            if wiki_cfg.get("enabled") and wiki_cfg.get("boost_factor") is not None:
                wiki_boost_factor = float(wiki_cfg.get("boost_factor") or 1.3)
            elif wiki_cfg.get("enabled"):
                wiki_boost_factor = 1.3
        except Exception:
            wiki_boost_factor = 1.0

        # 标签过滤不入缓存：标签随时可改且缓存键未纳入 filters（改标后
        # 旧缓存命中会给出未过滤结果），宁缺缓存保正确
        doc_tags = (request.filters.tags or None) if request.filters else None

        weights = request.weights
        rq = RetrievalQuery(
            space_id=kb.space_id,
            kb_id=kb.id,
            query=request.query,
            effective_query=effective_query or request.query,
            sub_queries=sub_queries,
            sub_query_merge_mode=sub_query_merge_mode,
            search_mode=mode,
            top_k=request.top_k,
            vector_weight=weights.vector_weight if weights else DEFAULT_VECTOR_WEIGHT,
            bm25_weight=weights.bm25_weight if weights else 0.3,
            content_weight=weights.content_weight if weights else 0.6,
            question_weight=weights.question_weight if weights else 0.4,
            rrf_k=weights.rrf_k if weights else 60,
            score_threshold=request.score_threshold,
            rerank_enabled=rerank_enabled,
            rerank_top_k=rerank.top_k if rerank else 3,
            rerank_model=rerank.model if rerank else None,
            user_id=user_id,
            wiki_boost_factor=wiki_boost_factor,
            doc_tags=doc_tags,
        )
        # query_rewrite 改写结果非确定，不入缓存——启用改写时跳过缓存读写
        use_cache_for_engine = (
            request.use_cache and request.query_rewrite is None and not doc_tags
        )
        # 引擎抛中立 rag_errors，装配点映射回宿主 BaseAPIError（保 400 异常码契约）
        try:
            result = await self.retrieval_engine.retrieve_raw(
                rq,
                embedding_client_resolver=embedding_client_resolver,
                rerank_client_resolver=rerank_client_resolver,
                use_cache=use_cache_for_engine,
            )
        except RagEmbeddingError as e:
            raise EmbeddingError(str(e))
        except RagSearchError as e:
            raise SearchError(str(e))

        # 检索期上下文扩展（sentence_window 扩窗 / parent_child 回带父块 /
        # hierarchical 双向追加）：只对携带扩展元数据的命中生效，存量 chunk 零
        # 成本直通；扩展取同文档内容，与权限过滤的命中同文档，无跨文档泄露
        # 通路。窗口/父块文本替换 content（下游消费方零改动），原子块文本保留
        # 进 metadata.expansion.retrieved_content。request.expansion 可整体关闭
        # 或按扩展类型过滤（None = 全部启用，与存量行为一致）。
        from novamind.features.knowledge_space.services.chunk_expansion_service import (
            expand_search_results,
        )

        result.results = await expand_search_results(
            self.es_client, kb.space_id, result.results,
            expansion_config=request.expansion,
        )

        # 视频叙事分层消费：命中的视频块附加所在章节连贯摘要（碎片块负责
        # 召回，章节摘要补充生成上下文——"这个视频讲了什么"类问题的答案质量层）
        try:
            result.results = await self._attach_narrative_chapters(result.results)
        except Exception as e:
            self.logger.warning("叙事章节附加失败（不影响检索结果）", error=str(e))
        return result

    async def search(
        self,
        space_id: int,
        kb_id: int,
        user_id: int,
        request: SearchRequest,
        *,
        bypass_document_permission: bool = False,
    ) -> dict[str, Any]:
        """
        执行检索

        Args:
            space_id: 空间 ID
            kb_id: 知识库 ID
            user_id: 用户 ID
            request: 检索请求参数（SearchRequest schema）

        Returns:
            检索结果字典

        Raises:
            KnowledgeBaseNotFoundError: 知识库不存在
            KnowledgeBaseAccessDeniedError: 知识库不属于该空间
            SpaceAccessDeniedError: 无权限检索
            InvalidSearchModeError: 检索模式不可用
        """
        return await self._search_via_engine(
            space_id, kb_id, user_id, request,
            bypass_document_permission=bypass_document_permission,
        )

    async def _search_via_engine(
        self,
        space_id: int,
        kb_id: int,
        user_id: int,
        request: SearchRequest,
        *,
        bypass_document_permission: bool = False,
    ) -> dict[str, Any]:
        """新路径：宿主做权限/配置/改写/生成，纯检索委托 RetrievalEngine.retrieve_raw。"""
        # 从 schema 中提取参数
        query = request.query
        search_mode = str(request.search_mode.value) if hasattr(request.search_mode, 'value') else str(request.search_mode)
        top_k = request.top_k
        fallback_on_unavailable = request.fallback_on_unavailable

        # 提取权重配置
        weights = request.weights
        vector_weight = weights.vector_weight if weights else 0.7
        bm25_weight = weights.bm25_weight if weights else 0.3
        content_weight = weights.content_weight if weights else 0.6
        question_weight = weights.question_weight if weights else 0.4

        # 校验算法权重：vector_weight + bm25_weight 必须等于 1.0
        # 仅 hybrid 模式实际使用这两个权重；纯 BM25/vector 模式不消费，跳过校验避免误拒
        if "hybrid" in search_mode and abs(vector_weight + bm25_weight - 1.0) > 0.01:
            raise InvalidSearchWeightError(
                vector_weight=vector_weight,
                bm25_weight=bm25_weight,
                reason=f"向量权重 ({vector_weight}) 与 BM25 权重 ({bm25_weight}) 之和必须等于 1.0，当前为 {vector_weight + bm25_weight}",
            )

        # 校验字段权重：content_weight + question_weight 必须等于 1.0（仅 all_* 模式）
        if search_mode.startswith("all_"):
            if abs(content_weight + question_weight - 1.0) > 0.01:
                raise InvalidSearchWeightError(
                    content_weight=content_weight,
                    question_weight=question_weight,
                    reason=f"内容权重 ({content_weight}) 与问题权重 ({question_weight}) 之和必须等于 1.0，当前为 {content_weight + question_weight}",
                )

        # 提取 rerank/改写所需的请求段由 retrieve_for_kb 统一消费
        start_time = time.time()
        original_mode = search_mode
        mode_fallback = False

        # 1. 验证知识库存在
        kb = await self.kb_repo.get_by_id(kb_id)
        if not kb:
            raise KnowledgeBaseNotFoundError(kb_id)

        # 2. 防御性校验：验证 kb_id 归属指定的 space_id
        # 即使路由层已做校验，此处仍需防止绕过路由直接调用服务层
        if kb.space_id != space_id:
            raise KnowledgeBaseAccessDeniedError(
                kb_id=kb_id,
                user_id=user_id,
                reason="知识库不属于该空间",
            )

        # 2.5 归档库退出检索：归档 = 冻结写入且不参与召回。
        # 服务层兜底拦截（路由/QA RAG/归因 worker/MCP 都经此处），
        # 显式指定归档 kb_id 的检索直接拒绝，不静默返回空结果。
        if kb.is_archived():
            raise KnowledgeBaseArchivedError(kb_id)

        # 3. 验证用户读权限（与全站读谓词同源：ACTIVE 成员 ∨ 系统管理员 ∨ TEAM/PUBLIC）
        is_member = await self.member_repo.is_member(kb.space_id, user_id)
        if not is_member:
            space = await self.space_repo.get_by_id(kb.space_id, use_cache=True)
            if (
                not space
                or space.visibility
                not in (SpaceVisibility.TEAM, SpaceVisibility.PUBLIC)
            ):
                # PRIVATE 非成员：仅系统管理员兜底放行（路由层读闸门已用同一谓词，
                # 此处覆盖绕过路由直调服务层的路径）
                from novamind.features.user.repository.user_repository import (
                    UserRepository,
                )

                user = await UserRepository(self.session).get_user_by_id(user_id)
                if user is None or not user.is_admin:
                    raise SpaceAccessDeniedError(kb.space_id, user_id, "无权访问此知识库")

        # 4. 检查检索模式是否可用
        available_modes = kb.get_available_search_modes()
        if search_mode not in available_modes:
            if fallback_on_unavailable:
                # 自动降级
                search_mode = SEARCH_MODE_FALLBACK.get(search_mode, "content_hybrid")
                mode_fallback = True
                self.logger.warning(
                    "检索模式不可用，已自动降级",
                    original_mode=original_mode,
                    fallback_mode=search_mode,
                    kb_id=kb_id,
                )
            else:
                raise InvalidSearchModeError(
                    mode=search_mode,
                    available_modes=available_modes,
                    reason="知识库未启用问题生成功能",
                )

        # 5. 查询改写（如果配置了 query_rewrite）—— LLM，留宿主
        rewritten_queries = None
        rewrite_info = None
        if request.query_rewrite:
            try:
                rewrite_info = await self._rewrite_query(
                    query=query,
                    rewrite_config=request.query_rewrite,
                    user_id=user_id,
                )
                rewritten_queries = rewrite_info.get("rewritten_queries")
                self.logger.info(
                    "查询改写完成",
                    strategy=request.query_rewrite.strategy,
                    rewritten_count=len(rewritten_queries) if rewritten_queries else 0,
                )
            except Exception as e:
                self.logger.warning(
                    "查询改写失败，使用原始查询",
                    error=str(e),
                )

        effective_query = query
        if rewrite_info and rewrite_info.get("search_query"):
            effective_query = rewrite_info["search_query"]
        sub_queries = rewrite_info.get("sub_queries") if rewrite_info else None
        sub_query_merge_mode = (
            request.query_rewrite.sub_query_merge_mode
            if (sub_queries and request.query_rewrite) else "rrf"
        )

        # 6-7. 委托单库检索段（resolver 构造 → RetrievalQuery → 引擎检索 →
        # 上下文扩展/视频叙事富化；权限过滤与 LLM 回答留在本方法）
        result = await self.retrieve_for_kb(
            kb, user_id, request,
            search_mode=search_mode,
            effective_query=effective_query,
            sub_queries=sub_queries,
            sub_query_merge_mode=sub_query_merge_mode,
        )

        # 7.5 文档级权限过滤（kb-ops backlog：检索时权限生效——hidden_doc_ids
        # 剔除在宿主做，引擎不感知权限；缓存键已按 user_id 分段，跨用户不串。
        # bypass_document_permission=True 供归因 worker 的「无权限限制重放」——
        # 区分 content_gap 与 permission_boundary）
        if not bypass_document_permission:
            from novamind.features.knowledge_space.services.document_permission_filter import (
                apply_document_permission_filter,
            )

            result.results = await apply_document_permission_filter(
                self.session, space_id=space_id, user_id=user_id, results=result.results,
            )

        # 8. LLM 回答生成 + elapsed_ms 保真
        # 缓存命中：elapsed_ms 在 LLM 前算（对齐旧路径 L732）
        # 缓存未命中：先 LLM 后 elapsed_ms（对齐旧路径 L981）
        answer = None
        answer_model = None
        answer_elapsed_ms = None
        answer_error = None
        llm_config = request.llm

        if result.cached:
            elapsed_ms = (time.time() - start_time) * 1000
            if llm_config and llm_config.enabled and result.results:
                try:
                    llm_result = await self._generate_llm_answer(
                        query=query,
                        results=result.results,
                        llm_config=llm_config,
                        user_id=user_id,
                    )
                    answer = llm_result.get("answer")
                    answer_model = llm_result.get("model")
                    answer_elapsed_ms = llm_result.get("elapsed_ms")
                except Exception as e:
                    self.logger.error(
                        "缓存命中但 LLM 回答生成异常",
                        error=str(e),
                    )
                    answer_error = str(e)
        else:
            if llm_config and llm_config.enabled and result.results:
                try:
                    llm_result = await self._generate_llm_answer(
                        query=query,
                        results=result.results,
                        llm_config=llm_config,
                        user_id=user_id,
                    )
                    answer = llm_result.get("answer")
                    answer_model = llm_result.get("model")
                    answer_elapsed_ms = llm_result.get("elapsed_ms")

                    if llm_result.get("error"):
                        self.logger.warning(
                            "LLM 回答生成失败，仅返回检索结果",
                            error=llm_result.get("error"),
                        )
                except Exception as e:
                    self.logger.error(
                        "LLM 回答生成异常",
                        error=str(e),
                    )
                    answer_error = str(e)
            elapsed_ms = (time.time() - start_time) * 1000

        # 9. 帧图预签名：video chunk 的 metadata.frame_paths（MinIO 完整路径）
        # 换成 <img> 可直接渲染的 URL。挂在响应组装最后一步（缓存读写之后）：
        # 每次请求都重签覆盖写回，缓存里的旧 URL 不会漏出（签名 1h 有效）。
        await self._presign_frame_urls(result.results)

        response = {
            "results": result.results,
            "total": len(result.results),
            "query": query,
            "search_mode": search_mode,
            "original_mode": original_mode if mode_fallback else None,
            "mode_fallback": mode_fallback,
            "top_k": top_k,
            "elapsed_ms": elapsed_ms,
            "cached": result.cached,
            "answer": answer,
            "answer_model": answer_model,
            "answer_elapsed_ms": answer_elapsed_ms,
            "rewritten_queries": rewritten_queries,
        }
        if answer_error:
            response["answer_error"] = answer_error
        return response

    # 单 hit 预签名帧图上限：与文档 chunks 端点取同一来源，两处展示口径不分叉
    _MAX_FRAME_URLS = DocumentQueryService.MAX_FRAME_URLS

    async def _presign_frame_urls(self, results: list[Any]) -> None:
        """为命中 chunk 的 metadata.frame_paths 预签名可渲染 URL。

        写回 metadata.frame_urls（响应层派生字段，不回写 ES）。签名循环委托
        DocumentQueryService.presign_frame_urls（检索端点与文档 chunks 端点
        共用的唯一实现）；MinIO 客户端获取失败整批跳过——帧图缺失属展示层
        能力缺失，不应让整次检索失败。
        """
        metadatas = [
            hit["metadata"]
            for hit in results
            if isinstance(hit, dict)
            and isinstance(hit.get("metadata"), dict)
            and hit["metadata"].get("frame_paths")
        ]
        if not metadatas:
            return
        try:
            minio_client = await get_minio_client()
        except Exception as e:
            self.logger.warning("MinIO 客户端获取失败，帧图跳过预签名", error=str(e))
            return
        await DocumentQueryService.presign_frame_urls(
            metadatas, minio_client=minio_client, max_urls=self._MAX_FRAME_URLS
        )

    async def get_available_modes(
        self,
        kb_id: int,
    ) -> list[str]:
        """
        获取知识库可用的检索模式

        Args:
            kb_id: 知识库 ID

        Returns:
            可用的检索模式列表

        Raises:
            KnowledgeBaseNotFoundError: 知识库不存在
        """
        # 验证知识库存在
        kb = await self.kb_repo.get_by_id(kb_id)
        if not kb:
            raise KnowledgeBaseNotFoundError(kb_id)

        # 返回知识库配置的可用模式
        return kb.get_available_search_modes()

    async def _get_minio_client(self):
        """获取 MinIO 客户端"""
        from novamind.shared.storage.client_factory import ClientFactory
        return await ClientFactory.get_minio_client()