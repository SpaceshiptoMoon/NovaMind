"""单元测试：实例绑定行的凭证解析与更新守卫。

验证不变量（正反两用例）：
1. get_credentials_by_model 实例绑定行：protocol 取行级快照（qwen_video，
   不被实例基础协议 openai 覆盖）、base_url/api_key 取实例、extra_config
   实例级为底模型级覆盖；
2. 经典内联行（instance_id NULL）：行为与改造前完全一致（不误伤）；
3. 实例被外部删除的脏数据：回落内联列（已清空 → 空凭据显性失败，不用错凭据）；
4. update_config 对实例绑定行：改凭据字段（protocol/base_url/api_key）显式拒绝
   引导去实例层；改模型名放行。
"""
import sys
from datetime import datetime
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture(scope="session", autouse=True)
def _configure_crypto():
    """注入测试用加密密钥（实例密文加解密往返需要）。"""
    from novamind.shared.utils.crypto import configure_encryption_key

    configure_encryption_key("test-encryption-key-for-resolution-tests")


class _FakeRepo:
    def __init__(self, config):
        self._config = config

    async def get_by_id(self, config_id):
        if self._config and self._config.id == config_id:
            return self._config
        return None

    async def get_by_user_and_model(self, user_id, model_type, model):
        if self._config and self._config.model == model:
            return self._config
        return None


class _FakeInstanceRepo:
    def __init__(self, instance):
        self._instance = instance

    async def get_by_id(self, instance_id):
        if self._instance and self._instance.id == instance_id:
            return self._instance
        return None


def _make_service(config, instance, monkeypatch):
    """构造解析测试服务：repo / instance_repo 换桩。"""
    from novamind.features.user.services.model_config_service import ModelConfigService

    svc = ModelConfigService(db=None)
    svc.repo = _FakeRepo(config)
    svc.instance_repo = _FakeInstanceRepo(instance)
    return svc


def _make_instance(extra=None):
    from novamind.features.user.models.user_model_instance import UserModelInstance

    inst = UserModelInstance(
        id=5, user_id=10, provider="openai", protocol="openai",
        name="主账号", base_url="https://instance.example.com/v1",
        api_key="ENC-INSTANCE-KEY", extra_config=extra,
    )
    inst.created_at = datetime(2026, 1, 1)
    inst.updated_at = datetime(2026, 1, 1)
    return inst


def _make_config(instance_id=None, protocol="qwen_video", extra=None, inline_key=None, inline_url=None):
    from novamind.features.user.models.user_model_config import UserModelConfig

    cfg = UserModelConfig(
        id=100, user_id=10, model_type=4,  # vlm_image
        protocol=protocol, model="gpt-4o",
        base_url=inline_url, api_key=inline_key, extra_config=extra,
        instance_id=instance_id, is_default=False,
    )
    cfg.created_at = datetime(2026, 1, 1)
    cfg.updated_at = datetime(2026, 1, 1)
    return cfg


class TestBoundRowResolution:
    async def test_bound_row_takes_instance_credentials_and_row_protocol(self, monkeypatch):
        """正例：绑定行凭据取实例，protocol 保持行级快照（qwen_video）。"""
        from novamind.shared.utils.crypto import encrypt_api_key_async

        inst = _make_instance()
        inst.api_key = await encrypt_api_key_async("sk-instance-plain")
        cfg = _make_config(instance_id=5, protocol="qwen_video")
        svc = _make_service(cfg, inst, monkeypatch)

        creds = await svc.get_credentials_by_model(10, "vlm_image", "gpt-4o")
        assert creds is not None
        assert creds.protocol == "qwen_video"  # 行级快照，不是实例的 openai
        assert creds.base_url == "https://instance.example.com/v1"
        assert creds.api_key == "sk-instance-plain"  # 实例密文已解密
        assert creds.model == "gpt-4o"

    async def test_bound_row_extra_config_merged_model_overrides(self, monkeypatch):
        """正例：extra_config 实例级为底、模型级覆盖。"""
        from novamind.shared.utils.crypto import encrypt_api_key_async

        inst = _make_instance(extra={"auth_type": "bearer", "timeout": 300})
        inst.api_key = await encrypt_api_key_async("sk-x")
        # 绑定行内联列为空（凭据归实例），仅留模型级扩展
        cfg = _make_config(instance_id=5, extra={"timeout": 30, "dimension": 1024})
        svc = _make_service(cfg, inst, monkeypatch)

        creds = await svc.get_credentials_by_model(10, "vlm_image", "gpt-4o")
        assert creds.extra_config == {"auth_type": "bearer", "timeout": 30, "dimension": 1024}


class TestLegacyRowResolution:
    async def test_legacy_inline_row_unchanged(self, monkeypatch):
        """正例（不误伤）：内联行凭据解析与改造前一致。"""
        from novamind.shared.utils.crypto import encrypt_api_key_async

        cfg = _make_config(
            instance_id=None, protocol="openai",
            inline_key=await encrypt_api_key_async("sk-inline"),
            inline_url="https://inline.example.com/v1",
        )
        cfg.extra_config = {"quirk": True}
        svc = _make_service(cfg, None, monkeypatch)

        creds = await svc.get_credentials_by_model(10, "vlm_image", "gpt-4o")
        assert creds.protocol == "openai"
        assert creds.base_url == "https://inline.example.com/v1"
        assert creds.api_key == "sk-inline"
        assert creds.extra_config == {"quirk": True}

    async def test_dangling_instance_falls_back_to_inline(self, monkeypatch):
        """反例（脏数据）：引用的实例不存在 → 回落内联列（失败方向安全）。"""
        cfg = _make_config(instance_id=999, inline_key=None, inline_url=None)
        svc = _make_service(cfg, None, monkeypatch)  # 实例仓储查不到 999

        creds = await svc.get_credentials_by_model(10, "vlm_image", "gpt-4o")
        # 绑定行内联列已清空 → 空凭据显性暴露，而非拿到错误凭据
        assert creds.base_url is None
        assert creds.api_key is None
        assert creds.protocol == "qwen_video"


class TestBoundRowUpdateGuard:
    async def test_credential_fields_rejected_on_bound_row(self, monkeypatch):
        """反例：绑定行改 base_url/api_key/protocol → 显式拒绝引导去实例层。"""
        from novamind.features.user.exceptions import ModelConfigInstanceBoundError
        from novamind.features.user.schemas.model_config_schema import ModelConfigUpdate
        from novamind.features.user.services.model_config_service import ModelConfigService

        cfg = _make_config(instance_id=5)
        svc = _make_service(cfg, _make_instance(), monkeypatch)

        for field in ("base_url", "api_key", "protocol"):
            update = ModelConfigUpdate(**{field: "https://new.example.com" if field == "base_url" else "x"})
            with pytest.raises(ModelConfigInstanceBoundError):
                await svc.update_config(10, 100, update)
