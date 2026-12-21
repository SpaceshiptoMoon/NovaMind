"""
安全配置诊断器

应用启动时检查配置中的安全隐患（占位密钥/弱密码/通配 CORS 等）。
弱值只记录告警日志；SECRET_KEY/ENCRYPTION_KEY 为空或为仓库公开占位值时
阻断启动（见 validate_security_config）——单一部署模式，无环境名门控。
"""

import os
import re
from dataclasses import dataclass

from novamind.core.middleware.structured_logging import get_logger

# .env.example 模板的仓库公开占位值（单一来源，防清单漂移）。
# 同步锚点：tests/core/test_config_placeholder_coverage.py 读仓库根 .env.example
# 双向断言本清单与模板一致；deploy.sh/deploy.ps1 的 ensure_env grep 同一清单。
TEMPLATE_PLACEHOLDER_VALUES = frozenset({
    "your-mysql-password",
    "your-minio-access-key",
    "your-minio-secret-key",
    "your-jwt-secret-key",
    "your-aes256-encryption-key",
    "your-admin-password",
})


@dataclass
class SecurityIssue:
    """安全问题"""
    level: str  # CRITICAL, WARNING, INFO
    category: str  # JWT, PASSWORD, DATABASE, etc.
    message: str
    recommendation: str
    field_path: str


