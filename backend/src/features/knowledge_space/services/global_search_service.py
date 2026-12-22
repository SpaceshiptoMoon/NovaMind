"""跨空间全局检索服务：消费侧一步直达的知识检索入口。

解析用户可访问空间（活跃成员空间 ∪ 公开活跃空间），按知识库 fan-out
复用单库检索段，RRF 合并后统一做文档级权限过滤与单次 LLM 回答。
继承 SearchService（同 InstrumentedSearchService 惯例）：单库检索/
客户端解析/回答生成/帧图预签名全部复用，本类只加跨库编排。

embedding 模型是空间级配置，跨空间多索引向量查询在维度不一致时不可行
——fan-out 让每个空间用自己的 embedding 查自己的索引，维度差异被天然
隔离；RRF 按名次融合，规避跨模型分数不可比。
"""

import asyncio
import time
from typing import Any

from novamind.features.knowledge_space.exceptions import EmbeddingError
from novamind.features.knowledge_space.models.knowledge_base import KnowledgeBase
from novamind.features.knowledge_space.models.knowledge_space import KnowledgeSpace
from novamind.features.knowledge_space.schemas.search_schema import (
    SEARCH_MODE_FALLBACK,
    GlobalSearchRequest,
    SearchRequest,
)
from novamind.features.knowledge_space.services.document_permission_filter import (
    get_hidden_doc_ids_map,
)
from novamind.features.knowledge_space.services.search_service import SearchService
from novamind.setting.yaml_config import get_config
from novamind.shared.ai_models.embedding import BaseEmbedding

# RRF 平滑常数：与引擎子问题融合/ES rrf_fuse 的 k=60 同量级（名次融合，
# 跨库分数不可比，只用排名）
_GLOBAL_RRF_K = 60


def _mode_str(mode: Any) -> str:
    """SearchMode 枚举/字符串统一转字符串。"""
    return str(mode.value) if hasattr(mode, "value") else str(mode)


