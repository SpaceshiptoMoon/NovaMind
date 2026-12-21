"""用户模块请求/响应 Pydantic 模型（含密码强度等校验器）。"""
from datetime import datetime
from typing import Literal, Self

from novamind.features.user.schemas.validators import (
    validate_password_not_username,
    validate_password_strength,
    validate_password_strength_optional,
    validate_phone_format,
    validate_username_format,
    validate_username_optional,
)
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator


class UserBase(BaseModel):
    """
    用户基本信息模型

    字段规范：
    - username: 用户唯一标识符，长度3-50个字符，支持字母、数字、下划线
    - email: 用户邮箱地址，必须符合邮箱格式，用于找回密码等操作
    - phone: 用户手机号码，可选字段，必须符合手机号格式
    """
    username: str = Field(
        ...,
        description="用户唯一标识符，长度为3-50个字符，支持字母、数字、下划线",
        min_length=3,
        max_length=50,
        examples=["zhangsan", "user_123"]
    )
    email: EmailStr = Field(
        ...,
        description="用户邮箱地址，必须符合邮箱格式，用于找回密码等操作",
        examples=["user@example.com", "zhangsan@company.cn"]
    )
    phone: str | None = Field(
        None,
        description="用户手机号码，可选字段，必须符合11位手机号格式",
        examples=["13800138000"]
    )

    @field_validator('username')
    @classmethod
    def validate_username(cls, v):
        """验证用户名格式。

        Args:
            v: 待校验的用户名。

        Returns:
            校验通过时原样返回。

        Raises:
            ValueError: 用户名格式不合法。
        """
        return validate_username_format(v)

    @field_validator('phone')
    @classmethod
    def validate_phone(cls, v):
        """验证手机号格式。

        Args:
            v: 待校验的手机号。

        Returns:
            规范化后的手机号（空值归 None）。

        Raises:
            ValueError: 手机号格式不正确。
        """
        return validate_phone_format(v)


class UserCreate(UserBase):
    """
    用户创建模型

    字段规范：
    - password: 用户登录密码，长度建议8-30个字符，至少包含字母、数字和特殊字符
    """
    password: str = Field(
        ...,
        description="用户登录密码，长度为8-30个字符，必须包含大小写字母、数字和特殊字符",
        min_length=8,
        max_length=30,
        examples=["Secure@123", "MyP@ss2024"]
    )

    @field_validator('password')
    @classmethod
    def validate_password(cls, v):
        """验证密码强度。

        Args:
            v: 待校验的明文密码。

        Returns:
            校验通过时原样返回。

        Raises:
            ValueError: 密码强度不达标。
        """
        return validate_password_strength(v)

    @model_validator(mode='after')
    def validate_password_not_username(self) -> Self:
        """验证密码不能包含用户名"""
        validate_password_not_username(self.username, self.password)
        return self


