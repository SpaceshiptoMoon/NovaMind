"""文档查询服务：读取、下载（MinIO 预签名）、ES 分块分页与级联删除（DB + ES 分块 + MinIO 文件 + 失效搜索缓存）。

构造契约 (session, minio_client, es_client)：查询/下载/删除不触碰模型配置；任务编排、上传、管道执行分别由专职服务承担。
"""

import re
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from minio.error import S3Error
from novamind.core.middleware.structured_logging import get_logger
from novamind.engines.document.pipeline.tagged_rechunk import parse_position_tag
from novamind.features.knowledge_space.exceptions import (
    DocumentAlreadyProcessingError,
    DocumentNotFoundError,
    DocumentObjectMissingError,
    KnowledgeBaseNotFoundError,
    SpaceAccessDeniedError,
)
from novamind.features.knowledge_space.models.document import Document
from novamind.features.knowledge_space.repository.document_repository import DocumentRepository
from novamind.features.knowledge_space.repository.knowledge_base_repository import (
    KnowledgeBaseRepository,
)
from novamind.features.knowledge_space.repository.member_repository import MemberRepository
from novamind.features.knowledge_space.services.permission_service import SpaceAccessChecker
from novamind.features.knowledge_space.services.search_cache import invalidate_kb_search_cache
from novamind.shared.storage.elasticsearch_client import ElasticsearchClient
from novamind.shared.storage.minio_client import MinioClient
from novamind.shared.storage.url_signing import presigned_get_url
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

# figure 文件名白名单：上传侧 _upload_figure_images_to_minio 产出
# figure_{safe_id}_{page}.png（safe_id 已把非 [a-zA-Z0-9_-] 归一为 _）。
# 代理端点据此拒绝路径穿越（../、反斜杠、%2e 等编码形态在路由参数解码后
# 不匹配本模式即 404）。
_FIGURE_FILE_NAME_RE = re.compile(r"figure_[A-Za-z0-9_.-]+\.png")


# MD 全文/chunk content 里 figure 链接的捕获组（短文件名 figure_xxx.png）。
# 读取端点用它在返回前把短文件名替换为即时预签名 URL（存储侧始终是短路径）。
_FIGURE_LINK_RE = re.compile(r"\]\((figure_[A-Za-z0-9_.-]+\.png)\)")
# 空目标图片存根：旧版解析产物在 figure 裁剪未产出时把占位符剥空，留下
# ![题注]() 形态，渲染即裂图——视图侧统一剥除（下载路径不走本方法）。
_EMPTY_FIGURE_STUB_RE = re.compile(r"!\[[^\]]*\]\(\s*\)")


def resolve_figure_object_name(storage: dict, figure_file: str) -> str | None:
    """把 figure 短文件名还原成完整 MinIO object name（纯函数）。

    ``storage`` 是 document.storage JSON；锚点 ``figures_object_dir`` 由解析
    管道在上传 figure 时写入。文件名不在白名单或锚点缺失返回 None
    （含旧文档未重解析、路径穿越攻击两种情况，调用方统一按 404 处理）。
    """
    if not isinstance(storage, dict):
        return None
    if not figure_file or not _FIGURE_FILE_NAME_RE.fullmatch(figure_file):
        return None
    figures_dir = str(storage.get("figures_object_dir") or "")
    if not figures_dir:
        return None
    return f"{figures_dir}/{figure_file}"