class GlobalSearchService(SearchService):
    """跨空间全局检索：可访问空间解析 → 按库 fan-out → RRF 合并。"""

    async def global_search(self, user_id: int, request: GlobalSearchRequest) -> dict[str, Any]:
        """执行跨空间全局检索。

        Args:
            user_id: 触发用户（权限范围与模型凭证解析主体）。
            request: 全局检索请求。

        Returns:
            响应字典（含 space_result_counts 内部键，路由层据此逐空间落审计，
            不进响应 schema）。
        """
        start_time = time.time()
        requested_mode = _mode_str(request.search_mode)

        # 1. DB 预取（串行：请求级 session 不能并发共享；后续检索阶段零请求级 DB 依赖）
        spaces = await self.space_repo.get_accessible_spaces(user_id)
        space_by_id = {s.id: s for s in spaces}
        kbs = await self.kb_repo.get_active_by_space_ids(list(space_by_id))

        skipped_kbs: list[dict[str, Any]] = []
        max_kbs = get_config().knowledge_base.retrieval.global_search_max_kbs
        if len(kbs) > max_kbs:
            # 预算按空间轮转选取（repo 已按创建时间倒序，同空间内保持该序）：
            # 单空间多库不得挤占其他空间的预算——round-robin 保证预算内空间
            # 覆盖最大化；顺序砍一刀会让最老的空间整体缺席（实测「项目文档」
            # 被排除而其库内文档恰为查询目标）。未入选库如实记 skipped。
            all_kbs = kbs
            by_space: dict[int, list[KnowledgeBase]] = {}
            for kb in all_kbs:
                by_space.setdefault(kb.space_id, []).append(kb)
            picked: list[KnowledgeBase] = []
            while len(picked) < max_kbs:
                progressed = False
                for queue in by_space.values():
                    if queue and len(picked) < max_kbs:
                        picked.append(queue.pop(0))
                        progressed = True
                if not progressed:
                    break
            picked_ids = {kb.id for kb in picked}
            kbs = picked
            for kb in all_kbs:
                if kb.id not in picked_ids:
                    skipped_kbs.append(
                        {"kb_id": kb.id, "kb_name": kb.name, "space_id": kb.space_id, "reason": "fan_out_limit"}
                    )

        hidden_by_space = await get_hidden_doc_ids_map(
            self.session, user_id, list(space_by_id)
        )

        # 2. 预解析 embedding 客户端（按空间 distinct 模型串行完成）。解析失败
        #    直接上抛暴露真实错误（模型口径错误/凭证失效必须显式失败，不做
        #    BM25 静默降级——降级会让向量口径问题被掩盖，无法定位）。
        embedding_clients = await self._resolve_embedding_clients(user_id, spaces)

        # 3. 并发 fan-out：单库失败原样上抛（失败要暴露而非静默缺席）。仅
        #    fan_out_limit 截断会进 skipped_kbs。
        per_kb: list[tuple[KnowledgeBase, list[dict[str, Any]]]] = [
            (kb, outcome)
            for kb, outcome in zip(kbs, await asyncio.gather(*(
                self._search_one_kb(
                    kb, user_id, request, space_by_id,
                    embedding_clients, requested_mode,
                )
                for kb in kbs
            )))
        ]

        # 4. RRF 合并 → 盖来源戳 → 文档级权限过滤 → 截断（先滤后裁：宁少给不给错）
        merged = self._merge_and_stamp(per_kb, space_by_id)
        merged = self._filter_by_document_permission(merged, hidden_by_space)
        merged = merged[: request.top_k]
        elapsed_ms = (time.time() - start_time) * 1000

        # 5. LLM 单次回答（合并 Top5）。严格模式：回答失败原样上抛暴露，
        # 不吞成 answer_error 载荷。
        answer_payload: dict[str, Any] = {}
        if request.llm and request.llm.enabled and merged:
            llm_result = await self._generate_llm_answer(
                query=request.query,
                results=merged,
                llm_config=request.llm,
                user_id=user_id,
            )
            answer_payload = {
                "answer": llm_result.get("answer"),
                "answer_model": llm_result.get("model"),
                "answer_elapsed_ms": llm_result.get("elapsed_ms"),
            }

        # 6. 帧图预签名（复用单库链路的展示层收尾）
        await self._presign_frame_urls(merged)

        # 7. 逐空间结果计数（路由层据此逐空间落审计，运营区「最近提问」可见全局检索）
        space_result_counts: dict[int, int] = {}
        for r in merged:
            sid = r.get("space_id")
            if sid is not None:
                space_result_counts[sid] = space_result_counts.get(sid, 0) + 1

        return {
            "results": merged,
            "total": len(merged),
            "query": request.query,
            "search_mode": requested_mode,
            "top_k": request.top_k,
            "elapsed_ms": elapsed_ms,
            "searched_kbs": len(per_kb),
            "skipped_kbs": skipped_kbs,
            "space_result_counts": space_result_counts,
            **answer_payload,
        }

    async def _resolve_embedding_clients(
        self,
        user_id: int,
        spaces: list[KnowledgeSpace],
    ) -> dict[str, BaseEmbedding]:
        """按空间 distinct 模型预解析 embedding 客户端（fan-out 前串行完成）。

        解析口径与 KB 内检索一致：模型名取空间绑定，凭证归属始终是当前请求
        用户（user_id=触发检索者，非空间属主）；同模型多空间只解析一次。
        严格模式：空间未绑定 embedding_model 直接报错（指名空间），不再回退
        用户默认；模型解析失败同样上抛——模型口径/凭证问题必须显式暴露。
        面向用户的 message 不携带内部模型名/端点/上游原文（L-08 同口径，
        指名空间便于定位——空间名是用户可见数据），全量细节落 warning 日志。

        Args:
            user_id: 凭证归属用户（当前请求者）。
            spaces: 可访问空间列表。

        Returns:
            模型名 → 客户端映射。

        Raises:
            EmbeddingError: 任一空间未绑定模型或模型在当前请求用户上下文下解析失败。
        """
        clients: dict[str, BaseEmbedding] = {}
        for space in spaces:
            if not space.embedding_model:
                raise EmbeddingError(
                    f"空间「{space.name}」未绑定 Embedding 模型，"
                    "请在空间设置中配置后再执行全局检索"
                )
        for space in spaces:
            model = space.embedding_model
            if model in clients:
                continue
            try:
                clients[model] = await self._get_embedding_client(user_id, model)
            except Exception as e:
                self.logger.warning(
                    "全局检索 Embedding 客户端解析失败",
                    user_id=user_id,
                    space_id=space.id,
                    model=model,
                    error=str(e),
                )
                raise EmbeddingError(
                    f"空间「{space.name}」绑定的 Embedding 模型在当前账号下不可用，"
                    "请在「模型配置」中添加该模型后重试，或联系空间管理员"
                ) from e
        return clients

    def _resolve_mode_for_kb(
        self,
        requested_mode: str,
        kb: KnowledgeBase,
    ) -> str:
        """按 KB 能力回退模式（content_* 恒可达）。

        库未启用问题生成 → SEARCH_MODE_FALLBACK 链降 content_*。embedding
        相关的失败不再在此降级——模型口径/凭证问题必须显式失败暴露。

        Args:
            requested_mode: 请求的检索模式。
            kb: 目标知识库。

        Returns:
            该库实际执行的模式。
        """
        mode = requested_mode
        if mode not in kb.get_available_search_modes():
            mode = SEARCH_MODE_FALLBACK.get(mode, "content_hybrid")
        return mode

    async def _search_one_kb(
        self,
        kb: KnowledgeBase,
        user_id: int,
        request: GlobalSearchRequest,
        space_by_id: dict[int, KnowledgeSpace],
        embedding_clients: dict[str | None, BaseEmbedding],
        requested_mode: str,
    ) -> list[dict[str, Any]]:
        """单库检索任务体（fan-out 并发调用）：模式回退 → 复用单库检索段。

        检索失败原样上抛（失败要暴露而非静默降级 BM25）。
        """
        space = space_by_id[kb.space_id]
        mode = self._resolve_mode_for_kb(requested_mode, kb)

        async def _space_lookup(space_id: int) -> KnowledgeSpace | None:
            return space_by_id.get(space_id)

        def _make_request(search_mode: str) -> SearchRequest:
            return SearchRequest(
                query=request.query,
                search_mode=search_mode,
                top_k=request.top_k,
                score_threshold=request.score_threshold,
                filters=request.filters,
                use_cache=request.use_cache,
            )

        async def _retrieve(search_mode: str):
            # 预取数据闭合：注入预构建 embedding 客户端与空间查表，检索段零请求级 DB
            embedding_client_resolver = None
            if "vector" in search_mode or "hybrid" in search_mode:
                client = embedding_clients[space.embedding_model]

                async def _prebuilt_embedding() -> BaseEmbedding | None:
                    return client

                embedding_client_resolver = _prebuilt_embedding
            return await self.retrieve_for_kb(
                kb, user_id, _make_request(search_mode),
                space_lookup=_space_lookup,
                embedding_client_resolver=embedding_client_resolver,
            )

        result = await _retrieve(mode)
        return result.results

    def _merge_and_stamp(
        self,
        per_kb: list[tuple[KnowledgeBase, list[dict[str, Any]]]],
        space_by_id: dict[int, KnowledgeSpace],
    ) -> list[dict[str, Any]]:
        """RRF 融合各库结果并盖空间/知识库来源戳。

        跨库分数来自不同 embedding/检索配置，不可直接比大小——按库内名次
        以 1/(k+rank) 累加融合（与引擎子问题融合同思路）。库内列表按 score
        降序防御性重排（引擎返回已排序，此处兜底）。合并键为 (kb_id,
        chunk_id)：chunk_id 仅库内唯一，跨库可撞名。

        Args:
            per_kb: 各库 (知识库, 结果列表)。
            space_by_id: 空间预取映射（来源名称盖戳用）。

        Returns:
            融合排序后的结果列表（已带 space_id/space_name/kb_id/kb_name）。
        """
        rrf_scores: dict[tuple[int, str], float] = {}
        stamped: dict[tuple[int, str], dict[str, Any]] = {}
        for kb, results in per_kb:
            for rank, r in enumerate(
                sorted(results, key=lambda x: -float(x.get("score") or 0.0)), 1
            ):
                key = (kb.id, str(r.get("chunk_id")))
                rrf_scores[key] = rrf_scores.get(key, 0.0) + 1.0 / (_GLOBAL_RRF_K + rank)
                item = dict(r)
                item["kb_id"] = kb.id
                item["kb_name"] = kb.name
                item["space_id"] = kb.space_id
                item["space_name"] = space_by_id[kb.space_id].name
                stamped[key] = item
        return sorted(
            stamped.values(),
            # 跨库分数不可比（不同 embedding/检索配置），平手（各库第一名）间
            # 不做分数 tie-break——窗口内顺序无语义，宁守标准 RRF 不引入伪精度
            key=lambda item: -rrf_scores[(item["kb_id"], str(item["chunk_id"]))],
        )

    @staticmethod
    def _filter_by_document_permission(
        merged: list[dict[str, Any]],
        hidden_by_space: dict[int, list[int]],
    ) -> list[dict[str, Any]]:
        """按预取的逐空间隐藏清单过滤（保序单遍，语义同单库路径的结果层过滤）。

        top_k 截断在过滤后执行：隐藏文档的 chunk 同样占据融合名次——与
        单库路径同向（宁少给不给错）。访客空间的清单已由 get_hidden_doc_ids_map
        按成员并集口径预取，此处只做纯过滤。
        """
        hidden_sets = {sid: set(ids) for sid, ids in hidden_by_space.items() if ids}
        if not hidden_sets:
            return merged
        return [
            r
            for r in merged
            if r.get("document_id")
            not in hidden_sets.get(r.get("space_id"), frozenset())
        ]