class UserUpdate(BaseModel):
    """
    用户更新模型

    字段规范：
    - username: 用户唯一标识符，长度为3-50个字符，支持字母、数字、下划线
    - email: 用户邮箱地址，必须符合邮箱格式，用于找回密码等操作
    - phone: 用户手机号码，可选字段，必须符合手机号格式
    - password: 用户登录密码，可选字段，长度8-30个字符，至少包含字母、数字和特殊字符
    - old_password: 当前密码；非管理员经本接口修改密码时必填（M-04 凭证确认）
    - status: 用户状态，0为禁用，1为启用，默认为None表示不更新；封禁/删除不可经更新接口设置
    """
    username: str | None = Field(
        None,
        description="用户唯一标识符，长度为3-50个字符，支持字母、数字、下划线",
        min_length=3,
        max_length=50,
        examples=["zhangsan", "user_123"]
    )
    email: EmailStr | None = Field(
        None,
        description="用户邮箱地址，必须符合邮箱格式",
        examples=["user@example.com"]
    )
    phone: str | None = Field(
        None,
        description="用户手机号码，可选字段，必须符合11位手机号格式",
        examples=["13800138000"]
    )
    password: str | None = Field(
        None,
        description="用户登录密码，长度为8-30个字符，必须包含大小写字母、数字和特殊字符",
        min_length=8,
        max_length=30,
        examples=["Secure@123"]
    )
    old_password: str | None = Field(
        None,
        max_length=128,
        description="当前密码；非管理员经本接口修改密码时必填（M-04 凭证确认）",
    )
    is_admin: bool | None = Field(
        None,
        description="是否管理员（已弃用，请使用 role_code；保留仅用于兼容旧客户端）",
    )
    role_code: str | None = Field(
        None,
        description="角色编码（仅限超级管理员通过专用接口修改，普通更新不传此字段；由 Task 8 专用端点处理）",
    )
    status: Literal[0, 1] | None = Field(None, description="用户状态，0为禁用，1为启用；封禁/删除不可经本接口设置（删除走专用端点）")

    @field_validator('username')
    @classmethod
    def validate_username(cls, v):
        """验证用户名格式（可选字段，None 时跳过）。

        Args:
            v: 待校验的用户名；None 表示不改该项。

        Returns:
            None 原样返回，其余校验通过时原样返回。

        Raises:
            ValueError: 用户名格式不合法。
        """
        return validate_username_optional(v)

    @field_validator('phone')
    @classmethod
    def validate_phone(cls, v):
        """验证手机号格式（空值规范化为 None）。

        Args:
            v: 待校验的手机号；None 表示不改该项。

        Returns:
            规范化后的手机号。

        Raises:
            ValueError: 手机号格式不正确。
        """
        return validate_phone_format(v)

    @field_validator('password')
    @classmethod
    def validate_password(cls, v):
        """验证密码强度（仅在提供时验证）。

        Args:
            v: 待校验的明文密码；None 表示不改该项。

        Returns:
            None 原样返回，其余校验通过时原样返回。

        Raises:
            ValueError: 密码强度不达标。
        """
        return validate_password_strength_optional(v)

    @model_validator(mode='after')
    def validate_password_not_username(self) -> Self:
        """验证密码不能包含用户名（当两者都提供时）"""
        validate_password_not_username(self.username, self.password)
        return self


class UserLogin(BaseModel):
    """
    用户登录模型

    字段规范：
    - username: 用户名或邮箱，用于登录验证
    - password: 用户密码，需要进行加密验证
    """
    username: str = Field(
        ...,
        description="用户名或邮箱，用于登录验证",
        examples=["zhangsan", "user@example.com"]
    )
    password: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="用户密码，需要进行加密验证",
        examples=["Secure@123"]
    )

    @field_validator('password')
    @classmethod
    def validate_password(cls, v):
        """验证密码非空。

        Args:
            v: 登录表单中的密码。

        Returns:
            非空时原样返回。

        Raises:
            ValueError: 密码为空。
        """
        if not v:
            raise ValueError('密码不能为空')
        return v


class UserRegister(UserBase):
    """
    用户注册模型（开放注册，分配 viewer 角色）

    字段规范：
    - password: 用户登录密码，长度建议8-30个字符，至少包含字母、数字和特殊字符
    """
    password: str = Field(
        ...,
        description="用户登录密码，长度为8-30个字符，必须包含大小写字母、数字和特殊字符",
        min_length=8,
        max_length=30,
        examples=["Secure@123", "MyP@ss2024"]
    )

    @field_validator('password')
    @classmethod
    def validate_password(cls, v):
        """验证密码强度。

        Args:
            v: 待校验的明文密码。

        Returns:
            校验通过时原样返回。

        Raises:
            ValueError: 密码强度不达标。
        """
        return validate_password_strength(v)

    @model_validator(mode='after')
    def validate_password_not_username(self) -> Self:
        """验证密码不能包含用户名"""
        validate_password_not_username(self.username, self.password)
        return self


class RoleBrief(BaseModel):
    """用户响应中嵌入的精简角色信息"""
    code: str = Field(..., description="角色唯一编码")
    name: str = Field(..., description="角色显示名称")

    model_config = ConfigDict(from_attributes=True)