class DocumentQueryService:
    """文档查询服务：读取、下载与级联删除（不触发解析、不编排任务）。"""

    def __init__(
        self,
        session: AsyncSession,
        minio_client: MinioClient,
        es_client: ElasticsearchClient,
    ):
        """构造契约 (session, minio_client, es_client)：查询/下载/删除不触碰模型配置。"""
        self.session = session
        self.doc_repo = DocumentRepository(session)
        self.kb_repo = KnowledgeBaseRepository(session)
        self.member_repo = MemberRepository(session)
        self.permission_service = SpaceAccessChecker()
        self.minio_client = minio_client
        self.es_client = es_client
        self.logger = get_logger(__name__)

    async def count_kb_documents(
        self,
        kb_id: int,
        status: int | None = None,
        keyword: str | None = None,
        uploaded_from: datetime | None = None,
        uploaded_to: datetime | None = None,
        completed_from: datetime | None = None,
        completed_to: datetime | None = None,
        file_type: str | None = None,
        exclude_ids: list[int] | None = None,
    ) -> int:
        """统计知识库中的文档数量。

        Args:
            kb_id: 知识库 ID。
            status: 可选任务状态过滤，None 表示不过滤。
            keyword: 可选文件名子串过滤，None 表示不过滤。
            uploaded_from/uploaded_to: 可选上传时间范围（含边界），None 表示不限。
            completed_from/completed_to: 可选处理完成时间范围（含边界，按最新任务
                的 completed_at），仅含成功完成的文档（失败/取消/未完成被排除），
                None 表示不限。
            file_type: 可选文件格式过滤（小写扩展名等值），None 表示不过滤。
            exclude_ids: 文档级权限排除清单（与 get_kb_documents 同源），None 表示不排除。

        Returns:
            满足过滤条件的文档总数（配对 get_kb_documents 做分页 total）。
        """
        return await self.doc_repo.count_by_kb(
            kb_id=kb_id, status=status, keyword=keyword,
            uploaded_from=uploaded_from, uploaded_to=uploaded_to,
            completed_from=completed_from, completed_to=completed_to,
            file_type=file_type, exclude_ids=exclude_ids,
        )

    async def get_filename_map(self, document_ids: list[int]) -> dict[int, str]:
        """按 document_id 批量取 ``Documents.filename``，供任务列表回填真实文件名。

        将「路由层直接 new DocumentRepository」的层级泄漏收敛到 service；
        返回 ``{document_id: filename}``，无记录的 id 不出现在映射中。
        """
        if not document_ids:
            return {}
        return await self.doc_repo.get_filename_map_by_ids(document_ids)

    async def delete_document(
        self,
        kb_id: int,
        document_id: int,
        user_id: int,
    ) -> list[str]:
        """
        删除文档

        权限规则：
        - EDITOR 及以上角色可删除自己上传的文档
        - ADMIN 可删除任意文档

        Args:
            kb_id: 知识库 ID
            document_id: 文档 ID
            user_id: 操作用户 ID

        Returns:
            非阻断性警告列表（空列表表示 DB 与外部存储清理全部成功）。DB 删除
            成功后 ES 分块/向量清理失败不视为删除失败，但必须以 warning 形式
            透传给调用方，避免基础设施故障被吞成纯假成功。

        Raises:
            DocumentNotFoundError: 文档不存在
            SpaceAccessDeniedError: 无权删除文档
        """
        warnings: list[str] = []
        # 1. 权限检查：验证成员身份和角色
        kb = await self.kb_repo.get_by_id(kb_id)
        if not kb:
            raise KnowledgeBaseNotFoundError(kb_id)

        member = await self.member_repo.get_by_space_and_user(kb.space_id, user_id)
        if not member or not member.is_active():
            raise SpaceAccessDeniedError(kb.space_id, user_id, "无权删除此知识库的文档")
        if not self.permission_service.can_delete_document(member):
            raise SpaceAccessDeniedError(kb.space_id, user_id, "需要编辑者或更高权限才能删除文档")

        # 2. 获取文档
        document = await self.doc_repo.get_by_id(document_id)
        if not document or document.kb_id != kb_id:
            raise DocumentNotFoundError(document_id)

        # 2.5 有活跃处理任务时拒绝删除
        from novamind.features.knowledge_space.repository.document_task_repository import (
            DocumentTaskRepository,
        )

        _task_repo = DocumentTaskRepository(self.session)
        # 锁读（FOR UPDATE）与入队/重试路径同款：RR 快照下普通读看不到并发刚提交的
        # PENDING 任务行，会让「删除 vs 刚入队」竞态放行删除、产生可检索的幽灵 chunk
        active_task = await _task_repo.lock_active_by_document_id(document_id)
        if active_task:
            raise DocumentAlreadyProcessingError(document_id)

        # 3. 细粒度权限检查：EDITOR 只能删除自己的文档，ADMIN 可删除任意文档
        if not self.permission_service.can_delete_any_document(member):
            if document.uploader_id != user_id:
                raise SpaceAccessDeniedError(
                    kb.space_id,
                    user_id,
                    "只能删除自己上传的文档，删除他人文档需要管理员权限",
                )

        # 3.5 wiki 来源回收（对齐 WeKnora cleanupWikiOnKnowledgeDelete，best-effort）：
        # 先写 tombstone 防「删除 vs 生成中」竞态，再同步对账（唯一来源页软删、
        # 多来源页剥引用），并入队异步 retract 任务兜底。任何失败不阻断文档删除。
        try:
            from novamind.features.knowledge_space.services.wiki_retract_service import (
                WikiRetractService,
                write_tombstone,
            )
            from novamind.features.knowledge_space.tasks.wiki_tasks import enqueue_wiki_retract

            await write_tombstone(kb_id, document_id)
            retract_svc = WikiRetractService(self.session, kb_id=kb_id, space_id=document.space_id)
            result = await retract_svc.reconcile_document_removal(document_id)
            if result["deleted"] or result["stripped"]:
                self.logger.info(
                    "wiki 来源回收完成",
                    kb_id=kb_id, document_id=document_id,
                    deleted=len(result["deleted"]), stripped=len(result["stripped"]),
                )
            await enqueue_wiki_retract(kb_id, document.space_id, document_id)
        except Exception as e:
            self.logger.warning(
                "wiki 来源回收失败（不影响文档删除）", kb_id=kb_id, document_id=document_id, error=str(e),
            )

        # 4. 删除文档记录（先数据库操作，确保事务一致性）
        await self.doc_repo.delete(document_id)

        # 5. 更新知识库统计（使用行锁保证原子性）
        await self.session.commit()

        # 6. 失效该知识库的搜索缓存（旁路入口统一走 search_cache，失败告警不阻断删除）
        await invalidate_kb_search_cache(kb_id)

        # 6.5 被软删 wiki 页的 ES 向量清理（best-effort，对齐 WeKnora
        # deleteChunkForPage）：同步路径直接清，不依赖异步 retract 兜底。
        # slug 在步骤 3.5 的对账结果里（include_deleted 才查得到软删页）。
        try:
            from novamind.features.knowledge_space.repository.wiki_repository import (
                WikiPageRepository,
            )
            from novamind.features.knowledge_space.services.wiki_es_sync import (
                WikiEsSyncService,
            )

            wiki_page_repo = WikiPageRepository(self.session)
            wiki_sync = WikiEsSyncService(self.session, self.es_client)
            for slug in result["deleted"]:
                page = await wiki_page_repo.get_by_slug(kb_id, slug, include_deleted=True)
                if page:
                    await wiki_sync.delete_page(document.space_id, page.id)
        except Exception as wiki_es_err:
            warnings.append("wiki 页 ES 向量清理失败，残留向量将由异步 retract 任务兜底收敛")
            self.logger.warning(
                "wiki_page_es_vector_cleanup_failed",
                event_desc="wiki 页 ES 向量清理失败（异步 retract 兜底）",
                kb_id=kb_id, document_id=document_id, error=str(wiki_es_err),
            )

        # 7. 清理外部存储（DB 事务提交后再执行，失败不影响数据一致性）
        try:
            await self.es_client.delete_document_chunks(
                space_id=document.space_id,
                document_id=document_id,
            )
        except Exception as e:
            warnings.append("ES 分块清理失败，残留索引将由下次重建索引收敛")
            self.logger.warning(
                "document_es_chunk_cleanup_failed",
                event_desc="删除 ES 分块数据失败（数据已从 DB 删除，残留由下次重建索引收敛）",
                document_id=document_id, error=str(e),
            )

        try:
            storage_info = document.get_storage_info()
            if storage_info.get("minio_bucket") and storage_info.get("minio_object_name"):
                # 先清视频帧目录（{base_object}_frames/ 前缀）：delete_document 只删主对象，
                # 不删帧，删文档后帧成 MinIO 孤儿。先于主对象删除，确保帧一并清理。
                try:
                    await self.minio_client.delete_objects_by_prefix(
                        storage_info["minio_bucket"],
                        f"{storage_info['minio_object_name']}_frames/",
                    )
                except Exception as frame_err:
                    self.logger.warning(
                        "删除视频帧前缀失败（继续删主对象）",
                        document_id=document_id, error=str(frame_err),
                    )
                # 同时清理 PDF figure 图片目录（{base_object}_figures/ 前缀）
                try:
                    await self.minio_client.delete_objects_by_prefix(
                        storage_info["minio_bucket"],
                        f"{storage_info['minio_object_name']}_figures/",
                    )
                except Exception as figure_err:
                    self.logger.warning(
                        "删除 PDF figure 图片前缀失败（继续删主对象）",
                        document_id=document_id, error=str(figure_err),
                    )
                # 清理解析全文目录（{base_object}_parsed/ 前缀）：parsed_text_object
                # 指向的 full_text.md 若不清理将成为 MinIO 孤儿（DB 删除后无人引用）。
                try:
                    await self.minio_client.delete_objects_by_prefix(
                        storage_info["minio_bucket"],
                        f"{storage_info['minio_object_name']}_parsed/",
                    )
                except Exception as parsed_err:
                    self.logger.warning(
                        "删除解析全文本前缀失败（继续删主对象）",
                        document_id=document_id, error=str(parsed_err),
                    )
                # 清理管道快照目录（{base_object}_artifacts/ 前缀）：切分/向量快照
                # JSON 若不清理将成为 MinIO 孤儿（含大体积向量文件）。
                try:
                    from novamind.engines.document.contracts import artifacts_dir_name

                    await self.minio_client.delete_objects_by_prefix(
                        storage_info["minio_bucket"],
                        f"{artifacts_dir_name(storage_info['minio_object_name'])}/",
                    )
                except Exception as artifacts_err:
                    self.logger.warning(
                        "删除管道快照前缀失败（继续删主对象）",
                        document_id=document_id, error=str(artifacts_err),
                    )
                await self.minio_client.delete_document(
                    bucket_name=storage_info["minio_bucket"],
                    object_name=storage_info["minio_object_name"],
                )
        except Exception as e:
            self.logger.warning(
                "删除 MinIO 文件失败（数据已从 DB 删除）", document_id=document_id, error=str(e)
            )

        self.logger.info(
            "document_deleted",
            event_desc="文档删除成功",
            document_id=document_id,
            kb_id=kb_id,
            user_id=user_id,
            warnings=warnings,
        )

        return warnings

    async def get_document(
        self,
        document_id: int,
        raise_not_found: bool = False,
    ) -> Document | None:
        """
        获取文档

        Args:
            document_id: 文档 ID
            raise_not_found: 是否在文档不存在时抛出异常

        Returns:
            文档或 None
        """
        document = await self.doc_repo.get_by_id(document_id)
        if not document and raise_not_found:
            raise DocumentNotFoundError(document_id)
        return document

    async def get_kb_documents(
        self,
        kb_id: int,
        skip: int = 0,
        limit: int = 100,
        status: int | None = None,
        keyword: str | None = None,
        uploaded_from: datetime | None = None,
        uploaded_to: datetime | None = None,
        completed_from: datetime | None = None,
        completed_to: datetime | None = None,
        file_type: str | None = None,
        exclude_ids: list[int] | None = None,
    ) -> list[Document]:
        """
        获取知识库的文档列表

        Args:
            kb_id: 知识库 ID
            skip: 跳过数量
            limit: 返回数量
            status: 状态过滤
            keyword: 文件名模糊搜索关键词
            uploaded_from/uploaded_to: 上传时间范围（含边界），None 表示不限
            completed_from/completed_to: 处理完成时间范围（含边界，按最新任务的
                completed_at），仅含成功完成的文档（失败/取消/未完成被排除），
                None 表示不限
            file_type: 文件格式过滤（小写扩展名等值），None 表示不过滤
            exclude_ids: 文档级权限排除清单（hidden_doc_ids），None 表示不排除

        Returns:
            文档列表
        """
        return await self.doc_repo.get_by_kb(
            kb_id=kb_id,
            skip=skip,
            limit=limit,
            status=status,
            keyword=keyword,
            uploaded_from=uploaded_from,
            uploaded_to=uploaded_to,
            completed_from=completed_from,
            completed_to=completed_to,
            file_type=file_type,
            exclude_ids=exclude_ids,
        )

    async def get_document_chunks(
        self,
        space_id: int,
        document_id: int,
        skip: int = 0,
        limit: int = 10,
    ) -> dict[str, Any]:
        """
        获取文档的分块列表（从 Elasticsearch 获取，分页）

        Args:
            space_id: 空间 ID
            document_id: 文档 ID
            skip: 跳过的记录数
            limit: 返回的最大记录数

        Returns:
            ``{"items": [...], "total": int}`` — items 为当前页分块，total 为分块总数
        """
        return await self.es_client.get_document_chunks(
            space_id=space_id,
            document_id=document_id,
            skip=skip,
            limit=limit,
        )

    # bbox 高亮矩形上限：整页截图式 PDF 的 chunk 可能聚合几十个行框，
    # 不设上限会撑爆前端 overlay DOM；超出按阅读序截断（引用定位看首段足够）。
    CHUNK_POSITION_MAX_RECTS = 50

    async def get_chunk_position(
        self,
        space_id: int,
        document_id: int,
        chunk_id: str,
    ) -> dict[str, Any]:
        """查询 chunk 的 PDF 原文位置（引用溯源 bbox 高亮，批次 1b）。

        ES 按 chunk_id 取分块 → metadata.chunk_entry_source_ids 逐个
        parse_position_tag 解析 → 同页相邻行合并（阅读序行列表 → 页面矩形）、
        跨页按页分组，cap 50 矩形。

        Returns:
            ``{"page": int, "bboxes": [{"page","x0","x1","top","bottom"}],
            "file_type": str}``；chunk 不存在抛 DocumentNotFoundError，
            无坐标（老文档/非 PDF/结构置空）返回 page=None + 空 bboxes。
        """
        document = await self.doc_repo.get_by_id(document_id)
        if not document or document.space_id != space_id:
            raise DocumentNotFoundError(document_id)

        chunk = await self.es_client.get_chunk(space_id, chunk_id)
        if not chunk or int(chunk.get("document_id", 0)) != document_id:
            raise DocumentNotFoundError(document_id)

        metadata = chunk.get("metadata") or {}
        source_ids = list(metadata.get("chunk_entry_source_ids") or [])

        rects: list[dict[str, Any]] = []
        for sid in source_ids:
            parsed = parse_position_tag(str(sid or ""))
            if parsed:
                rects.append({"page": parsed["page"], **parsed["bbox"]})

        merged = self._merge_adjacent_line_rects(rects)
        if len(merged) > self.CHUNK_POSITION_MAX_RECTS:
            merged = merged[: self.CHUNK_POSITION_MAX_RECTS]

        return {
            # 代表页：首个矩形的页码（前端先跳首页）；无坐标时兜底 page_number
            "page": merged[0]["page"] if merged else metadata.get("page_number"),
            "bboxes": merged,
            "file_type": metadata.get("file_type") or document.file_type,
        }

    @staticmethod
    def _merge_adjacent_line_rects(
        rects: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """阅读序行矩形 → 同页纵向相邻行合并为大矩形（纯函数）。

        DeepDoc 行框密集（每行一个），逐行高亮视觉碎片；同页 top 相邻
        （gap ≤ 1.5 倍行高容差）且横向有交集的行合并为一个矩形。输入顺序
        即阅读序（reading_order），输出保持首现顺序。
        """
        merged: list[dict[str, Any]] = []
        for rect in rects:
            if not merged:
                merged.append(dict(rect))
                continue
            last = merged[-1]
            same_page = last["page"] == rect["page"]
            # 横向有交集（列宽不同的双栏行不会误并）
            x_overlap = min(last["x1"], rect["x1"]) - max(last["x0"], rect["x0"]) > 0
            # 纵向相邻：下一行 top 距上一行 bottom 不超过 1.5 倍行高
            gap = rect["top"] - last["bottom"]
            line_height = max(last["bottom"] - last["top"], rect["bottom"] - rect["top"], 1.0)
            if same_page and x_overlap and -line_height <= gap <= line_height * 1.5:
                last["x0"] = min(last["x0"], rect["x0"])
                last["x1"] = max(last["x1"], rect["x1"])
                last["top"] = min(last["top"], rect["top"])
                last["bottom"] = max(last["bottom"], rect["bottom"])
            else:
                merged.append(dict(rect))
        return merged

    async def presign_figure_links(
        self, document: Document, content: str, expires: int = 21600
    ) -> str:
        """把 content 中 figure 短文件名（figure_xxx.png）替换为即时预签名 URL。

        MD/ES 存储侧始终是短路径（不可变无时效）；``<img>`` 无法携带
        Authorization 头，故在已鉴权的读取端点（parsed-text 视图 / chunks
        列表）返回前换取新鲜签名（默认 6 小时，覆盖浏览器缓存窗口），
        下载与 embedding 路径不经过本方法、保持短路径干净。

        文档无 figures_object_dir 锚点（未重解析的旧文档）、文件名不在
        白名单或单个签名失败时该链接原样保留（渲染层按裂图处理）。
        """
        # 空存根清理先于早返回：仅含存根的内容也要剥干净
        content = _EMPTY_FIGURE_STUB_RE.sub("", content)
        if not content or "](figure_" not in content:
            return content

        figure_files = set(_FIGURE_LINK_RE.findall(content))
        url_map: dict[str, str] = {}
        for figure_file in figure_files:
            object_name = resolve_figure_object_name(
                document.get_storage_info(), figure_file
            )
            if not object_name:
                continue
            try:
                url_map[figure_file] = await presigned_get_url(
                    self.minio_client, self.minio_client.default_bucket, object_name, expires
                )
            except Exception as exc:
                self.logger.warning(
                    "figure 图片预签名失败（该链接保持短路径）",
                    document_id=document.id,
                    object_name=object_name,
                    error=str(exc),
                )

        if not url_map:
            return content
        return _FIGURE_LINK_RE.sub(
            lambda m: f"]({url_map.get(m.group(1), m.group(1))})", content
        )

    @staticmethod
    async def presign_media_url(chunk_type: str | None, storage_path: str) -> str | None:
        """媒体分块（image/video/audio）生成 MinIO 预签名 URL（批次 4 自路由层下沉）。

        非媒体类型或空路径返回 None；MinIO 不可用降级 None（渲染层自行回退占位）。
        """
        if chunk_type not in ("image", "video", "audio") or not storage_path:
            return None
        try:
            from novamind.shared.storage.client_factory import ClientFactory

            minio_client = await ClientFactory.get_minio_client()
            return await presigned_get_url(
                minio_client, minio_client.default_bucket, storage_path, 3600
            )
        except Exception:
            return None

    # 单分块帧图预签名上限：正常代表帧为 adaptive 抽帧的组产出（个位数），
    # 上限防病态数据一次签出几十条 URL；SearchService._MAX_FRAME_URLS 取自此处
    MAX_FRAME_URLS = 9

    @staticmethod
    async def presign_frame_urls(
        metadatas: list[Any],
        minio_client: MinioClient,
        max_urls: int = MAX_FRAME_URLS,
    ) -> None:
        """把视频分块 ``metadata.frame_paths`` 批量预签名写回 ``metadata.frame_urls``。

        检索端点与文档 chunks 端点共用的唯一实现：帧图 URL 统一由响应层派生
        字段 ``metadata.frame_urls`` 承载，不回写 ES。``<img>`` 带不上
        Authorization 头，必须在已鉴权端点内换好签名。单帧签名失败只跳过
        该帧，全部失败不写键——帧图缺失属展示层能力缺失，不阻断响应。

        Args:
            metadatas: 各分块的 metadata，非 dict 或无 frame_paths 列表的项跳过。
            minio_client: 调用方已持有的 MinIO 客户端。
            max_urls: 单分块预签名帧数上限。
        """
        targets = [
            m
            for m in metadatas
            if isinstance(m, dict) and isinstance(m.get("frame_paths"), list) and m["frame_paths"]
        ]
        if not targets:
            return
        bucket = minio_client.default_bucket
        for metadata in targets:
            urls: list[str] = []
            for path in metadata["frame_paths"][:max_urls]:
                try:
                    urls.append(await presigned_get_url(minio_client, bucket, path, 3600))
                except Exception as exc:
                    logger.warning("帧图预签名失败，跳过该帧", path=str(path), error=str(exc))
            if urls:
                metadata["frame_urls"] = urls

    async def download_document(
        self,
        document_id: int,
    ) -> bytes:
        """
        下载文档

        Args:
            document_id: 文档 ID

        Returns:
            文件内容

        Raises:
            DocumentNotFoundError: 文档记录不存在
            DocumentObjectMissingError: 文档记录存在但 MinIO 原件缺失（被清理/误删）
        """
        document = await self.doc_repo.get_by_id(document_id)
        if not document:
            raise DocumentNotFoundError(document_id)

        storage_info = document.get_storage_info()
        object_name = storage_info.get("minio_object_name") or ""
        try:
            return await self.minio_client.download_document(
                bucket_name=storage_info.get("minio_bucket"),
                object_name=object_name,
            )
        except S3Error as exc:
            # 记录在案但对象不在 = 数据丢失，不是服务故障；显式语义便于前端提示重新上传
            if exc.code in ("NoSuchKey", "NoSuchBucket"):
                raise DocumentObjectMissingError(document_id, object_name) from exc
            raise

    def open_document_range(self, document, start: int, length: int) -> Iterator[bytes]:
        """按字节区间流式打开文档原件（HTTP Range 播放用，内容不整包进内存）。

        只做对象定位与迭代器转发，不做文档存在性校验（调用方已查）；区间越界
        或对象缺失在首次迭代时抛 S3Error。

        Args:
            document: 已取出的 Document ORM 对象（读 storage 定位 MinIO 对象）。
            start: 起始字节偏移（>= 0，调用方保证 < 文件大小）。
            length: 读取字节数（> 0）。

        Returns:
            字节块迭代器；首块产出前不发起网络请求。
        """
        storage_info = document.get_storage_info()
        return self.minio_client.download_document_range(
            bucket_name=storage_info.get("minio_bucket"),
            object_name=storage_info.get("minio_object_name") or "",
            start=start,
            length=length,
        )

    async def get_parsed_text(self, document_id: int) -> bytes | None:
        """获取文档解析后的 Markdown 全文。

        从 MinIO 读取 document.storage["parsed_text_object"] 指向的文件。
        未解析或解析产物被清理时返回 None（调用方映射为「尚无解析结果」）；
        存储服务本身的其它错误原样抛出，不伪装成未解析。

        Args:
            document_id: 文档 ID

        Returns:
            Markdown 全文的字节数据，或 None
        """
        document = await self.doc_repo.get_by_id(document_id)
        if not document:
            return None

        storage_info = document.get_storage_info()
        parsed_text_object = storage_info.get("parsed_text_object", "")
        if not parsed_text_object:
            return None

        try:
            content = await self.minio_client.download_document(
                bucket_name=self.minio_client.default_bucket,
                object_name=parsed_text_object,
            )
            return content
        except S3Error as exc:
            if exc.code in ("NoSuchKey", "NoSuchBucket"):
                self.logger.warning(
                    "解析全文下载失败",
                    document_id=document_id,
                    object_name=parsed_text_object,
                )
                return None
            raise

    async def get_document_pages(self, document_id: int) -> dict:
        """获取 VLM 转写线页图的预签名 URL 清单。

        读取 document.storage["pages"]（逐页 {page, object_name} 清单，见
        _upload_vlm_page_images），为每页生成预签名 URL。非 VLM 线文档
        （deepdoc/external_ocr）或无页图数据时返回空列表——前端据此走
        PDF 现场渲染分支。

        Args:
            document_id: 文档 ID

        Returns:
            {"pages": [{"page": 1, "url": "..."}, ...], "total": N}
        """
        document = await self.doc_repo.get_by_id(document_id)
        if not document:
            return {"pages": [], "total": 0}

        storage_info = document.get_storage_info()
        page_records = storage_info.get("pages") or []
        if not page_records:
            return {"pages": [], "total": 0}

        try:
            # 先按页号排序再换签：页图顺序确定，前端按清单序即页序
            page_records = sorted(
                (r for r in page_records if (r or {}).get("object_name") and (r or {}).get("page")),
                key=lambda r: int(r["page"]),
            )
            pages = []
            for record in page_records:
                object_name = (record or {}).get("object_name")
                page_number = (record or {}).get("page")
                if not object_name or not page_number:
                    continue
                url = await presigned_get_url(
                    self.minio_client,
                    self.minio_client.default_bucket,
                    object_name,
                    3600,
                )
                pages.append({"page": int(page_number), "url": url})
            pages.sort(key=lambda item: item["page"])
            return {"pages": pages, "total": len(pages)}
        except Exception:
            self.logger.warning(
                "VLM 页图预签名 URL 生成失败",
                document_id=document_id,
            )
            return {"pages": [], "total": 0}

    async def get_document_frames(self, document_id: int) -> dict:
        """获取文档视频帧预签名 URL 列表。

        读取 document.storage["frames"] 中的 MinIO 路径列表，
        为每个帧生成预签名 URL。非视频文档或无帧数据时返回空列表。

        Args:
            document_id: 文档 ID

        Returns:
            {"frames": [{"index": 0, "url": "..."}, ...], "total": N}
        """
        document = await self.doc_repo.get_by_id(document_id)
        if not document:
            return {"frames": [], "total": 0}

        storage_info = document.get_storage_info()
        frame_paths = storage_info.get("frames", [])
        if not frame_paths:
            return {"frames": [], "total": 0}

        try:
            frames = []
            for idx, path in enumerate(frame_paths):
                if not path:
                    continue
                url = await presigned_get_url(
                    self.minio_client,
                    self.minio_client.default_bucket,
                    path,
                    3600,
                )
                frames.append({"index": idx, "url": url})

            return {"frames": frames, "total": len(frames)}
        except Exception:
            self.logger.warning(
                "视频帧预签名 URL 生成失败",
                document_id=document_id,
            )
            return {"frames": [], "total": 0}
