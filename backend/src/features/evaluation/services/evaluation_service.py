"""
测评核心编排服务，负责测试集管理、异步执行、结果存储与人工评分。
"""
import asyncio
import hashlib
import json
import time
import traceback
from collections.abc import Awaitable, Callable
from typing import Any

from novamind.core.middleware.structured_logging import get_logger
from novamind.engines.eval import (
    ClaimDecomposer,
    EmbeddingEvaluator,
    GenerationEvaluator,
    RetrievalEvaluator,
)
from novamind.features.evaluation.exceptions import (
    EvaluationTaskNotCancellableError,
    EvaluationTaskNotComparableError,
    EvaluationTaskNotCompletedError,
    EvaluationTaskNotFoundError,
    EvaluationTaskPendingError,
    EvaluationTestSetNotFoundError,
    InvalidTestSetError,
)
from novamind.features.evaluation.models.evaluation_task import (
    EvaluationStatus,
)
from novamind.features.evaluation.repository.evaluation_repository import (
    EvaluationTaskRepository,
    EvaluationTestSetRepository,
)
from novamind.features.evaluation.schemas.evaluation_schema import (
    EvaluationConfig,
    TestCase,
    TestSet,
)
from novamind.features.evaluation.services.result_exporter import (
    result_to_csv,
    result_to_json_bytes,
)
from novamind.features.evaluation.services.retrieval_match import chunk_matches_expected
from novamind.features.evaluation.services.test_set_parser import parse_test_set
from novamind.features.knowledge_space.services.search_service import SearchService
from novamind.features.user.services.model_config_service import ModelConfigService
from novamind.shared.ai_models.base_model import BaseLLM
from novamind.shared.logging import Logger
from novamind.shared.prompts.prompt_manager import PromptManager
from novamind.shared.storage.minio_client import MinioClient
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

logger = get_logger(__name__)

# 宿主侧端口实例：PromptProvider 包 PromptManager；Logger 复用 structlog BoundLogger。
# 模块级构造一次，供所有后台评估任务注入 evaluator。
_HOST_PROMPT_PROVIDER: PromptManager = PromptManager()
_HOST_LOGGER: Logger = get_logger("evaluation.evaluators")

MAX_ERROR_LENGTH = 2000
EVALUATION_CONCURRENCY = 5


def _summarize_task_error(exc: BaseException) -> str:
    """底层异常 → 任务 error_message 摘要（截断 + 敏感面裁剪，保证非空）。

    - str 为空的异常（无消息抛出）回退异常类名，保证 error_message 非空，
      失败原因不再只存在于服务日志（L4 实测 error_message 为空的直接根因）；
    - SQLAlchemyError 按 N-04 同口径脱敏：SQL 语句与绑定参数不得进入任务
      记录（前端可见面），只保留异常类名——完整细节在服务日志 traceback。
    """
    if isinstance(exc, SQLAlchemyError):
        summary = f"数据库访问失败：{type(exc).__name__}"
    else:
        summary = str(exc).strip() or type(exc).__name__
    return summary[:MAX_ERROR_LENGTH]

# 注意：这是单 worker 进程内的 asyncio.Task 跟踪字典。
# 在多 worker（多进程）部署场景下，此字典无法跨 worker 共享任务状态。
# cancel_task() 已通过数据库状态标记实现了跨 worker 取消的优雅降级：
#   - 若目标 asyncio.Task 在当前 worker 内，直接 cancel()
#   - 若不在当前 worker，数据库 status 已标记为 CANCELLED，远端 worker 的
#     DB 检查点会自然停止任务
# 若需要跨 worker 共享任务进度/状态（如实时进度查询），需迁移至 Redis。
_running_tasks: dict[int, asyncio.Task] = {}


def _apply_expected_sources_benchmark(
    retrieval_result: dict[str, Any],
    chunk_list: list[dict[str, Any]],
    expected_sources: list[str],
) -> None:
    """用 expected_sources 硬基准覆盖检索命中指标（原地修改）。

    检索结果命中任一期望来源（chunk_id 或来源文档 document_id 相等）即计为
    命中；precision/首命中排名按硬基准重算，LLM 相关性判断明细
    （chunks_relevance）保留作对照。document_id 比对统一转字符串，
    兼容测试集里的整数/字符串写法。
    """
    expected = {str(s) for s in expected_sources}
    hit_positions = [i + 1 for i, chunk in enumerate(chunk_list) if chunk_matches_expected(chunk, expected)]
    retrieval_result["hit"] = bool(hit_positions)
    retrieval_result["precision_at_k"] = (
        round(len(hit_positions) / len(chunk_list), 4) if chunk_list else 0.0
    )
    retrieval_result["first_relevant_rank"] = hit_positions[0] if hit_positions else None
    retrieval_result["expected_sources"] = list(expected_sources)
    retrieval_result["benchmark"] = "expected_sources"


# 检索失败归因（批次 2 多级重放）：类别 → 逐条详情展示的处置建议。
# 判定链：权限旁路重放 → 扩窗重放 → 换模式重放 → ES 索引存在性直查。
RETRIEVAL_FAILURE_SUGGESTIONS = {
    "permission_boundary": "目标内容被知识库权限过滤（hidden_doc_ids）挡在检索之外——检查当前用户对该文档的可见性配置",
    "ranking_issue": "内容已召回但未进入返回窗口——建议开启 Rerank、调整检索权重或增大 top_k",
    "mode_mismatch": "内容可召回但当前检索模式不适合该类问题——建议切换 search_mode（见诊断明细中的可用模式）",
    "embedding_gap": "建议检查 embedding 模型对这类表述的适配性，或在文档中补充与问题相近的措辞",
    "index_missing": "文档可能未解析完成或未入索引，建议重新解析 / 重建索引",
}

# 换模式重放的候选顺序（hybrid 系优先，当前模式自动跳过）
_REPLAY_FALLBACK_MODES = ["content_hybrid", "question_hybrid", "all_hybrid", "content_bm25", "question_bm25"]

# 切分健康统计（批次 3，纯字符串统计零 LLM 成本）：
# 碎片阈值 50 字符——中文 50 字约 1-2 句，明显低于常规切分目标（200-500 字），
# 低于该量级的 chunk 几乎无法独立承载完整语义；只作命中样本的统计信号，不做硬判。
CHUNK_SHORT_LENGTH = 50
# 中英句末标点（切分边界信号：命中 chunk 以句中内容收尾提示边界切割）
_SENTENCE_END_CHARS = set("。！？；…!?;.")
# 报告级建议的保守提示线（批次 4）：信号占比超过线才进建议，宁缺勿滥——
# 30% 碎片/50% 无句末收尾意味着命中样本里近半数形态异常，远超正常切分的波动范围；
# 生成 5 分为 10 分制及格线（通用约定）。均为提示阈值而非硬判定。
_RECOMMEND_FRAGMENT_RATIO = 0.3
_RECOMMEND_UNTERMINATED_RATIO = 0.5
_RECOMMEND_LOW_GENERATION = 5.0

# 切分/生成侧建议文案（检索五类复用 RETRIEVAL_FAILURE_SUGGESTIONS）
_CHUNK_HEALTH_SUGGESTIONS = {
    "fragmentation": "命中结果中碎片 chunk 占比偏高——考虑增大切分块大小或改用语义切分策略",
    "boundary_cut": "命中结果中大量 chunk 以句中内容收尾——考虑按段落/句子边界切分，保留完整语义单元",
    "low_generation": "生成质量总体偏低——建议尝试更换 LLM 模型或核对检索上下文质量后再对比",
}


def _original_chunk_content(result: dict[str, Any]) -> str:
    """取命中结果的切分产物本体文本：有扩展元数据时取 retrieved_content。

    检索期扩展（句子窗口扩窗/父子回带）会把 content 替换成窗口/父块全文；
    切分质量分析、溯源对齐等场景关心的是被检索单元的原始文本。
    """
    expansion = (result.get("metadata") or {}).get("expansion") or {}
    retrieved = expansion.get("retrieved_content")
    if isinstance(retrieved, str) and retrieved:
        return retrieved
    return result.get("content", "")


def _compute_chunk_health(chunk_list: list[dict[str, Any]]) -> dict[str, int]:
    """统计命中 chunk 的切分健康度（按 chunk_id 去重）。

    统计对象是「切分产物本体」：检索期扩展命中（句子窗口扩窗/父子回带）的
    content 已被窗口/父块全文替换，直接统计会让碎片信号被扩窗掩盖——此处
    经 _original_chunk_content 还原原始命中文本再判定。

    Returns:
        {total_chunks, short_chunks, unterminated_chunks}：
        short = 长度低于 CHUNK_SHORT_LENGTH 的碎片信号；
        unterminated = 尾部无句末标点的切分边界信号（弱信号，仅统计不判定）。
    """
    unique: dict[str, dict[str, Any]] = {}
    for chunk in chunk_list:
        cid = str(chunk.get("chunk_id", ""))
        if cid and cid not in unique:
            unique[cid] = chunk
    short = sum(
        1 for c in unique.values()
        if len(_original_chunk_content(c)) < CHUNK_SHORT_LENGTH
    )
    unterminated = 0
    for c in unique.values():
        tail = _original_chunk_content(c).rstrip()
        if tail and tail[-1] not in _SENTENCE_END_CHARS:
            unterminated += 1
    return {
        "total_chunks": len(unique),
        "short_chunks": short,
        "unterminated_chunks": unterminated,
    }