class UserResponse(BaseModel):
    """
    用户响应模型（只包含公开信息，不暴露内部字段）
    """
    id: int = Field(..., description="用户唯一ID")
    username: str = Field(..., description="用户名")
    # str 而非 EmailStr：响应侧不做输入校验，历史脏数据（如保留域名邮箱）
    # 不得让整个用户列表 500；格式校验是 UserBase 等输入边界的职责
    email: str = Field(..., description="用户邮箱")
    phone: str | None = Field(None, description="用户手机号码")
    # RoleBrief | None：users.role_id 无外键约束，历史/手工数据操作可能留下
    # 悬空角色引用（role 关系加载为 None），响应侧降级为 null 而非 500 用户列表；
    # 角色完整性校验是分配角色的输入边界职责
    role: RoleBrief | None = Field(None, description="用户系统角色，角色引用悬空时为 null")
    is_admin: bool = Field(default=False, description="是否系统管理员（从 role 派生）")
    is_super_admin: bool = Field(default=False, description="是否最高管理员（YAML 配置的初始账号）")
    status: int = Field(..., description="用户状态，0为禁用，1为启用，2为封禁，3为已删除")
    last_login_at: datetime | None = Field(None, description="最后登录时间")
    created_at: datetime = Field(..., description="用户创建时间")
    updated_at: datetime | None = Field(None, description="用户最后更新时间")

    model_config = ConfigDict(from_attributes=True)

    @model_validator(mode='after')
    def _derive_is_admin(self) -> 'UserResponse':
        """从 role.code 派生是否系统管理员"""
        self.is_admin = self.role is not None and self.role.code == 'admin'
        return self


class Token(BaseModel):
    """
    认证令牌模型

    字段规范：
    - access_token: 访问令牌，JWT格式
    - token_type: 令牌类型，通常为"bearer"
    - refresh_token: 刷新令牌（可选）
    - expires_in: 访问令牌过期时间（秒）
    """
    access_token: str = Field(..., description="访问令牌，JWT格式")
    token_type: str = Field(default="bearer", description="令牌类型，通常为'bearer'")
    refresh_token: str | None = Field(None, description="刷新令牌，用于获取新的访问令牌")
    expires_in: int | None = Field(None, description="访问令牌过期时间（秒）")
    must_change_password: bool | None = Field(None, description="是否需要强制修改密码")


class TokenRefresh(BaseModel):
    """
    Token 刷新请求模型
    """
    refresh_token: str = Field(..., description="刷新令牌")


class TokenRefreshResponse(BaseModel):
    """
    Token 刷新响应模型
    """
    access_token: str = Field(..., description="新的访问令牌")
    refresh_token: str = Field(..., description="新的刷新令牌")
    token_type: str = Field(default="bearer", description="令牌类型")
    expires_in: int | None = Field(None, description="访问令牌过期时间（秒）")


class UserMessageResponse(BaseModel):
    """
    通用消息响应模型
    """
    message: str = Field(..., description="响应消息")


class LogoutResponse(UserMessageResponse):
    """
    登出响应模型
    """
    pass


class LogoutRequest(BaseModel):
    """
    登出请求模型（可选携带 refresh_token 一并撤销）

    - 不传 body 或不传 refresh_token 时，仅撤销请求头中的 access token
    - 传入 refresh_token 时同时撤销，防止登出后 7 天内仍可换新 token
    """
    refresh_token: str | None = Field(None, description="刷新令牌（可选，传入则一并撤销）")


class LogoutAllSessionsResponse(BaseModel):
    """
    撤销所有会话响应模型
    """
    message: str = Field(..., description="响应消息")
    revoked_count: int = Field(..., description="已撤销的会话数量")