class SecurityConfigValidator:
    """
    安全配置验证器

    检查以下配置：
    - JWT 密钥强度
    - 数据加密密钥（API Key 加密用）
    - 默认密码
    - 数据库连接安全
    - 敏感信息硬编码
    """

    # 不安全的默认密钥模式（全部使用全锚定匹配，避免误报）
    # 顺序很重要：短密钥检查必须在最后，避免误匹配
    INSECURE_SECRET_PATTERNS = [
        r"^your-super-secret-key$",  # 常见占位密钥
        r"^secret$",       # 全锚定
        r"^password$",     # 全锚定
        r"^admin$",        # 全锚定
        r"^test$",         # 全锚定
        r"^development$",  # 全锚定
        r"^change-me$",    # 全锚定
        r"^changeme$",     # 全锚定
        r"^default$",      # 全锚定
        r"^.{1,16}$",  # 短密钥（全锚定，必须在最后）
    ]

    # 不安全的默认密码
    INSECURE_PASSWORDS = [
        "admin",
        "Admin@123456",
        "admin123",
        "password",
        "123456",
        "root",
        "test",
    ]

    def __init__(self):
        """初始化校验器（issues 清单与阻断标记在每次 validate 时重置）。"""
        self.logger = get_logger(__name__)
        self.issues: list[SecurityIssue] = []
        self.blocking = False

    def validate(self, config) -> list[SecurityIssue]:
        """
        验证配置安全性

        Args:
            config: AppConfig 配置对象

        Returns:
            List[SecurityIssue]: 安全问题列表
        """
        self.issues = []

        # 检查 JWT 密钥
        self._check_jwt_secret(config)

        # 检查数据加密密钥
        self._check_encryption_key(config)

        # 检查管理员密码
        self._check_admin_password(config)

        # 检查数据库配置
        self._check_database_config(config)

        # 检查 MinIO 配置
        self._check_minio_config(config)

        # 检查 CORS 配置
        self._check_cors_config(config)

        # 检查环境变量
        self._check_environment()

        # 阻断判定只看「仓库公开已知值」：SECRET_KEY/ENCRYPTION_KEY 为空或命中
        # 模板占位值时启动阻断；其余弱值（短密钥/弱密码/通配 CORS）仍只告警
        self.blocking = (
            self._is_key_blocked(config.security.secret_key)
            or self._is_key_blocked(getattr(config.security, "encryption_key", None))
        )

        return self.issues

    @staticmethod
    def _is_key_blocked(value) -> bool:
        """判断密钥是否属于阻断形态：为空或为仓库公开占位值。"""
        normalized = value or ""
        return not normalized or normalized in TEMPLATE_PLACEHOLDER_VALUES

    def _check_jwt_secret(self, config) -> None:
        """检查 JWT 密钥安全性"""
        secret = config.security.secret_key

        # 检查是否为空
        if not secret:
            self.issues.append(SecurityIssue(
                level="CRITICAL",
                category="JWT",
                message="JWT 密钥未配置",
                recommendation="请设置环境变量 SECRET_KEY 或在配置文件中配置 security.secret_key",
                field_path="security.secret_key",
            ))
            return

        # 检查是否为模板公开占位值（照模板部署即密钥公开，必须显性标出）
        if secret in TEMPLATE_PLACEHOLDER_VALUES:
            self.issues.append(SecurityIssue(
                level="CRITICAL",
                category="JWT",
                message="JWT 密钥使用了仓库公开的模板占位值（等同公开凭据）",
                recommendation="请使用强随机密钥，可通过以下命令生成: python -c \"import secrets; print(secrets.token_hex(32))\"",
                field_path="security.secret_key",
            ))

        # 检查是否为不安全的默认值
        for pattern in self.INSECURE_SECRET_PATTERNS:
            if re.search(pattern, secret, re.IGNORECASE):
                self.issues.append(SecurityIssue(
                    level="CRITICAL",
                    category="JWT",
                    message=f"JWT 密钥使用了不安全的值: {secret[:8]}...",
                    recommendation="请使用强随机密钥，可通过以下命令生成: python -c \"import secrets; print(secrets.token_urlsafe(32))\"",
                    field_path="security.secret_key",
                ))
                break

        # 检查密钥长度
        if len(secret) < 32:
            self.issues.append(SecurityIssue(
                level="WARNING",
                category="JWT",
                message=f"JWT 密钥长度不足 ({len(secret)} 字符)",
                recommendation="建议使用至少 32 字符的随机密钥",
                field_path="security.secret_key",
            ))

    def _check_encryption_key(self, config) -> None:
        """检查数据加密密钥安全性（与 _check_jwt_secret 对称）"""
        key = getattr(config.security, "encryption_key", None)

        # 检查是否为空（ensure_crypto_key 对空密钥抛错，此处提前显性诊断）
        if not key:
            self.issues.append(SecurityIssue(
                level="CRITICAL",
                category="ENCRYPTION",
                message="数据加密密钥未配置",
                recommendation="请设置环境变量 ENCRYPTION_KEY 或在配置文件中配置 security.encryption_key",
                field_path="security.encryption_key",
            ))
            return

        # 检查是否为模板公开占位值
        if key in TEMPLATE_PLACEHOLDER_VALUES:
            self.issues.append(SecurityIssue(
                level="CRITICAL",
                category="ENCRYPTION",
                message="数据加密密钥使用了仓库公开的模板占位值（已加密存储的 API Key 可被解密）",
                recommendation="请使用强随机密钥，可通过以下命令生成: python -c \"import secrets; print(secrets.token_hex(32))\"",
                field_path="security.encryption_key",
            ))

        # 检查密钥长度
        if len(key) < 32:
            self.issues.append(SecurityIssue(
                level="WARNING",
                category="ENCRYPTION",
                message=f"数据加密密钥长度不足 ({len(key)} 字符)",
                recommendation="建议使用至少 32 字符的随机密钥",
                field_path="security.encryption_key",
            ))

    def _check_admin_password(self, config) -> None:
        """检查管理员密码安全性"""
        # YAML ${ADMIN_PASSWORD} 在 env 缺失时可解析为 None，与 dataclass 默认 ""
        # 归一后再做字符串检查；空值与 JWT 分支对称落 CRITICAL 并短路
        password = config.admin.password or ""
        if not password:
            self.issues.append(SecurityIssue(
                level="CRITICAL",
                category="PASSWORD",
                message="管理员密码未配置",
                recommendation="请设置环境变量 ADMIN_PASSWORD 或在配置文件中配置 admin.password",
                field_path="admin.password",
            ))
            return

        # 检查是否为模板公开占位值（首启防线由 create_admin_user 守卫阻断）
        if password in TEMPLATE_PLACEHOLDER_VALUES:
            self.issues.append(SecurityIssue(
                level="CRITICAL",
                category="PASSWORD",
                message="管理员密码使用了仓库公开的模板占位值（等同公开凭据）",
                recommendation="请设置环境变量 ADMIN_PASSWORD 为强密码（8-30 位，含大小写字母/数字/特殊字符）",
                field_path="admin.password",
            ))

        # 检查是否为不安全的默认密码
        for insecure_pwd in self.INSECURE_PASSWORDS:
            if password.lower() == insecure_pwd.lower():
                self.issues.append(SecurityIssue(
                    level="CRITICAL",
                    category="PASSWORD",
                    message="管理员密码使用了不安全的默认值",
                    recommendation="请在配置文件中设置强密码或设置环境变量 ADMIN_PASSWORD",
                    field_path="admin.password",
                ))
                break

        # 检查密码复杂度
        if len(password) < 8:
            self.issues.append(SecurityIssue(
                level="WARNING",
                category="PASSWORD",
                message="管理员密码长度不足",
                recommendation="建议使用至少 8 字符的密码，包含大小写字母、数字和特殊字符",
                field_path="admin.password",
            ))

        # 检查是否包含常见模式
        if not re.search(r"[A-Z]", password):
            self.issues.append(SecurityIssue(
                level="WARNING",
                category="PASSWORD",
                message="管理员密码未包含大写字母",
                recommendation="建议密码包含大小写字母、数字和特殊字符",
                field_path="admin.password",
            ))

    def _check_database_config(self, config) -> None:
        """检查数据库配置安全性"""
        db = config.database

        # 检查是否使用空密码（任何部署形态都不应出现；仅告警不阻断）
        if not db.password:
            self.issues.append(SecurityIssue(
                level="WARNING",
                category="DATABASE",
                message="数据库密码为空",
                recommendation="请设置数据库密码（.env 的 MYSQL_ROOT_PASSWORD）",
                field_path="database.password",
            ))

        # 检查是否为模板公开占位值
        if (db.password or "") in TEMPLATE_PLACEHOLDER_VALUES:
            self.issues.append(SecurityIssue(
                level="CRITICAL",
                category="DATABASE",
                message="数据库密码使用了仓库公开的模板占位值（等同公开凭据）",
                recommendation="请设置数据库密码为强随机值（.env 的 MYSQL_ROOT_PASSWORD）",
                field_path="database.password",
            ))

    def _check_minio_config(self, config) -> None:
        """检查 MinIO 配置安全性"""
        minio = config.minio

        # 检查是否使用默认凭据
        if minio.access_key == "minioadmin" and minio.secret_key == "minioadmin":
            self.issues.append(SecurityIssue(
                level="CRITICAL",
                category="STORAGE",
                message="MinIO 使用默认凭据 minioadmin/minioadmin",
                recommendation="请在配置文件中设置 MinIO 访问密钥",
                field_path="minio.access_key/minio.secret_key",
            ))

        # 检查是否为模板公开占位值（access/secret 任一命中模板占位值即标出，
        # 用集合成员判断可同时覆盖复制粘贴错位）
        access_hit = (minio.access_key or "") in TEMPLATE_PLACEHOLDER_VALUES
        secret_hit = (minio.secret_key or "") in TEMPLATE_PLACEHOLDER_VALUES
        if access_hit or secret_hit:
            self.issues.append(SecurityIssue(
                level="CRITICAL",
                category="STORAGE",
                message="MinIO 凭据使用了仓库公开的模板占位值（等同公开凭据）",
                recommendation="请在配置文件中设置 MinIO 访问密钥为强随机值",
                field_path="minio.access_key/minio.secret_key",
            ))

    def _check_cors_config(self, config) -> None:
        """检查 CORS 配置安全性"""
        cors_origins = getattr(config, "cors_origins", "*")
        if isinstance(cors_origins, str):
            cors_origins = [o.strip() for o in cors_origins.split(",")]

        if "*" in cors_origins:
            self.issues.append(SecurityIssue(
                level="WARNING",
                category="CORS",
                message="CORS 配置允许所有来源（*）——credentials 已被自动禁用；仅当存在跨源 API 消费方时才需要收紧",
                recommendation="有跨源消费方时设置 CORS_ORIGINS 为具体域名，如: https://app.example.com,https://admin.example.com",
                field_path="cors_origins",
            ))

    def _check_environment(self) -> None:
        """校验敏感环境变量已设置且非弱值（SECRET_KEY/MYSQL_ROOT_PASSWORD 等）。"""
        # 检查敏感环境变量是否设置（变量名与根 .env/.env.example 对齐）
        sensitive_vars = [
            ("SECRET_KEY", "JWT 密钥"),
            ("MYSQL_ROOT_PASSWORD", "数据库密码"),
            ("ADMIN_PASSWORD", "管理员密码"),
        ]

        for var_name, description in sensitive_vars:
            value = os.getenv(var_name)
            if value is None:
                self.issues.append(SecurityIssue(
                    level="INFO",
                    category="ENV",
                    message=f"环境变量 {var_name} 未设置",
                    recommendation=f"生产环境建议通过环境变量设置 {description}",
                    field_path=f"env.{var_name}",
                ))



def validate_security_config(config) -> tuple[bool, list[SecurityIssue]]:
    """
    诊断安全配置并记录日志，返回是否可继续启动。

    弱值（短密钥/弱密码/默认凭据/通配 CORS 等）只记 WARNING 告警；
    SECRET_KEY/ENCRYPTION_KEY 为空或为仓库公开占位值时返回 False，
    由调用方（app_factory.create_app）抛错阻断启动。

    Args:
        config: AppConfig 配置对象

    Returns:
        tuple[bool, list[SecurityIssue]]: (是否放行启动, 问题列表)
    """
    validator = SecurityConfigValidator()
    issues = validator.validate(config)

    if validator.blocking:
        validator.logger.error(
            "安全配置诊断发现阻断项（SECRET_KEY/ENCRYPTION_KEY 为空或为仓库公开占位值，拒绝启动）",
            issues_count=len(issues),
        )
    elif issues:
        validator.logger.warning(
            "安全配置诊断发现问题（弱值仅告警，不阻断启动）",
            issues_count=len(issues),
        )

    return not validator.blocking, issues
