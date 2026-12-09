"""运行时引导：外部脚本/维护工具的官方初始化入口。

app 进程由 startup_manager 完成装配；脱离应用启动期的脚本（docker exec、
维护任务等）在触碰加密凭据前调用 ``ensure_crypto_key()`` 即可完成初始化。
幂等：重复调用零副作用。
"""
from novamind.shared.utils.crypto import configure_encryption_key, set_default_key_resolver

_crypto_ready = False


def ensure_crypto_key() -> None:
    """从 YAML 配置装配加密密钥（幂等）。读不到密钥时抛配置错误，不静默跳过。"""
    global _crypto_ready
    if _crypto_ready:
        return
    # 函数级 import：避免 core→setting 的 import 边在模块加载期固化
    from novamind.setting.yaml_config import get_config

    key = get_config().security.encryption_key
    if not key:
        raise ValueError("配置文件缺少 security.encryption_key，无法初始化加密密钥")
    configure_encryption_key(key)
    # 依赖倒置：注册解析器，任何后续懒解析场景也取得到密钥
    set_default_key_resolver(lambda: get_config().security.encryption_key)
    _crypto_ready = True
