"""
用户模块异常定义

异常类放在模块顶层，供 API 层、服务层、仓储层共同使用，
避免仓储层反向依赖 API 层（违反 DDD 分层原则）。
"""


from typing import ClassVar

from novamind.core.middleware.base_exception_handler import BaseAPIError


class UserError(BaseAPIError):
    """用户模块基础异常"""

    def __init__(self, message: str, code: str = "USER_ERROR"):
        super().__init__(message=message, code=code)


class UserNotFoundError(UserError):
    """用户未找到错误"""
    _serializable_attrs: ClassVar[list[str]] = ["user_id"]

    def __init__(self, user_id: int | None = None, message: str = "用户不存在"):
        if user_id:
            message = f"用户ID {user_id} 不存在"
        super().__init__(message=message, code="USER_NOT_FOUND")
        self.user_id = user_id


class UserAlreadyExistsError(UserError):
    """用户已存在错误"""
    _serializable_attrs: ClassVar[list[str]] = ["field"]

    def __init__(self, message: str = "用户已存在", field: str | None = None):
        super().__init__(message=message, code="USER_ALREADY_EXISTS")
        self.field = field


class UserCreationError(UserError):
    """用户创建失败错误"""

    def __init__(self, message: str = "用户创建失败"):
        super().__init__(message=message, code="USER_CREATION_FAILED")


class UserOperationError(UserError):
    """用户操作失败错误"""

    def __init__(self, message: str = "用户操作失败"):
        super().__init__(message=message, code="USER_OPERATION_FAILED")


# ========== 角色管理相关异常 ==========

class RoleError(UserError):
    """角色管理基础异常"""

    def __init__(self, message: str, code: str = "ROLE_ERROR"):
        super().__init__(message=message, code=code)


class RoleNotFoundError(RoleError):
    """角色不存在错误"""
    _serializable_attrs: ClassVar[list[str]] = ["role_id"]
    http_status_code: ClassVar[int] = 404

    def __init__(self, role_id: int | None = None, message: str | None = None):
        if message is None:
            message = f"角色 {role_id} 不存在" if role_id else "角色不存在"
        super().__init__(message=message, code="ROLE_NOT_FOUND")
        self.role_id = role_id


class AuthenticationError(UserError):
    """认证失败错误"""

    def __init__(self, message: str = "认证失败"):
        super().__init__(message=message, code="AUTHENTICATION_FAILED")


class PermissionDeniedError(UserError):
    """权限不足错误"""
    _serializable_attrs: ClassVar[list[str]] = ["resource"]

    def __init__(self, message: str = "权限不足", resource: str | None = None):
        if resource:
            message = f"无权访问资源: {resource}"
        super().__init__(message=message, code="PERMISSION_DENIED")
        self.resource = resource


class InvalidCredentialsError(UserError):
    """凭证无效错误"""

    def __init__(self, message: str = "用户名或密码错误"):
        super().__init__(message=message, code="INVALID_CREDENTIALS")


class PasswordSameAsOldError(UserError):
    """新密码与当前密码相同错误（改密无进展，拒绝而非静默接受）"""

    http_status_code: ClassVar[int] = 400

    def __init__(self, message: str = "新密码不能与当前密码相同"):
        super().__init__(message=message, code="PASSWORD_SAME_AS_OLD")


class TokenExpiredError(UserError):
    """Token 已过期错误"""

    def __init__(self, message: str = "登录凭证已过期，请重新登录"):
        super().__init__(message=message, code="TOKEN_EXPIRED")


class TokenInvalidError(UserError):
    """Token 无效错误"""

    def __init__(self, message: str = "无效的登录凭证"):
        super().__init__(message=message, code="TOKEN_INVALID")


# ========== 模型配置相关异常 ==========

class ModelConfigError(UserError):
    """模型配置基础异常"""

    def __init__(self, message: str, code: str = "MODEL_CONFIG_ERROR"):
        super().__init__(message=message, code=code)