class TokenData(BaseModel):
    """
    令牌数据模型

    包含用户完整信息，用于无状态认证（不查询数据库）

    字段规范：
    - user_id: 用户ID
    - username: 用户名
    - email: 邮箱
    - role_code: 角色编码
    - is_admin: 是否管理员（从 role_code 派生）
    - status: 状态
    - jti: Token 唯一标识符
    """
    user_id: int | None = Field(None, description="用户ID")
    username: str | None = Field(None, description="用户名")
    email: str | None = Field(None, description="邮箱")
    role_code: str | None = Field(None, description="角色编码")
    is_admin: bool | None = Field(default=False, description="是否管理员")
    status: int | None = Field(default=1, description="状态，1为活跃")
    jti: str | None = Field(None, description="Token 唯一标识符")
    iat: int | None = Field(None, description="Token 签发时间戳")


# ==================== 密码重置 Schema ====================

class ChangePasswordRequest(BaseModel):
    """修改密码请求"""
    old_password: str = Field(..., min_length=1, max_length=128, description="当前密码")
    new_password: str = Field(..., min_length=8, max_length=30, description="新密码")

    @field_validator('new_password')
    @classmethod
    def validate_new_password(cls, v):
        """验证新密码强度。

        Args:
            v: 待校验的新明文密码。

        Returns:
            校验通过时原样返回。

        Raises:
            ValueError: 密码强度不达标。
        """
        return validate_password_strength(v)


class ChangePasswordResponse(BaseModel):
    """修改密码响应"""
    message: str = Field(default="密码修改成功", description="响应消息")


class AdminResetPasswordResponse(BaseModel):
    """管理员重置密码响应"""
    message: str = Field(default="密码已重置", description="响应消息")
    temp_password: str = Field(..., description="临时密码（请通知用户）")
    user_id: int = Field(..., description="用户 ID")


class ForgotPasswordRequest(BaseModel):
    """忘记密码请求"""
    email: EmailStr = Field(..., description="注册邮箱")


class ForgotPasswordResponse(BaseModel):
    """忘记密码响应"""
    message: str = Field(default="如果该邮箱已注册，您将收到重置链接", description="响应消息")


class ResetPasswordRequest(BaseModel):
    """重置密码请求"""
    token: str = Field(..., description="重置令牌")
    new_password: str = Field(..., min_length=8, max_length=30, description="新密码")

    @field_validator('new_password')
    @classmethod
    def validate_new_password(cls, v):
        """验证新密码强度。

        Args:
            v: 待校验的新明文密码。

        Returns:
            校验通过时原样返回。

        Raises:
            ValueError: 密码强度不达标。
        """
        return validate_password_strength(v)


class ResetPasswordResponse(BaseModel):
    """重置密码响应"""
    message: str = Field(default="密码重置成功", description="响应消息")


class MyPermissionsResponse(BaseModel):
    """当前用户权限响应模型"""
    permissions: list[str] = Field(..., description="权限码列表")
    role_code: str | None = Field(None, description="角色编码")
    disabled_apps: list[str] = Field(default_factory=list, description="被禁用的应用代码列表（admin 恒为空）")


# ==================== 应用级权限（deny-list） ====================


class UserAppAccessBase(BaseModel):
    """应用权限基础模型"""
    disabled_apps: list[str] = Field(default_factory=list, description="被禁用的应用代码列表")


class UserAppAccessUpdateRequest(UserAppAccessBase):
    """应用权限更新请求（全量替换被禁用集合）"""

    @field_validator("disabled_apps")
    @classmethod
    def validate_app_codes(cls, v: list[str]) -> list[str]:
        """校验应用代码合法且无重复，非法值直接报错。

        Args:
            v: 待校验的被禁用应用代码列表。

        Returns:
            校验通过时原样返回。

        Raises:
            ValueError: 存在未知应用代码，或列表含重复项。
        """
        from novamind.core.authorization.app_codes import AppCode

        allowed = set(AppCode.ALL)
        illegal = set(v) - allowed
        if illegal:
            raise ValueError(f"未知应用代码: {sorted(illegal)}（合法值: {AppCode.ALL}）")
        if len(v) != len(set(v)):
            raise ValueError("disabled_apps 不允许重复项")
        return v


class UserAppAccessResponse(UserAppAccessBase):
    """应用权限响应模型"""
    user_id: int = Field(..., description="用户ID")

    model_config = ConfigDict(from_attributes=True)
