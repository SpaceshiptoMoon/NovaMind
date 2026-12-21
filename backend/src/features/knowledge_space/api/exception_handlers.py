"""knowledge_space feature 异常处理器注册（对齐各 feature api/exception_handlers.py 约定）。

原寄存在 api/startup.py，2026-12 整理迁入本文件；core/middleware/exceptions.py
的全局注册点经此模块引用。
"""
from fastapi import FastAPI
from novamind.core.middleware.base_exception_handler import register_module_exceptions
from novamind.features.knowledge_space.exceptions import (
    CannotModifySelfRoleError,
    CannotRemoveLastAdminError,
    ChunkUploadChecksumMismatchError,
    ChunkUploadConflictError,
    ChunkUploadSessionError,
    DocumentAlreadyExistsError,
    DocumentAlreadyProcessingError,
    DocumentConversionError,
    DocumentCountExceededError,
    DocumentInvalidTypeError,
    # 文档相关
    DocumentNotFoundError,
    DocumentObjectMissingError,
    DocumentProcessingError,
    DocumentSizeExceededError,
    EmbeddingError,
    InvalidDocumentStatusError,
    InvalidParameterError,
    InvalidSearchModeError,
    InvalidSearchWeightError,
    InviteExpiredError,
    InviteInvalidError,
    KnowledgeBaseAccessDeniedError,
    KnowledgeBaseAlreadyExistsError,
    KnowledgeBaseArchivedError,
    KnowledgeBaseLimitExceededError,
    # 知识库相关
    KnowledgeBaseNotFoundError,
    KnowledgeSpaceError,
    MemberAlreadyExistsError,
    # 成员相关
    MemberNotFoundError,
    ParsedTextNotFoundError,
    QuestionGenerationError,
    RerankError,
    # 检索相关
    SearchError,
    SpaceAccessDeniedError,
    SpaceAlreadyExistsError,
    SpaceLimitExceededError,
    # 空间相关
    SpaceNotFoundError,
    # 通用
    UserNotFoundError,
    WikiGenerationError,
    # Wiki 相关
    WikiPageNotFoundError,
    WikiPageVersionConflictError,
)


def setup_knowledge_space_exception_handlers(app: FastAPI) -> None:
    """注册知识空间模块的异常处理器。

    Args:
        app: FastAPI 应用实例。

    Returns:
        无返回；把异常类到 HTTP 状态码的 status_map 交给统一注册器。
    """
    register_module_exceptions(app, status_map={
        # 空间相关
        SpaceNotFoundError: 404,
        SpaceAlreadyExistsError: 409,
        SpaceAccessDeniedError: 403,
        SpaceLimitExceededError: 429,
        # 成员相关
        MemberNotFoundError: 404,
        MemberAlreadyExistsError: 409,
        InviteExpiredError: 410,
        InviteInvalidError: 400,
        CannotRemoveLastAdminError: 403,
        CannotModifySelfRoleError: 403,
        # 知识库相关
        KnowledgeBaseNotFoundError: 404,
        KnowledgeBaseAlreadyExistsError: 409,
        KnowledgeBaseAccessDeniedError: 403,
        KnowledgeBaseArchivedError: 403,
        KnowledgeBaseLimitExceededError: 429,
        # 文档相关
        DocumentNotFoundError: 404,
        DocumentObjectMissingError: 410,
        ParsedTextNotFoundError: 404,
        DocumentAlreadyExistsError: 409,
        DocumentAlreadyProcessingError: 409,
        DocumentProcessingError: 400,
        DocumentConversionError: 400,
        DocumentInvalidTypeError: 400,
        DocumentSizeExceededError: 400,
        DocumentCountExceededError: 400,
        # 分片上传相关
        ChunkUploadSessionError: 400,
        ChunkUploadChecksumMismatchError: 400,
        ChunkUploadConflictError: 409,
        # 检索相关
        SearchError: 400,
        EmbeddingError: 400,
        InvalidSearchModeError: 400,
        InvalidSearchWeightError: 400,
        RerankError: 400,
        QuestionGenerationError: 400,
        # Wiki 相关
        WikiPageNotFoundError: 404,
        WikiPageVersionConflictError: 409,
        WikiGenerationError: 400,
        # 通用
        UserNotFoundError: 404,
        InvalidParameterError: 400,
        InvalidDocumentStatusError: 422,
        # 兜底
        KnowledgeSpaceError: 500,
    })