class ModelConfigNotFoundError(ModelConfigError):
    """模型配置不存在错误"""
    _serializable_attrs: ClassVar[list[str]] = ["config_id"]

    def __init__(self, config_id: int | None = None, message: str | None = None):
        if message:
            pass
        elif config_id:
            message = f"模型配置 {config_id} 不存在"
        else:
            message = "模型配置不存在"
        super().__init__(message=message, code="MODEL_CONFIG_NOT_FOUND")
        self.config_id = config_id


class ModelConfigAlreadyExistsError(ModelConfigError):
    """模型配置名称已存在错误"""
    _serializable_attrs: ClassVar[list[str]] = ["name"]

    def __init__(self, name: str):
        super().__init__(
            message=f"配置名称 '{name}' 已存在",
            code="MODEL_CONFIG_ALREADY_EXISTS"
        )
        self.name = name


class ModelConfigTestFailedError(ModelConfigError):
    """模型配置测试失败错误"""
    _serializable_attrs: ClassVar[list[str]] = ["model_type", "error"]

    def __init__(self, model_type: str, error: str):
        super().__init__(
            message=f"模型连接测试失败: {error}",
            code="MODEL_CONFIG_TEST_FAILED"
        )
        self.model_type = model_type
        self.error = error


class ModelConfigDeleteConflictError(ModelConfigError):
    """模型配置删除冲突（存在关联资源）"""
    _serializable_attrs: ClassVar[list[str]] = ["impacts"]

    def __init__(self, impacts: list):
        super().__init__(
            message="无法删除，存在关联资源",
            code="MODEL_CONFIG_DELETE_CONFLICT"
        )
        self.impacts = impacts


# ========== 模型实例相关异常（Provider→实例→模型 三层） ==========

class ModelInstanceNotFoundError(ModelConfigError):
    """模型实例不存在错误"""
    http_status_code: ClassVar[int] = 404
    _serializable_attrs: ClassVar[list[str]] = ["instance_id"]

    def __init__(self, instance_id: int | None = None, message: str | None = None):
        if message:
            pass
        elif instance_id:
            message = f"模型实例 {instance_id} 不存在"
        else:
            message = "模型实例不存在"
        super().__init__(message=message, code="MODEL_INSTANCE_NOT_FOUND")
        self.instance_id = instance_id


class ModelInstanceAlreadyExistsError(ModelConfigError):
    """模型实例名称已存在错误（同用户同厂商下实例名唯一）"""
    http_status_code: ClassVar[int] = 409
    _serializable_attrs: ClassVar[list[str]] = ["name"]

    def __init__(self, name: str):
        super().__init__(
            message=f"实例名称 '{name}' 在该厂商下已存在",
            code="MODEL_INSTANCE_ALREADY_EXISTS"
        )
        self.name = name


class ModelInstanceDeleteConflictError(ModelConfigError):
    """模型实例删除冲突（实例下仍挂有模型行）"""
    http_status_code: ClassVar[int] = 409
    _serializable_attrs: ClassVar[list[str]] = ["models"]

    def __init__(self, models: list):
        super().__init__(
            message="无法删除实例，其下仍有模型配置，请先删除或迁移这些模型",
            code="MODEL_INSTANCE_DELETE_CONFLICT"
        )
        self.models = models


class ModelProviderUnknownError(ModelConfigError):
    """厂商不在目录内错误"""
    http_status_code: ClassVar[int] = 400
    _serializable_attrs: ClassVar[list[str]] = ["provider"]

    def __init__(self, provider: str):
        super().__init__(
            message=f"未知厂商 '{provider}'，请从厂商目录中选择",
            code="MODEL_PROVIDER_UNKNOWN"
        )
        self.provider = provider


