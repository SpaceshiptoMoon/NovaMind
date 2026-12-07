"""user feature 异常处理器注册（对齐各 feature api/exception_handlers.py 约定）。

原寄存在 api/startup.py，2026-12 整理迁入本文件；core/middleware/exceptions.py
的全局注册点经此模块引用。
"""
from fastapi import FastAPI
from novamind.core.auth.exceptions import (
    AuthenticationError as CoreAuthAuthenticationError,
)
from novamind.core.auth.exceptions import (
    AuthenticationRevokedError,
    PasswordChangeRequiredError,
)
from novamind.core.auth.exceptions import (
    AuthorizationError as CoreAuthAuthorizationError,
)
from novamind.core.middleware.base_exception_handler import register_module_exceptions
from novamind.features.user.exceptions import (
    AuthenticationError,
    InvalidCredentialsError,
    ModelConfigAlreadyExistsError,
    ModelConfigDeleteConflictError,
    ModelConfigInstanceBoundError,
    ModelConfigNotFoundError,
    ModelConfigTestFailedError,
    ModelInstanceAlreadyExistsError,
    ModelInstanceDeleteConflictError,
    ModelInstanceNotFoundError,
    ModelInstanceValidationError,
    ModelProviderTypeMismatchError,
    ModelProviderUnknownError,
    PasswordSameAsOldError,
    PermissionDeniedError,
    RoleError,
    RoleNotFoundError,
    SearchConfigAlreadyExistsError,
    SearchConfigError,
    SearchConfigNotFoundError,
    SearchConfigTestFailedError,
    TokenExpiredError,
    TokenInvalidError,
    UserAlreadyExistsError,
    UserCreationError,
    UserError,
    UserNotFoundError,
    UserOperationError,
)


def setup_user_exception_handlers(app: FastAPI) -> None:
    """注册用户模块的异常处理器。

    （原 setup_auth_port_wiring 的 dependency_overrides 注册已删：
    core/auth 与 core/authorization 均直接构造 user 侧具体类。）
    """
    register_module_exceptions(app, status_map={
        UserNotFoundError: 404,
        UserAlreadyExistsError: 409,
        UserCreationError: 400,
        UserOperationError: 400,
        AuthenticationError: 401,
        PermissionDeniedError: 403,
        InvalidCredentialsError: 401,
        PasswordSameAsOldError: 400,
        TokenExpiredError: 401,
        TokenInvalidError: 401,
        UserError: 400,
        ModelConfigDeleteConflictError: 409,
        # 模型配置其余异常（未注册时沿 MRO 命中 UserError:400，404/409 语义丢失）
        ModelConfigNotFoundError: 404,
        ModelConfigAlreadyExistsError: 409,
        ModelConfigTestFailedError: 400,
        # 模型实例链异常（http_status_code ClassVar 已声明，注册仅作日志标签与兜底）
        ModelInstanceNotFoundError: 404,
        ModelInstanceAlreadyExistsError: 409,
        ModelInstanceDeleteConflictError: 409,
        ModelProviderUnknownError: 400,
        ModelProviderTypeMismatchError: 400,
        ModelInstanceValidationError: 400,
        ModelConfigInstanceBoundError: 400,
        # 搜索配置异常（http_status_code ClassVar 已声明，status_map 注册日志标签 + 兜底）
        SearchConfigNotFoundError: 404,
        SearchConfigAlreadyExistsError: 409,
        SearchConfigTestFailedError: 400,
        SearchConfigError: 400,
        RoleNotFoundError: 404,
        RoleError: 400,
        # core/auth 认证链异常（与上方 features.user.exceptions.AuthenticationError
        # 是同名不同源的两个类——dependencies 抛 core 版、登录/会话抛 user 版，
        # 两边都要以正确类注册；http_status_code ClassVar 已声明，此处注册日志标签）
        CoreAuthAuthenticationError: 401,
        AuthenticationRevokedError: 401,
        CoreAuthAuthorizationError: 403,
        PasswordChangeRequiredError: 403,
    })