def _build_hotspot_documents(details: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """重灾文档聚合（批次 E2）：失败用例涉及的来源文档计数 Top5。

    计数来源双通道：失败用例实际命中的 retrieved_chunks 文档（低质量内容源）
    与期望来源文档（覆盖缺口所指）。纯统计零 LLM。

    Returns:
        [{document_id, document_name, failure_count}]，按 failure_count 降序。
    """
    counter: dict[str, dict[str, Any]] = {}
    for d in details:
        doc_ids: set[str] = set()
        for chunk in d.get("retrieved_chunks", []) or []:
            doc_id = chunk.get("document_id")
            if doc_id is not None:
                doc_ids.add(str(doc_id))
        for source in (d.get("retrieval") or {}).get("expected_sources", []) or []:
            if str(source).isdigit():
                doc_ids.add(str(source))
        for doc_id in doc_ids:
            entry = counter.setdefault(doc_id, {"document_id": doc_id, "document_name": "", "failure_count": 0})
            entry["failure_count"] += 1
            name = next(
                (c.get("document_name") for c in d.get("retrieved_chunks", []) or [] if str(c.get("document_id")) == doc_id and c.get("document_name")),
                entry["document_name"],
            )
            if name:
                entry["document_name"] = name
    ranked = sorted(counter.values(), key=lambda e: e["failure_count"], reverse=True)
    return [{**e, "document_id": int(e["document_id"])} for e in ranked[:5]]


def _build_recommendations(
    details: list[dict[str, Any]],
    chunk_health: dict[str, int] | None,
    generation_summary: dict[str, Any],
) -> list[dict[str, Any]]:
    """聚合报告级诊断建议（批次 4 闭环行动腿）。

    三路来源，全部纯统计零 LLM：
    1. 逐条检索失败归因（批次 2）按类别分组计数，附涉及的期望来源文档；
    2. 切分健康信号（批次 3）超过保守提示线时给出切分策略建议；
    3. 生成质量低于及格线时给出模型侧建议。

    Returns:
        [{category, count, suggestion, targets}]，按 count 降序；
        空列表表示无需行动。
    """
    recommendations: list[dict[str, Any]] = []

    # 1) 检索失败归因分组（attribution 优先——批次 E1 起统一归因落该键，
    #    failure_diagnosis 为协程内旧落点，双读兼容）
    grouped: dict[str, dict[str, Any]] = {}
    for d in details:
        diag = d.get("attribution") or d.get("failure_diagnosis")
        if not diag:
            continue
        category = diag.get("category", "unknown")
        entry = grouped.setdefault(
            category, {"count": 0, "targets": [], "suggestion": diag.get("suggestion") or ""}
        )
        entry["count"] += 1
        for source in (d.get("retrieval") or {}).get("expected_sources", []):
            if source not in entry["targets"]:
                entry["targets"].append(source)
    for category, entry in grouped.items():
        recommendations.append(
            {
                "category": category,
                "count": entry["count"],
                "suggestion": entry["suggestion"]
                or RETRIEVAL_FAILURE_SUGGESTIONS.get(category, "结合诊断明细排查该类检索失败"),
                "targets": entry["targets"][:10],
            }
        )

    # 2) 切分健康信号（超过保守提示线才提示）
    if chunk_health and chunk_health.get("total_chunks"):
        total = chunk_health["total_chunks"]
        frag_ratio = chunk_health["short_chunks"] / total
        unterm_ratio = chunk_health["unterminated_chunks"] / total
        if frag_ratio >= _RECOMMEND_FRAGMENT_RATIO:
            recommendations.append(
                {
                    "category": "fragmentation",
                    "count": chunk_health["short_chunks"],
                    "suggestion": _CHUNK_HEALTH_SUGGESTIONS["fragmentation"],
                    "targets": [],
                }
            )
        if unterm_ratio >= _RECOMMEND_UNTERMINATED_RATIO:
            recommendations.append(
                {
                    "category": "boundary_cut",
                    "count": chunk_health["unterminated_chunks"],
                    "suggestion": _CHUNK_HEALTH_SUGGESTIONS["boundary_cut"],
                    "targets": [],
                }
            )

    # 3) 生成质量（有综合分且低于及格线）
    overall = generation_summary.get("overall")
    if isinstance(overall, (int, float)) and overall < _RECOMMEND_LOW_GENERATION:
        recommendations.append(
            {
                "category": "low_generation",
                "count": 1,
                "suggestion": _CHUNK_HEALTH_SUGGESTIONS["low_generation"],
                "targets": [],
            }
        )

    recommendations.sort(key=lambda r: r["count"], reverse=True)
    return recommendations


class EvaluationService:
    """测评编排服务"""

    def __init__(
        self,
        db: AsyncSession,
        retrieval_port: SearchService,
        model_config_service: ModelConfigService,
        minio_client: MinioClient,
        retrieval_factory: Callable[[AsyncSession], Awaitable[SearchService]],
        session_factory: Callable[[], Any],
    ):
        """注入请求级会话与检索/模型配置/MinIO 依赖；session_factory 与 retrieval_factory 供后台评估任务用独立会话装配检索服务。"""
        self.db = db
        self.test_set_repo = EvaluationTestSetRepository(db)
        self.task_repo = EvaluationTaskRepository(db)
        self.retrieval_port = retrieval_port
        self.model_config_service = model_config_service
        self.minio_client = minio_client
        self._retrieval_factory = retrieval_factory
        self._session_factory = session_factory

    # ========== 测试集管理 ==========

    async def create_test_set(
        self,
        space_id: int,
        kb_id: int,
        user_id: int,
        name: str,
        file_content: bytes,
        filename: str,
    ) -> Any:
        """解析上传文件、建测试集记录并上传 MinIO，返回含存储信息的 ORM 对象（含提交）。

        Args:
            space_id: 目标空间 ID。
            kb_id: 目标知识库 ID。
            user_id: 创建者用户 ID。
            name: 测试集展示名。
            file_content: 上传文件完整字节（json 或 csv）。
            filename: 原始文件名，扩展名决定解析方式。

        Returns:
            storage 已回填 MinIO 信息的测试集 ORM 对象（已 commit）。

        Raises:
            InvalidTestSetError: 文件格式不支持、编码错误或缺 question/expected_answer 字段。
        """
        test_set = parse_test_set(file_content, filename)
        total_cases = len(test_set.test_cases)
        file_hash = hashlib.sha256(file_content).hexdigest()
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "json"

        test_set_obj = await self.test_set_repo.create(
            space_id=space_id, kb_id=kb_id, creator_id=user_id,
            name=name, filename=filename, file_type=ext,
            file_size=len(file_content), file_hash=file_hash,
            storage={}, total_cases=total_cases,
        )

        upload_result = await self.minio_client.upload_document(
            space_id=space_id, kb_id=kb_id,
            document_id=test_set_obj.id,
            file_data=file_content, filename=filename, file_hash=file_hash,
        )
        test_set_obj.set_minio_info(
            bucket=upload_result["bucket"],
            object_name=upload_result["object_name"],
            etag=upload_result.get("etag"),
        )
        await self.db.commit()
        return test_set_obj

    async def get_test_set(self, test_set_id: int) -> Any | None:
        """按 ID 查测试集，不做知识库归属校验（内部使用）。

        Args:
            test_set_id: 测试集记录 ID。

        Returns:
            测试集 ORM 对象；不存在返回 None，对外路由须改用 get_test_set_by_kb。
        """
        return await self.test_set_repo.get_by_id(test_set_id)

    async def get_test_set_by_kb(self, test_set_id: int, space_id: int, kb_id: int) -> Any | None:
        """按 ID + 空间 + 知识库查测试集，供路由层归属校验。

        Args:
            test_set_id: 测试集记录 ID。
            space_id: 期望归属的空间 ID。
            kb_id: 期望归属的知识库 ID。

        Returns:
            三元组匹配返回 ORM 对象，否则返回 None（调用方转 404）。
        """
        return await self.test_set_repo.get_by_id_and_kb(test_set_id, space_id, kb_id)

    async def list_test_sets(
        self, space_id: int, kb_id: int, skip: int = 0, limit: int = 20
    ) -> tuple[list, int]:
        """分页列出知识库下测试集，返回记录列表与总数。

        Args:
            space_id: 空间 ID。
            kb_id: 知识库 ID。
            skip: 分页跳过条数。
            limit: 单页条数上限。

        Returns:
            (测试集 ORM 列表，总数) 二元组，列表按创建时间新到旧。
        """
        test_sets = await self.test_set_repo.list_by_kb(kb_id, space_id, skip, limit)
        total = await self.test_set_repo.count_by_kb(kb_id, space_id)
        return test_sets, total

    async def update_test_set(
        self, test_set_id: int, space_id: int, kb_id: int, name: str
    ) -> Any:
        """重命名测试集，不存在时抛 EvaluationTestSetNotFoundError（含提交）。

        Args:
            test_set_id: 测试集记录 ID。
            space_id: 归属校验用空间 ID。
            kb_id: 归属校验用知识库 ID。
            name: 新的测试集展示名。

        Returns:
            重命名后的测试集 ORM 对象（已 commit 并 refresh）。

        Raises:
            EvaluationTestSetNotFoundError: ID + 空间 + 知识库三元组无匹配记录。
        """
        test_set_obj = await self.test_set_repo.get_by_id_and_kb(test_set_id, space_id, kb_id)
        if not test_set_obj:
            raise EvaluationTestSetNotFoundError(test_set_id)
        test_set_obj.name = name
        await self.db.commit()
        await self.db.refresh(test_set_obj)
        return test_set_obj

    async def get_test_set_cases(
        self, test_set_id: int, space_id: int, kb_id: int
    ) -> tuple[Any, list[dict]] | None:
        """从 MinIO 下载并重新解析测试集，返回对象与用例列表；不存在时抛错。

        Args:
            test_set_id: 测试集记录 ID。
            space_id: 归属校验用空间 ID。
            kb_id: 归属校验用知识库 ID。

        Returns:
            (测试集 ORM 对象, 用例 dict 列表) 二元组；每条含 question 与 expected_answer。

        Raises:
            EvaluationTestSetNotFoundError: 测试集不存在或归属不匹配。
        """
        test_set_obj = await self.test_set_repo.get_by_id_and_kb(test_set_id, space_id, kb_id)
        if not test_set_obj:
            raise EvaluationTestSetNotFoundError(test_set_id)

        file_content = await self.minio_client.download_document(
            test_set_obj.get_minio_bucket(),
            test_set_obj.get_minio_object_name(),
        )
        test_set = parse_test_set(file_content, test_set_obj.filename)
        cases = [{"question": c.question, "expected_answer": c.expected_answer} for c in test_set.test_cases]
        return test_set_obj, cases

    # ========== QA → 测试集桥接（批次 3a） ==========

    async def create_test_set_from_cases(
        self,
        space_id: int,
        kb_id: int,
        user_id: int,
        name: str,
        cases: list[dict],
    ) -> Any:
        """用前端送来的 {question, expected_answer} 列表直接建测试集。

        生成 JSON 文件走同一 upload/持久化路径（与 create_test_set 产物同构，
        解析器/CSV 导出/前端零波及）；cases 校验复用 parse_test_set。
        """
        import json as _json

        if not cases:
            raise InvalidTestSetError("cases 不能为空")
        payload = {"test_cases": cases}
        content = _json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        # 先过解析器校验（question/expected_answer 非空等），不合规直接 422 语义
        parse_test_set(content, "cases.json")
        return await self.create_test_set(
            space_id=space_id, kb_id=kb_id, user_id=user_id,
            name=name, file_content=content, filename="cases.json",
        )

    async def append_cases_to_test_set(
        self,
        test_set_id: int,
        space_id: int,
        kb_id: int,
        cases: list[dict],
    ) -> Any:
        """追加用例进已有测试集（下载 → 追加 → 重上传 → 更新 total_cases）。

        并发 append 存在读改写竞态（低频管理操作，v1 接受）；追加后
        file_hash/file_size 同步刷新。
        """
        import hashlib as _hashlib
        import json as _json

        if not cases:
            raise InvalidTestSetError("cases 不能为空")

        test_set_obj = await self.test_set_repo.get_by_id_and_kb(test_set_id, space_id, kb_id)
        if not test_set_obj:
            raise EvaluationTestSetNotFoundError(test_set_id)

        file_content = await self.minio_client.download_document(
            test_set_obj.get_minio_bucket(),
            test_set_obj.get_minio_object_name(),
        )
        existing = parse_test_set(file_content, test_set_obj.filename)
        # 空字段显式校验（TestCase min_length=1 会抛 Pydantic ValidationError，
        # 转成 InvalidTestSetError 保持 422 语义一致）
        for i, c in enumerate(cases):
            if not str(c.get("question", "")).strip() or not str(c.get("expected_answer", "")).strip():
                raise InvalidTestSetError(f"第 {i + 1} 条用例缺少 question 或 expected_answer")
        new_cases = existing.test_cases + [
            TestCase(
                question=str(c.get("question", "")).strip(),
                expected_answer=str(c.get("expected_answer", "")).strip(),
            )
            for c in cases
        ]
        # 追加后整体再过一次解析校验（防空 question 混入）
        merged = TestSet(test_cases=new_cases)
        payload = {
            "test_cases": [
                {"question": c.question, "expected_answer": c.expected_answer}
                for c in merged.test_cases
            ]
        }
        content = _json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")

        file_hash = _hashlib.sha256(content).hexdigest()
        upload_result = await self.minio_client.upload_document(
            space_id=space_id, kb_id=kb_id,
            document_id=test_set_obj.id,
            file_data=content, filename=test_set_obj.filename, file_hash=file_hash,
        )
        test_set_obj.set_minio_info(
            bucket=upload_result["bucket"],
            object_name=upload_result["object_name"],
            etag=upload_result.get("etag"),
        )
        test_set_obj.total_cases = len(new_cases)
        test_set_obj.file_size = len(content)
        test_set_obj.file_hash = file_hash
        await self.db.commit()
        await self.db.refresh(test_set_obj)
        return test_set_obj

    async def delete_test_set(self, test_set_id: int) -> bool:
        """删除测试集及其任务的记录与 MinIO 文件；存在 PENDING/RUNNING 任务时拒绝。

        Args:
            test_set_id: 测试集记录 ID。

        Returns:
            是否删除了记录（先删库后清文件，文件清理失败仅告警不影响结果）。

        Raises:
            EvaluationTestSetNotFoundError: 测试集不存在。
            EvaluationTaskPendingError: 该测试集下仍有 PENDING 或 RUNNING 任务。
        """
        test_set_obj = await self.test_set_repo.get_by_id(test_set_id)
        if not test_set_obj:
            raise EvaluationTestSetNotFoundError(test_set_id)

        has_active = await self.test_set_repo.has_active_tasks(test_set_id)
        if has_active:
            raise EvaluationTaskPendingError(test_set_id)

        # 先保存 MinIO 信息，删除数据库记录后仍可用于清理文件
        bucket = test_set_obj.get_minio_bucket()
        object_name = test_set_obj.get_minio_object_name()

        tasks = await self.task_repo.list_by_test_set(test_set_id)
        task_result_files = []
        for task in tasks:
            tb = task.get_result_minio_bucket()
            to = task.get_result_minio_object_name()
            if tb and to:
                task_result_files.append((tb, to))

        # 先删数据库记录并 commit，确保不留孤儿记录
        result = await self.test_set_repo.delete(test_set_id)
        await self.db.commit()

        # 数据库删除成功后再清理 MinIO 文件，失败只记 warning
        if bucket and object_name:
            try:
                await self.minio_client.delete_document(bucket, object_name)
            except Exception as e:
                logger.warning("删除测试集文件失败（可后续手动清理）", test_set_id=test_set_id, error=str(e))

        for tb, to in task_result_files:
            try:
                await self.minio_client.delete_document(tb, to)
            except Exception as e:
                logger.warning("删除任务结果文件失败（可后续手动清理）", error=str(e))

        return result

    # ========== 测评任务管理 ==========

    async def create_task(
        self,
        test_set_id: int,
        user_id: int,
        name: str,
        config: dict | None = None,
    ) -> Any:
        """校验配置后创建 PENDING 任务并启动后台评估协程，协程结束自动清理跟踪表。

        Args:
            test_set_id: 关联的测试集 ID。
            user_id: 发起任务的用户 ID（决定默认模型解析）。
            name: 任务展示名。
            config: 可选测评参数 dict（模型名、开关项、top_k 等）；None 表示全默认。

        Returns:
            PENDING 状态的任务 ORM 对象（已 commit）；评估在后台异步执行。

        Raises:
            ValidationError: config 非空但未通过 EvaluationConfig 模型校验。
        """
        if config:
            EvaluationConfig(**config)

        task = await self.task_repo.create(
            test_set_id=test_set_id, user_id=user_id, name=name, config=config,
        )
        await self.db.commit()

        bg_task = asyncio.create_task(
            self._run_evaluation(task.id, user_id)
        )
        _running_tasks[task.id] = bg_task

        def _on_task_done(t: asyncio.Task, tid: int = task.id):
            _running_tasks.pop(tid, None)
            if t.cancelled():
                logger.info("测评任务被取消", task_id=tid)
            elif exc := t.exception():
                logger.error("测评后台任务异常退出", task_id=tid, error=str(exc))

        bg_task.add_done_callback(_on_task_done)

        return task

    async def get_task(self, task_id: int) -> Any | None:
        """按 ID 查测评任务，不做知识库归属校验（内部使用）。

        Args:
            task_id: 测评任务记录 ID。

        Returns:
            任务 ORM 对象（test_set 已预加载）；不存在返回 None。
        """
        return await self.task_repo.get_by_id(task_id)

    async def get_task_by_kb(self, task_id: int, space_id: int, kb_id: int) -> Any | None:
        """按 ID + 空间 + 知识库查任务，供路由层归属校验。

        Args:
            task_id: 测评任务记录 ID。
            space_id: 期望归属的空间 ID。
            kb_id: 期望归属的知识库 ID。

        Returns:
            全部匹配返回任务 ORM 对象，否则返回 None（调用方转 404）。
        """
        return await self.task_repo.get_by_id_and_kb(task_id, space_id, kb_id)

    async def list_tasks(
        self, space_id: int, kb_id: int, skip: int = 0, limit: int = 20, status: int | None = None
    ) -> tuple[list, int]:
        """分页列出知识库下任务，可按状态过滤，返回列表与总数。

        Args:
            space_id: 空间 ID。
            kb_id: 知识库 ID。
            skip: 分页跳过条数。
            limit: 单页条数上限。
            status: 可选，EvaluationStatus 整数状态过滤；None 表示不过滤。

        Returns:
            (任务 ORM 列表，总数) 二元组，列表按创建时间新到旧。
        """
        tasks = await self.task_repo.list_by_kb(kb_id, space_id, skip, limit, status=status)
        total = await self.task_repo.count_by_kb(kb_id, space_id, status=status)
        return tasks, total

    async def delete_task(self, task_id: int) -> bool:
        """删除非执行中任务的记录与结果文件，PENDING/RUNNING 状态拒绝删除。

        Args:
            task_id: 测评任务记录 ID。

        Returns:
            是否删除了记录（先删库后清文件，文件清理失败仅告警）。

        Raises:
            EvaluationTaskNotFoundError: 任务不存在。
            EvaluationTaskPendingError: 任务处于 PENDING 或 RUNNING 状态。
        """
        task = await self.task_repo.get_by_id(task_id)
        if not task:
            raise EvaluationTaskNotFoundError(task_id)
        if task.status in (EvaluationStatus.PENDING, EvaluationStatus.RUNNING):
            raise EvaluationTaskPendingError(task_id)

        # 先保存 MinIO 信息，删除数据库记录后仍可用于清理文件
        bucket = task.get_result_minio_bucket()
        object_name = task.get_result_minio_object_name()

        # 先删数据库记录并 commit，确保不留孤儿记录
        result = await self.task_repo.delete(task_id)
        await self.db.commit()

        # 数据库删除成功后再清理 MinIO 文件，失败只记 warning
        if bucket and object_name:
            try:
                await self.minio_client.delete_document(bucket, object_name)
            except Exception as e:
                logger.warning("删除任务结果文件失败（可后续手动清理）", task_id=task_id, error=str(e))

        return result

    async def cancel_task(self, task_id: int) -> Any:
        """取消任务：置 CANCELLED 并 cancel 本 worker 内协程，跨 worker 靠 DB 检查点停止。

        Args:
            task_id: 测评任务记录 ID。

        Returns:
            更新后的任务 ORM 对象（已 commit 并 refresh，error_message 置为用户取消）。

        Raises:
            EvaluationTaskNotFoundError: 任务不存在。
            EvaluationTaskNotCancellableError: 任务已处于终态（completed/failed/cancelled）。
        """
        task = await self.task_repo.get_by_id(task_id)
        if not task:
            raise EvaluationTaskNotFoundError(task_id)
        if task.status not in (EvaluationStatus.PENDING, EvaluationStatus.RUNNING):
            status_name = EvaluationStatus(task.status).name.lower()
            raise EvaluationTaskNotCancellableError(task_id, status_name)

        task.status = EvaluationStatus.CANCELLED
        task.error_message = "用户取消"
        await self.db.commit()
        await self.db.refresh(task)

        # 取消正在运行的 asyncio.Task（如果在本 worker 中）
        bg_task = _running_tasks.get(task_id)
        if bg_task and not bg_task.done():
            bg_task.cancel()
        else:
            # 多 worker 部署时，任务可能运行在其他 worker 上，
            # 此时数据库状态已标记为 CANCELLED，后台 worker 在下一个检查点会自然停止
            logger.info(
                "取消请求已记录，后台任务不在当前 worker（将在下一个检查点停止）",
                task_id=task_id,
            )

        return task

    async def get_task_progress(self, task_id: int) -> dict[str, Any] | None:
        """返回任务进度快照（状态与 current/total），任务不存在时抛错。

        Args:
            task_id: 测评任务记录 ID。

        Returns:
            含 task_id/status/current/total 的 dict；current/total 无进度记录时为 0。

        Raises:
            EvaluationTaskNotFoundError: 任务不存在。
        """
        task = await self.task_repo.get_by_id(task_id)
        if not task:
            raise EvaluationTaskNotFoundError(task_id)
        progress = task.progress or {}
        return {
            "task_id": task.id,
            "status": EvaluationStatus(task.status).name.lower(),
            "current": progress.get("current", 0),
            "total": progress.get("total", 0),
        }

    async def submit_human_scores(
        self, task_id: int, scores: list[dict[str, Any]]
    ) -> int:
        """按用例索引写入人工评分并重算均分，仅 COMPLETED 任务可评分。

        Args:
            task_id: 测评任务记录 ID。
            scores: 评分项列表，每项含 index（用例下标）、score 与可选 comment；越界下标静默跳过。

        Returns:
            实际写入的评分条数；结果文件下载失败时返回 0（不视为错误）。

        Raises:
            EvaluationTaskNotFoundError: 任务不存在。
            EvaluationTaskNotCompletedError: 任务未处于 COMPLETED 状态。
        """
        task = await self.task_repo.get_by_id(task_id)
        if not task:
            raise EvaluationTaskNotFoundError(task_id)
        if task.status != EvaluationStatus.COMPLETED:
            status_name = EvaluationStatus(task.status).name.lower()
            raise EvaluationTaskNotCompletedError(task_id, status_name)

        result_data = await self._download_task_result(task)
        if result_data is None:
            logger.error("提交人工评分时下载任务结果失败，可能为存储异常", task_id=task_id)
            return 0

        details = result_data.get("details", [])
        updated = 0
        for score_item in scores:
            index = score_item.get("index", -1)
            if 0 <= index < len(details):
                details[index]["human_score"] = score_item.get("score")
                details[index]["human_comment"] = score_item.get("comment")
                updated += 1

        result_data["details"] = details

        scored = [d for d in details if d.get("human_score") is not None]
        if scored:
            avg = sum(d["human_score"] for d in scored) / len(scored)
            result_data.setdefault("summary", {})["human_scores"] = {
                "scored_count": len(scored),
                "average": round(avg, 2),
            }

        await self._upload_task_result(task, result_data)
        await self.db.commit()
        return updated

    async def get_report(self, task_id: int) -> dict[str, Any] | None:
        """下载结果文件组装报告视图（汇总指标与逐条详情），任务不存在时抛错。

        Args:
            task_id: 测评任务记录 ID。

        Returns:
            报告视图 dict，含 task_id/name/status/total_cases/completed_cases/
            summary/details 七个键；无结果文件时 summary 与 details 均为空。

        Raises:
            EvaluationTaskNotFoundError: 任务不存在。
        """
        task = await self.task_repo.get_by_id(task_id)
        if not task:
            raise EvaluationTaskNotFoundError(task_id)

        result_data = await self._download_task_result(task)
        test_set_obj = task.test_set
        summary = (result_data or {}).get("summary", {})
        details = (result_data or {}).get("details", [])

        return {
            "task_id": task.id,
            "name": task.name,
            "status": EvaluationStatus(task.status).name.lower(),
            "total_cases": test_set_obj.total_cases if test_set_obj else 0,
            "completed_cases": summary.get("processed_cases", 0),
            "summary": summary,
            "details": details,
        }

    async def get_report_comparison(
        self, task_id: int, baseline_task_id: int, space_id: int, kb_id: int
    ) -> dict[str, Any]:
        """两次任务报告对比（批次 3b 回归对比）。

        - 校验：两任务同测试集且均 completed（不同集不可比，未完成无完整报告）
        - summary 逐项 delta
        - cases 按**归一化 question 文本 join**（不用 index——测试集可被追加，
          index 会漂移；归一化 = strip + 全部空白折叠为单空格，小写化）
        - cases 按 delta 降序（退化最明显的排前面）
        """
        current = await self.task_repo.get_by_id(task_id)
        baseline = await self.task_repo.get_by_id(baseline_task_id)
        if not current:
            raise EvaluationTaskNotFoundError(task_id)
        if not baseline:
            raise EvaluationTaskNotFoundError(baseline_task_id)
        # 归属校验：两任务都必须属于该 KB
        for t in (current, baseline):
            if t.test_set and (t.test_set.space_id != space_id or t.test_set.kb_id != kb_id):
                raise EvaluationTaskNotFoundError(t.id)
        if current.test_set_id != baseline.test_set_id:
            raise EvaluationTaskNotComparableError(task_id, baseline_task_id, "两次任务不在同一测试集上")
        for t in (current, baseline):
            if t.status != EvaluationStatus.COMPLETED:
                raise EvaluationTaskNotCompletedError(t.id, EvaluationStatus(t.status).name.lower())

        current_data = await self._download_task_result(current) or {}
        baseline_data = await self._download_task_result(baseline) or {}
        current_summary = current_data.get("summary", {})
        baseline_summary = baseline_data.get("summary", {})

        def _flatten_summary(s: dict[str, Any], prefix: str = "") -> dict[str, float | None]:
            flat: dict[str, float | None] = {}
            for key, value in s.items():
                if isinstance(value, dict):
                    flat.update(_flatten_summary(value, f"{prefix}{key}."))
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    flat[f"{prefix}{key}"] = float(value)
                # 非 None 标量（如 human_scores=None）不进对比
            return flat

        current_flat = _flatten_summary(current_summary)
        baseline_flat = _flatten_summary(baseline_summary)
        metric_keys = sorted(set(current_flat) | set(baseline_flat))
        metrics = [
            {
                "key": key,
                "baseline": baseline_flat.get(key),
                "current": current_flat.get(key),
                "delta": (
                    round(current_flat[key] - baseline_flat[key], 4)
                    if key in current_flat and key in baseline_flat
                    else None
                ),
            }
            for key in metric_keys
        ]

        # cases join：归一化 question → (baseline_case, current_case)
        def _norm_question(q: str) -> str:
            import re as _re

            return _re.sub(r"\s+", " ", (q or "").strip()).lower()

        baseline_by_q = {
            _norm_question(d.get("question", "")): d
            for d in baseline_data.get("details", [])
            if isinstance(d, dict)
        }
        current_by_q = {
            _norm_question(d.get("question", "")): d
            for d in current_data.get("details", [])
            if isinstance(d, dict)
        }

        def _case_overall_score(d: dict[str, Any]) -> float | None:
            """单用例综合分：generation_scores.overall 优先，缺失取各 generation 均值"""
            gs = d.get("generation_scores") or {}
            overall = gs.get("overall")
            if isinstance(overall, (int, float)):
                return round(float(overall), 2)
            vals = [
                float(v[0]) if isinstance(v, tuple) else float(v)
                for v in gs.values()
                if isinstance(v, (int, float))
                or (isinstance(v, tuple) and len(v) >= 1 and isinstance(v[0], (int, float)))
            ]
            return round(sum(vals) / len(vals), 2) if vals else None

        def _case_retrieval_score(d: dict[str, Any]) -> float | None:
            r = d.get("retrieval") or {}
            pr = r.get("precision_at_k")
            return float(pr) if isinstance(pr, (int, float)) else None

        case_items: list[dict[str, Any]] = []
        seen_questions: set[str] = set()
        for q, cur in current_by_q.items():
            base = baseline_by_q.get(q)
            cur_score = _case_overall_score(cur)
            base_score = _case_overall_score(base) if base else None
            cur_ret = _case_retrieval_score(cur)
            base_ret = _case_retrieval_score(base) if base else None
            delta = (
                round(cur_score - base_score, 2)
                if cur_score is not None and base_score is not None
                else None
            )
            seen_questions.add(q)
            case_items.append({
                "question": cur.get("question", ""),
                "status": ("error" if "error" in cur else "ok"),
                "baseline_score": base_score,
                "current_score": cur_score,
                "delta": delta,
                "baseline_retrieval": base_ret,
                "current_retrieval": cur_ret,
            })
        # 仅基线有的用例（被删除/解析失败）：标记 removed
        for q, base in baseline_by_q.items():
            if q in seen_questions:
                continue
            case_items.append({
                "question": base.get("question", ""),
                "status": "removed",
                "baseline_score": _case_overall_score(base),
                "current_score": None,
                "delta": None,
                "baseline_retrieval": _case_retrieval_score(base),
                "current_retrieval": None,
            })

        case_items.sort(key=lambda c: (c["delta"] is None, c["delta"]))

        return {
            "task_id": task_id,
            "baseline_task_id": baseline_task_id,
            "same_test_set": True,
            "metrics": metrics,
            "cases": case_items,
            "summary": {
                "improved": sum(1 for c in case_items if (c["delta"] or 0) > 0),
                "degraded": sum(1 for c in case_items if (c["delta"] or 0) < 0),
                "unchanged": sum(1 for c in case_items if c["delta"] == 0),
                "baseline_only": sum(1 for c in case_items if c["status"] == "removed"),
            },
        }

    async def export_result(self, task_id: int, format: str = "json") -> tuple[bytes, str] | None:
        """把任务结果导出为 JSON/CSV 字节与文件名，无结果文件时返回 None。

        Args:
            task_id: 测评任务记录 ID。
            format: 导出格式，json（默认）或 csv；csv 附 UTF-8 BOM 便于 Excel 打开。

        Returns:
            (文件字节, 文件名) 二元组；任务无结果文件返回 None。

        Raises:
            EvaluationTaskNotFoundError: 任务不存在。
        """
        task = await self.task_repo.get_by_id(task_id)
        if not task:
            raise EvaluationTaskNotFoundError(task_id)

        result_data = await self._download_task_result(task)
        if not result_data:
            return None

        task_name = task.name or f"task_{task_id}"

        if format == "csv":
            csv_content = result_to_csv(result_data)
            return csv_content.encode("utf-8-sig"), f"{task_name}.csv"
        else:
            json_bytes = result_to_json_bytes(result_data)
            return json_bytes, f"{task_name}.json"

    # ========== 异步执行 ==========

    async def _run_evaluation(self, task_id: int, user_id: int) -> None:
        """后台评估主流程：下载测试集 → 并发评估（限流+取消检查点）→ 汇总指标 → 结果上传 MinIO → 置 COMPLETED，异常标记 FAILED。"""
        async with self._session_factory() as session:
            task_repo = EvaluationTaskRepository(session)
            test_set_repo = EvaluationTestSetRepository(session)
            try:
                task = await task_repo.get_by_id(task_id)
                if not task or task.status == EvaluationStatus.CANCELLED:
                    return

                test_set_obj = await test_set_repo.get_by_id(task.test_set_id)
                if not test_set_obj:
                    return

                config = EvaluationConfig(**(task.config or {}))

                # 标记为 RUNNING
                await task_repo.update_status(task_id, EvaluationStatus.RUNNING)
                await task_repo.update_progress(task_id, {"current": 0, "total": 0})
                await session.commit()

                # 从 MinIO 下载测试集
                file_content = await self.minio_client.download_document(
                    test_set_obj.get_minio_bucket(),
                    test_set_obj.get_minio_object_name(),
                )
                test_set = parse_test_set(file_content, test_set_obj.filename)
                cases = [
                    {
                        "question": c.question,
                        "expected_answer": c.expected_answer,
                        "contexts": c.contexts,
                        "expected_sources": c.expected_sources,
                    }
                    for c in test_set.test_cases
                ]

                await task_repo.update_progress(task_id, {"current": 0, "total": len(cases)})
                await session.commit()

                # chunk 溯源映射（批次 3）：doc_id → 文件名，报告召回结果标注来源文档。
                # R2 防环细则：读对方数据走对方 models 直查，不 import repository 内部。
                doc_names: dict[int, str] = {}
                try:
                    from novamind.features.knowledge_space.models.document import Document

                    rows = await session.execute(
                        select(Document.id, Document.filename).where(
                            Document.kb_id == test_set_obj.kb_id,
                            Document.deleted_at.is_(None),
                        )
                    )
                    doc_names = {row_id: name for row_id, name in rows.all()}
                except Exception as e:
                    logger.warning("加载文档名映射失败（溯源降级为仅 chunk_id）", kb_id=test_set_obj.kb_id, error=str(e))

                # 创建评估器
                # 模型客户端解析必须用后台独立会话的 ModelConfigService：
                # 本协程在 HTTP 请求结束后运行，self.model_config_service 绑定的
                # 请求级 session 已随 get_db 关闭——复用它会撞 prepared/closed
                # session（真实跑批验证抓到的存量 bug，任务恒 FAILED）。
                bg_model_config_service = ModelConfigService(session)
                llm_client, resolved_llm_model = await self._get_llm_client(
                    user_id, config.llm_model, model_config_service=bg_model_config_service,
                )
                embedding_client, resolved_embedding_model = await self._get_embedding_client(
                    user_id, config.embedding_model, model_config_service=bg_model_config_service,
                )

                # 客户端不可用时直接失败
                if llm_client is None and embedding_client is None:
                    raise RuntimeError(f"无法获取 LLM 和 Embedding 客户端，测评任务 {task_id} 无法执行")

                # 严格模式：任一客户端缺失/解析失败即任务失败暴露，
                # 不做「部分维度跳过」的静默降级
                if llm_client is None or embedding_client is None:
                    missing = []
                    if llm_client is None:
                        missing.append(f"LLM（config.llm_model={config.llm_model!r}）")
                    if embedding_client is None:
                        missing.append(f"Embedding（config.embedding_model={config.embedding_model!r}）")
                    raise RuntimeError(
                        f"测评任务 {task_id} 模型客户端不可用：{ '、'.join(missing) }。"
                        "请在创建测评任务时显式选择 LLM 与 Embedding 模型"
                    )

                # kb-ops backlog：共享级 bg_retrieval_port 与串行锁已删——每协程
                # 在 evaluate_case 内用自己的 session_factory/retrieval_factory
                # 装配独立会话与检索端口（见下方注释），跨协程零 DB 共享。

                # 回写实际使用的模型名
                config_changed = False
                if resolved_llm_model and config.llm_model != resolved_llm_model:
                    config.llm_model = resolved_llm_model
                    config_changed = True
                if resolved_embedding_model and config.embedding_model != resolved_embedding_model:
                    config.embedding_model = resolved_embedding_model
                    config_changed = True
                if config_changed:
                    task.config = config.model_dump()
                    flag_modified(task, "config")
                    await session.flush()

                # evaluator 注入宿主侧 PromptProvider + Logger 端口（切断引擎 -> 宿主 prompt/log 导入边）
                embedding_eval = EmbeddingEvaluator(embedding_client) if embedding_client else None
                claim_decomposer = (
                    ClaimDecomposer(
                        llm_client,
                        prompt_provider=_HOST_PROMPT_PROVIDER,
                        logger=_HOST_LOGGER,
                    )
                    if llm_client
                    else None
                )

                retrieval_evaluator = RetrievalEvaluator(
                    llm_client=llm_client, embedding_evaluator=embedding_eval,
                    prompt_provider=_HOST_PROMPT_PROVIDER, logger=_HOST_LOGGER,
                )
                generation_evaluator = GenerationEvaluator(
                    llm_client=llm_client, embedding_evaluator=embedding_eval,
                    claim_decomposer=claim_decomposer,
                    prompt_provider=_HOST_PROMPT_PROVIDER, logger=_HOST_LOGGER,
                )

                # 并发评估（kb-ops backlog：每协程独立 session + 独立检索端口，
                # 恢复 EVALUATION_CONCURRENCY 真并发——此前共享单 session 任何
                # 并发路径都撞 aiomysql 连接，被迫全局串行锁。每协程用自己的
                # 短会话后互不干扰；进度写仍走主 session 的 as_completed 消费
                # 循环（单点消费天然无并发）。
                start_time = time.time()
                semaphore = asyncio.Semaphore(EVALUATION_CONCURRENCY)
                cancel_event = asyncio.Event()

                async def evaluate_case(i: int, case: dict) -> tuple[int, dict]:
                    async with semaphore:
                        if cancel_event.is_set():
                            return i, {"index": i, "question": case["question"],
                                       "expected_answer": case["expected_answer"], "cancelled": True}
                        # 每协程独立会话与检索端口：session_factory 造短会话、
                        # retrieval_factory 在其上装配 SearchService——协程内
                        # 所有 DB 访问（embedding 凭证查询/权限过滤）都绑这个
                        # 会话，跨协程零共享，aiomysql 连接竞争消失。
                        try:
                            async with self._session_factory() as case_session:
                                case_retrieval = await self._retrieval_factory(case_session)
                                detail = await self._evaluate_single_case(
                                    index=i, question=case["question"],
                                    expected_answer=case["expected_answer"],
                                    contexts=case.get("contexts") or [],
                                    expected_sources=case.get("expected_sources") or [],
                                    doc_names=doc_names,
                                    test_set_obj=test_set_obj, config=config,
                                    retrieval_evaluator=retrieval_evaluator,
                                    generation_evaluator=generation_evaluator,
                                    embedding_evaluator=embedding_eval,
                                    llm_client=llm_client, user_id=user_id,
                                    retrieval_port=case_retrieval,
                                )
                            return i, detail
                        except Exception as e:
                            logger.error("测试用例评估失败", index=i, error=str(e))
                            return i, {"index": i, "question": case["question"],
                                       "expected_answer": case["expected_answer"], "error": str(e)}

                coros = [evaluate_case(i, case) for i, case in enumerate(cases)]
                details = []
                completed = 0
                commit_interval = 5

                for coro in asyncio.as_completed(coros):
                    i, detail = await coro
                    details.append(detail)
                    completed += 1
                    if completed % commit_interval == 0:
                        # 进度写在主 session 的消费循环里：协程已各自持独立会话，
                        # 主会话此刻无其他使用者，无需加锁。
                        await task_repo.update_progress(task_id, {"current": completed, "total": len(cases)})
                        await session.commit()

                # as_completed 返回顺序不确定，按 index 排序
                details.sort(key=lambda d: d.get("index", 0))

                # 实际完成的用例数（用于取消时进度一致性）
                actual_completed = completed

                # ---- 检查点：所有 case 完成后、汇总计算前 ----
                task = await task_repo.get_by_id(task_id)
                if task and task.status == EvaluationStatus.CANCELLED:
                    logger.info("测评任务已取消（汇总前）", task_id=task_id)
                    await task_repo.update_progress(task_id, {"current": actual_completed, "total": len(cases)})
                    await session.commit()
                    return

                # 更新最终进度
                successful = [d for d in details if "cancelled" not in d and "error" not in d]
                await task_repo.update_progress(task_id, {"current": len(details), "total": len(cases)})

                elapsed = round(time.time() - start_time, 1)

                # gold 模式用例（自带参考资料跳过检索）不参与检索指标平均，
                # 否则 skipped 占位的 precision=0/hit=False 会稀释汇总
                retrieval_results = [
                    d.get("retrieval", {})
                    for d in details
                    if "cancelled" not in d and "error" not in d
                    and not d.get("retrieval", {}).get("skipped")
                ]
                gold_case_count = sum(1 for d in details if d.get("gold_mode") and "cancelled" not in d and "error" not in d)

                retrieval_summary = RetrievalEvaluator.compute_aggregate_metrics(
                    retrieval_results, enable_mrr=config.enable_mrr,
                )
                if gold_case_count:
                    retrieval_summary["gold_cases"] = gold_case_count
                    retrieval_summary["retrieved_cases"] = len(retrieval_results)

                # 切分健康统计（批次 3）：跨用例按 chunk_id 去重的命中样本
                hit_chunks = [
                    c
                    for d in details
                    if "cancelled" not in d and "error" not in d and not d.get("gold_mode")
                    for c in d.get("retrieved_chunks", [])
                ]
                chunk_health = _compute_chunk_health(hit_chunks) if hit_chunks else None

                gen_scores = {"faithfulness": [], "answer_relevance": [], "correctness": [], "quality": []}
                for d in details:
                    gs = d.get("generation_scores", {})
                    for key in gen_scores:
                        val = gs.get(key)
                        if isinstance(val, tuple):
                            val = val[0]
                        if isinstance(val, (int, float)):
                            gen_scores[key].append(val)

                generation_summary = {}
                for key, scores in gen_scores.items():
                    if scores:
                        generation_summary[key] = round(sum(scores) / len(scores), 1)
                if generation_summary:
                    all_scores = [v for v in generation_summary.values() if isinstance(v, (int, float))]
                    generation_summary["overall"] = round(sum(all_scores) / len(all_scores), 1) if all_scores else 0

                end_to_end = {}
                if config.enable_context_precision:
                    cp_values = [d.get("end_to_end", {}).get("context_precision") for d in details if "cancelled" not in d and "error" not in d]
                    cp_values = [v for v in cp_values if v is not None]
                    end_to_end["context_precision"] = round(sum(cp_values) / len(cp_values), 4) if cp_values else None
                if config.enable_answer_similarity and embedding_eval:
                    sim_values = [d.get("end_to_end", {}).get("answer_similarity") for d in details if "cancelled" not in d and "error" not in d]
                    sim_values = [v for v in sim_values if v is not None]
                    end_to_end["answer_similarity"] = round(sum(sim_values) / len(sim_values), 4) if sim_values else None

                # 归因分析（批次 E1）：失败用例判根因（miss 协程内已判的复用，
                # 生成侧在此补判），汇总五阶段分布
                attribution_summary = None
                if config.enable_attribution:
                    attribution_summary = await self._run_attribution(
                        details=details,
                        cases=cases,
                        test_set_obj=test_set_obj,
                        config=config,
                        user_id=user_id,
                        session=session,
                        llm_client=llm_client,
                    )

                result_data = {
                    "summary": {
                        "total_cases": len(cases),
                        "processed_cases": len(details),
                        "successful_cases": len(successful),
                        "retrieval": retrieval_summary,
                        "generation": generation_summary,
                        "end_to_end": end_to_end,
                        "human_scores": None,
                        "elapsed_seconds": elapsed,
                        # 切分健康（批次 3）：命中样本的碎片/边界信号，None = 无检索样本
                        "chunk_health": chunk_health,
                        # 报告级诊断建议（批次 4）：归因分组/切分信号/生成低分，空表 = 无需行动
                        "recommendations": _build_recommendations(
                            [d for d in details if "cancelled" not in d and "error" not in d],
                            chunk_health,
                            generation_summary,
                        ),
                    },
                    "details": details,
                }
                if attribution_summary:
                    result_data["summary"]["attribution"] = attribution_summary

                # ---- 检查点：汇总计算后、MinIO 上传前 ----
                task = await task_repo.get_by_id(task_id)
                if task and task.status == EvaluationStatus.CANCELLED:
                    logger.info("测评任务已取消（上传前）", task_id=task_id)
                    await task_repo.update_progress(task_id, {"current": actual_completed, "total": len(cases)})
                    await session.commit()
                    return

                result_bytes = result_to_json_bytes(result_data)
                result_hash = hashlib.sha256(result_bytes).hexdigest()

                upload_result = await self.minio_client.upload_document(
                    space_id=test_set_obj.space_id, kb_id=test_set_obj.kb_id,
                    document_id=task.id, file_data=result_bytes,
                    filename="result.json", file_hash=result_hash,
                )

                task.set_result_minio_info(
                    bucket=upload_result["bucket"],
                    object_name=upload_result["object_name"],
                    etag=upload_result.get("etag"),
                )
                flag_modified(task, "result_storage")

                # ---- 检查点：MinIO 上传后、最终状态更新前 ----
                task = await task_repo.get_by_id(task_id)
                if task and task.status == EvaluationStatus.CANCELLED:
                    logger.info("测评任务已取消（状态更新前）", task_id=task_id)
                    await session.commit()
                    return

                await task_repo.update_status(task_id, EvaluationStatus.COMPLETED)
                await session.commit()

                logger.info("测评任务完成", task_id=task_id, elapsed=elapsed)

            except Exception as e:
                tb = traceback.format_exc()
                logger.error("测评任务执行失败", task_id=task_id, error=str(e), traceback=tb)
                error_msg = _summarize_task_error(e)
                try:
                    t = await task_repo.get_by_id(task_id)
                    if t and t.status != EvaluationStatus.CANCELLED:
                        await task_repo.update_error(task_id, error_msg)
                    await session.commit()
                except Exception as e2:
                    # 落库失败常见于 session 已被底层异常破坏（pending rollback）：
                    # 回滚后重写一次，避免任务停留 RUNNING 且 error_message 为空
                    logger.error("更新错误状态失败，回滚后重试", task_id=task_id, error=str(e2))
                    try:
                        await session.rollback()
                        t = await task_repo.get_by_id(task_id)
                        if t and t.status != EvaluationStatus.CANCELLED:
                            await task_repo.update_error(task_id, error_msg)
                        await session.commit()
                    except Exception as e3:
                        logger.error(
                            "错误状态重写仍失败（任务状态由恢复扫描兜底）",
                            task_id=task_id, error=str(e3),
                        )

    async def _replay_search(
        self,
        svc: SearchService,
        test_set_obj: Any,
        user_id: int,
        question: str,
        config: EvaluationConfig,
        *,
        mode: str | None = None,
        top_k: int | None = None,
        threshold: float | None = None,
        bypass: bool = False,
    ) -> list[dict[str, Any]]:
        """归因重放：按给定变体参数重放一次检索，返回结果列表。

        变量隔离——未指定的参数沿用任务配置原值；threshold 改 0 表示
        「探测能否召回」而不受分数阈值干扰。
        """
        from novamind.features.knowledge_space.schemas.search_schema import (
            SearchMode,
            SearchRequest,
        )

        request = SearchRequest(
            query=question,
            search_mode=SearchMode(mode or config.search_mode),
            top_k=top_k or config.top_k,
            score_threshold=config.score_threshold if threshold is None else threshold,
        )
        result = await svc.search(
            space_id=test_set_obj.space_id,
            kb_id=test_set_obj.kb_id,
            user_id=user_id,
            request=request,
            bypass_document_permission=bypass,
        )
        return result.get("results", []) or []

    async def _diagnose_retrieval_failure(
        self,
        *,
        question: str,
        expected_sources: list[str],
        test_set_obj: Any,
        config: EvaluationConfig,
        user_id: int,
        svc: SearchService,
        es_client: Any = None,
    ) -> dict[str, Any] | None:
        """多级重放归因（薄委托）：判定逻辑统一在 AttributionAnalyzer。

        判定链（逐级排除，命中即返回）：L0 权限 → L1 排序 → L2 模式 →
        Q3 归一化重搜 → L3 索引直查（在索引 → embedding_gap；不在 →
        P1/P4 解析任务判定）→ Q2 超范围 → S1 源数据缺失兜底。

        Args:
            es_client: 测试注入用；缺省经 shared 工厂懒加载真实 ES 客户端。

        Returns:
            {stage, category, evidence, confidence, suggestion}；全程异常安全，
            任何一步失败只记 warning 并返回 None，绝不影响用例评估本身。
        """
        from novamind.features.evaluation.services.attribution_analyzer import (
            AttributionAnalyzer,
        )

        analyzer = AttributionAnalyzer(svc=svc, es_client=es_client)
        try:
            return await analyzer._diagnose_miss(
                {"question": question, "retrieval": {"hit": False}},
                {"expected_sources": expected_sources},
                test_set_obj,
                config,
                user_id,
            )
        except Exception as e:
            # 旧契约保持：诊断全程异常安全，失败返回 None 不影响用例评估
            logger.warning(
                "检索失败归因诊断异常（跳过）", question=question[:50], error=str(e)
            )
            return None

    async def _run_attribution(
        self,
        *,
        details: list[dict[str, Any]],
        cases: list[dict[str, Any]],
        test_set_obj: Any,
        config: EvaluationConfig,
        user_id: int,
        session: Any,
        llm_client: Any = None,
    ) -> dict[str, Any] | None:
        """汇总段归因（批次 E1）：失败用例统一判根因并聚合五阶段分布。

        miss 用例的检索侧判定已在协程内完成（failure_diagnosis，重放成本
        已付），此处只补 stage 映射；生成侧失败与无硬基准 miss 在此补判。

        Returns:
            {attributed_cases, by_stage, by_category, deep_checked}；无可归因
            用例时 None（summary 不带 attribution 键）。
        """
        from novamind.features.evaluation.services.attribution_analyzer import (
            ATTR_STAGE_BY_CATEGORY,
            AttributionAnalyzer,
        )

        analyzer = AttributionAnalyzer(
            svc=await self._retrieval_factory(session),
            session=session,
            llm_client=llm_client,
        )
        by_stage: dict[str, int] = {}
        by_category: dict[str, int] = {}
        attributed = 0
        for detail in details:
            if "error" in detail or "cancelled" in detail:
                continue
            fd = detail.get("failure_diagnosis")
            if fd:
                # 协程内已判（miss 重放）——补 stage 复用，不重放
                attr = {**fd, "stage": ATTR_STAGE_BY_CATEGORY.get(fd.get("category", ""), "?")}
            else:
                idx = detail.get("index")
                raw = cases[idx] if isinstance(idx, int) and 0 <= idx < len(cases) else {}
                attr = await analyzer.diagnose_case(
                    case_detail=detail,
                    raw_case=raw,
                    test_set_obj=test_set_obj,
                    config=config,
                    user_id=user_id,
                )
            if not attr:
                continue
            detail["attribution"] = attr
            attributed += 1
            by_stage[attr["stage"]] = by_stage.get(attr["stage"], 0) + 1
            by_category[attr["category"]] = by_category.get(attr["category"], 0) + 1
        if not attributed:
            return None
        return {
            "attributed_cases": attributed,
            "by_stage": by_stage,
            "by_category": by_category,
            # 重灾文档（批次 E2）：失败用例涉及的来源文档计数 Top5，处置定位用
            "hotspot_documents": _build_hotspot_documents(
                [d for d in details if d.get("attribution")]
            ),
            "deep_checked": bool(config.attribution_deep_check),
        }

    async def _evaluate_single_case(
        self,
        index: int,
        question: str,
        expected_answer: str,
        test_set_obj: Any,
        config: EvaluationConfig,
        retrieval_evaluator: RetrievalEvaluator,
        generation_evaluator: GenerationEvaluator,
        embedding_evaluator: EmbeddingEvaluator | None,
        llm_client: BaseLLM | None,
        user_id: int,
        retrieval_port: SearchService | None = None,
        contexts: list[str] | None = None,
        expected_sources: list[str] | None = None,
        doc_names: dict[int, str] | None = None,
    ) -> dict[str, Any]:
        """评估单条用例：检索 → 检索指标 → 按配置生成回答 → 生成质量评分 → 端到端指标，返回逐条详情。

        用例自带 contexts（gold contexts）时跳过检索，直接以自带资料为上下文——
        用于隔离生成能力与检索能力；检索类指标记 skipped 不参与汇总。
        用例提供 expected_sources 时，hit/precision/首命中排名按硬基准计算
        （命中任一期望来源即命中），LLM 相关性判断明细保留作对照。
        """
        contexts = contexts or []
        expected_sources = expected_sources or []
        doc_names = doc_names or {}
        detail: dict[str, Any] = {
            "index": index, "question": question, "expected_answer": expected_answer,
        }

        if contexts:
            chunk_list = [
                {"chunk_id": f"gold_{i}", "content": content, "score": 1.0}
                for i, content in enumerate(contexts)
            ]
            detail["retrieved_chunks"] = chunk_list
            detail["gold_mode"] = True
            detail["retrieval"] = {"skipped": True, "reason": "自带参考资料，跳过检索"}
            chunks = chunk_list
        else:
            from novamind.features.knowledge_space.schemas.search_schema import (
                SearchMode,
                SearchRequest,
            )

            search_request = SearchRequest(
                query=question,
                search_mode=SearchMode(config.search_mode),
                top_k=config.top_k,
                score_threshold=config.score_threshold,
            )
            svc = retrieval_port or self.retrieval_port
            search_result = await svc.search(
                space_id=test_set_obj.space_id, kb_id=test_set_obj.kb_id,
                user_id=user_id, request=search_request,
            )

            chunks = search_result.get("results", [])
            chunk_list = [
                {
                    "chunk_id": c.get("chunk_id", ""),
                    # 检索期扩展命中（句子窗口扩窗/父子回带）的 content 已是窗口/
                    # 父块全文——切分健康统计的对象是「切分产物本体」，须取
                    # retrieved_content（原始命中块），否则碎片信号被扩窗掩盖。
                    "content": _original_chunk_content(c),
                    "score": c.get("score", 0),
                    # 硬基准（expected_sources）按 document_id 比对需要此字段
                    "document_id": c.get("document_id"),
                    # chunk 溯源（批次 3）：命中结果标注来源文档名
                    "document_name": doc_names.get(c.get("document_id")),
                }
                for c in chunks
            ]
            detail["retrieved_chunks"] = chunk_list

            retrieval_result = await retrieval_evaluator.evaluate(
                question=question, chunks=chunk_list,
                strategy=config.retrieval_relevance_strategy,
            )
            if expected_sources:
                _apply_expected_sources_benchmark(retrieval_result, chunk_list, expected_sources)
            detail["retrieval"] = retrieval_result

            # 硬基准 miss 时多级重放归因（批次 2）：定位排序/模式/权限/索引环节
            if expected_sources and not retrieval_result.get("hit"):
                diagnosis = await self._diagnose_retrieval_failure(
                    question=question,
                    expected_sources=expected_sources,
                    test_set_obj=test_set_obj,
                    config=config,
                    user_id=user_id,
                    svc=svc,
                )
                if diagnosis:
                    detail["failure_diagnosis"] = diagnosis

        generated_answer = None
        if config.enable_generation:
            generated_answer = await self._generate_answer(
                question=question, chunks=chunk_list, llm_client=llm_client,
            )
            detail["generated_answer"] = generated_answer

        if generated_answer and config.scoring_dimensions:
            gen_scores = await generation_evaluator.evaluate(
                question=question, expected_answer=expected_answer,
                generated_answer=generated_answer, context_chunks=chunk_list,
                config=config.model_dump(),
            )
            detail["generation_scores"] = gen_scores

        end_to_end = {}
        if config.enable_context_precision and not contexts:
            end_to_end["context_precision"] = retrieval_result.get("precision_at_k")

        if config.enable_context_recall:
            cr_result = await retrieval_evaluator.evaluate_context_recall(
                question=question, expected_answer=expected_answer,
                chunks=chunk_list, strategy=config.retrieval_relevance_strategy,
            )
            end_to_end["context_recall"] = cr_result.get("context_recall") if cr_result else None

        if config.enable_answer_similarity and embedding_evaluator and generated_answer:
            sim = await embedding_evaluator.compute_similarity(generated_answer, expected_answer)
            end_to_end["answer_similarity"] = round(sim, 4)

        detail["end_to_end"] = end_to_end
        detail["human_score"] = None
        detail["human_comment"] = None
        return detail

    # ========== MinIO 辅助方法 ==========

    async def _download_task_result(self, task: Any) -> dict[str, Any] | None:
        """下载并反序列化任务结果 JSON，无存储信息或失败时返回 None。"""
        bucket = task.get_result_minio_bucket()
        object_name = task.get_result_minio_object_name()
        if not bucket or not object_name:
            return None
        try:
            content = await self.minio_client.download_document(bucket, object_name)
            return json.loads(content.decode("utf-8"))
        except Exception as e:
            logger.error("下载任务结果失败（MinIO 异常）", task_id=task.id, error=str(e))
            return None

    async def _upload_task_result(self, task: Any, result_data: dict[str, Any]) -> None:
        """序列化结果上传 MinIO 并回写 result_storage（flag_modified 强制脏标记）。"""
        test_set_obj = task.test_set
        result_bytes = result_to_json_bytes(result_data)
        result_hash = hashlib.sha256(result_bytes).hexdigest()

        upload_result = await self.minio_client.upload_document(
            space_id=test_set_obj.space_id, kb_id=test_set_obj.kb_id,
            document_id=task.id, file_data=result_bytes,
            filename="result.json", file_hash=result_hash,
        )
        task.set_result_minio_info(
            bucket=upload_result["bucket"],
            object_name=upload_result["object_name"],
            etag=upload_result.get("etag"),
        )
        flag_modified(task, "result_storage")

    async def _delete_task_result_file(self, task: Any) -> None:
        """删除任务结果文件，失败仅记 warning 不抛出。"""
        bucket = task.get_result_minio_bucket()
        object_name = task.get_result_minio_object_name()
        if bucket and object_name:
            try:
                await self.minio_client.delete_document(bucket, object_name)
            except Exception as e:
                logger.warning("删除结果文件失败", task_id=task.id, error=str(e))

    # ========== LLM / Embedding 客户端 ==========

    async def _generate_answer(
        self,
        question: str,
        chunks: list[dict[str, Any]],
        llm_client: BaseLLM | None = None,
    ) -> str | None:
        """基于检索片段拼接上下文生成回答，LLM 缺失或调用失败时返回 None。"""
        if not llm_client:
            return None

        context_text = "\n\n".join(
            f"[{i + 1}] {c.get('content', '')}" for i, c in enumerate(chunks)
        )
        prompt = _HOST_PROMPT_PROVIDER.format(
            "eval_generate_answer",
            context_text=context_text,
            question=question,
        )

        try:
            return await llm_client.generate_text(prompt=prompt, max_tokens=1024, temperature=0.3)
        except Exception as e:
            logger.warning("生成回答失败", error=str(e))
            return None

    async def _get_llm_client(
        self, user_id: int, model: str | None = None, *, model_config_service=None,
    ) -> tuple:
        """按指定模型或用户默认配置解析 LLM 客户端，失败返回 (None, None)。

        Args:
            model_config_service: 后台协程须传入独立会话构造的实例；None 用请求级
                self.model_config_service（仅请求上下文安全）。
        """
        mcs = model_config_service or self.model_config_service
        try:
            # 严格模式：只解析显式配置的模型，不回落用户默认（缺失由调用方
            # 统一判 None 后任务失败暴露）
            client, resolved = await mcs.resolve_llm_with_model(user_id, model)
            return (client, resolved)
        except Exception as e:
            logger.warning("获取 LLM 客户端失败", error=str(e))
            return (None, None)

    async def _get_embedding_client(
        self, user_id: int, model: str | None = None, *, model_config_service=None,
    ) -> tuple:
        """按显式配置的模型解析 Embedding 客户端，失败/未配置返回 (None, None)。

        严格模式：不回落用户默认（缺失由调用方统一判 None 后任务失败暴露）。

        Args:
            model_config_service: 后台协程须传入独立会话构造的实例（同 _get_llm_client）。
        """
        mcs = model_config_service or self.model_config_service
        try:
            if model:
                client = await mcs.get_embedding_client_by_model(user_id, model)
                return (client, model)
            return (None, None)
        except Exception as e:
            logger.warning("获取 Embedding 客户端失败", error=str(e))
            return (None, None)
            return (None, None)

    # ========== 孤儿任务恢复 ==========

    @staticmethod
    async def recover_orphan_tasks() -> int:
        """恢复超时的 PENDING 和 RUNNING 任务（启动时调用）"""
        from novamind.core.database.database import get_db_session
        recovered = 0
        async with get_db_session() as session:
            task_repo = EvaluationTaskRepository(session)
            try:
                orphans = await task_repo.get_orphan_tasks(pending_timeout_minutes=10, running_timeout_minutes=30)
                for task in orphans:
                    task.status = EvaluationStatus.FAILED
                    task.error_message = "任务因服务重启被中断"
                    recovered += 1
                    logger.info("恢复孤儿任务", task_id=task.id)
                if orphans:
                    await session.commit()
            except Exception as e:
                logger.error("恢复孤儿任务失败", error=str(e), recovered=recovered)
        return recovered