class ModelConfigInstanceBoundError(ModelConfigError):
    """实例绑定行的凭据字段不可行内修改（凭据归实例层管理）"""
    http_status_code: ClassVar[int] = 400
    _serializable_attrs: ClassVar[list[str]] = ["fields"]

    def __init__(self, fields: list[str]):
        super().__init__(
            message="该模型由实例提供连接凭据，Base URL/API Key 请在所属实例上修改",
            code="MODEL_CONFIG_INSTANCE_BOUND"
        )
        self.fields = fields


class ModelProviderTypeMismatchError(ModelConfigError):
    """模型类型不在厂商目录支持范围内"""
    http_status_code: ClassVar[int] = 400
    _serializable_attrs: ClassVar[list[str]] = ["provider", "model_type"]

    def __init__(self, provider: str, model_type: str):
        super().__init__(
            message=f"厂商 '{provider}' 不支持注册 {model_type} 类型模型",
            code="MODEL_PROVIDER_TYPE_MISMATCH"
        )
        self.provider = provider
        self.model_type = model_type


class ModelInstanceValidationError(ModelConfigError):
    """实例字段与厂商目录要求不符（如必填 Base URL 缺失）"""
    http_status_code: ClassVar[int] = 400
    _serializable_attrs: ClassVar[list[str]] = ["field"]

    def __init__(self, message: str, field: str | None = None):
        super().__init__(message=message, code="MODEL_INSTANCE_VALIDATION_ERROR")
        self.field = field


# ========== 搜索配置相关异常 ==========

class SearchConfigError(UserError):
    """搜索配置基础异常"""

    http_status_code: ClassVar[int] = 400

    def __init__(self, message: str, code: str = "SEARCH_CONFIG_ERROR"):
        super().__init__(message=message, code=code)


class SearchConfigNotFoundError(SearchConfigError):
    """搜索配置不存在错误"""
    _serializable_attrs: ClassVar[list[str]] = ["config_id"]
    http_status_code: ClassVar[int] = 404

    def __init__(self, config_id: int | None = None, message: str | None = None):
        if message is None:
            message = f"搜索配置 {config_id} 不存在" if config_id else "搜索配置不存在"
        super().__init__(message=message, code="SEARCH_CONFIG_NOT_FOUND")
        self.config_id = config_id


class SearchConfigAlreadyExistsError(SearchConfigError):
    """搜索配置已存在错误（同 user 同 provider 重复）"""
    _serializable_attrs: ClassVar[list[str]] = ["provider"]
    http_status_code: ClassVar[int] = 409

    def __init__(self, provider: str):
        super().__init__(
            message=f"搜索服务商 {provider} 的配置已存在",
            code="SEARCH_CONFIG_ALREADY_EXISTS",
        )
        self.provider = provider


class SearchConfigTestFailedError(SearchConfigError):
    """搜索配置测试失败错误"""
    _serializable_attrs: ClassVar[list[str]] = ["provider", "error"]
    http_status_code: ClassVar[int] = 400

    def __init__(self, provider: str, error: str):
        super().__init__(
            message=f"搜索连接测试失败: {error}",
            code="SEARCH_CONFIG_TEST_FAILED",
        )
        self.provider = provider
        self.error = error


__all__ = [
    "UserError",
    "UserNotFoundError",
    "UserAlreadyExistsError",
    "UserCreationError",
    "UserOperationError",
    # 角色管理异常
    "RoleError",
    "RoleNotFoundError",
    "AuthenticationError",
    "PermissionDeniedError",
    "InvalidCredentialsError",
    "PasswordSameAsOldError",
    "TokenExpiredError",
    "TokenInvalidError",
    # 模型配置异常
    "ModelConfigError",
    "ModelConfigNotFoundError",
    "ModelConfigAlreadyExistsError",
    "ModelConfigTestFailedError",
    "ModelConfigDeleteConflictError",
    # 搜索配置异常
    "SearchConfigError",
    "SearchConfigNotFoundError",
    "SearchConfigAlreadyExistsError",
    "SearchConfigTestFailedError",
]
