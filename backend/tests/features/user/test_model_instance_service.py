"""单元测试：模型实例服务（ModelInstanceService）。

覆盖（正反两用例）：
- create_instance：目录内厂商 + 加密入库往返 / 未知厂商拒绝 / 自建厂商必填
  base_url 拒绝 / 同厂商实例名冲突
- list_instances：实例 eager 携带模型行 + 密钥脱敏 + 目录 label 回显
- update_instance：api_key 留空不洗密文 + 变更后实例下模型客户端缓存全清
- delete_instance：有绑定模型 409 冲突携清单 / 空实例可删
- add_model：目录类型白名单拒绝 / type_protocols 协议解析（vlm→qwen_video）
  正确传给配置服务并绑定实例

沿用 fake-repo / 桩模式，不走真实 DB 与网络
（见 test_model_config_test_connection_regressions.py 同款约定）。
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
    """注入测试用加密密钥（create_instance 加密路径需要）。"""
    from novamind.shared.utils.crypto import configure_encryption_key

    configure_encryption_key("test-encryption-key-for-model-instance-tests")


# ========== fakes ==========

class _FakeInstanceRepo:
    """内存实例仓储桩。"""

    def __init__(self, instances=None):
        self._instances = {i.id: i for i in (instances or [])}
        self.updated_fields: list[dict] = []
        self.deleted_ids: list[int] = []

    async def get_by_id(self, instance_id):
        return self._instances.get(instance_id)

    async def list_by_user(self, user_id):
        return [i for i in self._instances.values() if i.user_id == user_id]

    async def exists_name(self, user_id, provider, name, exclude_id=None):
        return any(
            i.user_id == user_id and i.provider == provider and i.name == name
            and i.id != exclude_id
            for i in self._instances.values()
        )

    async def create(self, user_id, **kwargs):
        from novamind.features.user.models.user_model_instance import UserModelInstance

        inst = UserModelInstance(
            id=max(self._instances, default=0) + 1,
            user_id=user_id,
            **kwargs,
        )
        inst.created_at = datetime(2026, 1, 1)
        inst.updated_at = datetime(2026, 1, 1)
        self._instances[inst.id] = inst
        return inst

    async def update(self, instance, data):
        for f, v in data.items():
            setattr(instance, f, v)
        self.updated_fields.append(dict(data))
        return instance

    async def delete(self, instance_id):
        self.deleted_ids.append(instance_id)
        return self._instances.pop(instance_id, None) is not None


class _FakeConfigRepo:
    """内存模型配置仓储桩（只需 list_by_instance / get_by_id）。"""

    def __init__(self, configs=None):
        self._configs = list(configs or [])

    async def list_by_instance(self, instance_id):
        return [c for c in self._configs if c.instance_id == instance_id]

    async def get_by_id(self, config_id):
        return next((c for c in self._configs if c.id == config_id), None)


class _RecordingConfigService:
    """ModelConfigService 替身：记录 create_config 调用参数。"""

    def __init__(self):
        self.calls: list[dict] = []
        self.cleared: list[tuple] = []

    async def _get_user_instances_map(self, user_id):
        return {}

    async def _build_response(self, config, instance_map=None):
        return config

    def _clear_client_cache(self, user_id, model_type, model):
        self.cleared.append((user_id, model_type, model))

    async def create_config(self, data, user_id, instance_id=None):
        self.calls.append({"data": data, "user_id": user_id, "instance_id": instance_id})
        return {"ok": True}


def _make_instance(provider="openai", name="主账号", base_url="https://api.openai.com/v1", api_key=None):
    from novamind.features.user.models.user_model_instance import UserModelInstance

    inst = UserModelInstance(
        id=1, user_id=10, provider=provider, protocol="openai",
        name=name, base_url=base_url, api_key=api_key, extra_config=None,
    )
    inst.created_at = datetime(2026, 1, 1)
    inst.updated_at = datetime(2026, 1, 1)
    return inst


def _make_config(instance_id=1, model="gpt-4o", model_type=1):
    from novamind.features.user.models.user_model_config import UserModelConfig

    cfg = UserModelConfig(
        id=100, user_id=10, model_type=model_type, protocol="openai",
        model=model, base_url=None, api_key=None, extra_config=None,
        instance_id=instance_id, is_default=False,
    )
    cfg.created_at = datetime(2026, 1, 1)
    cfg.updated_at = datetime(2026, 1, 1)
    return cfg


def _make_service(monkeypatch, instances=None, configs=None, recording=None):
    """构造实例服务：仓储换桩（同步挂到内部 config_service）、缓存清理换记录器。"""
    from novamind.features.user.services.model_instance_service import ModelInstanceService

    svc = ModelInstanceService(db=None)
    svc.instance_repo = _FakeInstanceRepo(instances)
    svc.config_repo = _FakeConfigRepo(configs)
    if recording is not None:
        svc.config_service = recording
    else:
        # 真实 config_service 的仓储也换成同一组桩（_get_user_instances_map 等复用）
        svc.config_service.instance_repo = svc.instance_repo
        svc.config_service.repo = svc.config_repo
    cleared: list[tuple] = []
    monkeypatch.setattr(
        svc.config_service, "_clear_client_cache",
        lambda *a: _record_clear(cleared, a),
    )
    svc._cleared = cleared
    return svc


async def _record_clear(cleared, args):
    cleared.append(tuple(args))


# ========== create_instance ==========


class TestCreateInstance:
    async def test_create_encrypts_key_and_persists(self, monkeypatch):
        """正例：目录内厂商创建成功，api_key 加密落库可解密往返。"""
        from novamind.shared.utils.crypto import decrypt_api_key_async

        svc = _make_service(monkeypatch)
        from novamind.features.user.schemas.model_config_schema import ModelInstanceCreate

        resp = await svc.create_instance(
            ModelInstanceCreate(provider="deepseek", name="主账号", api_key="sk-test-123"),
            user_id=10,
        )
        assert resp.provider == "deepseek"
        assert resp.label == "DeepSeek"
        assert resp.api_key == "****"
        assert resp.api_key_configured is True
        stored = svc.instance_repo._instances[resp.id]
        assert stored.api_key != "sk-test-123"  # 已加密
        assert await decrypt_api_key_async(stored.api_key) == "sk-test-123"

    async def test_unknown_provider_rejected(self, monkeypatch):
        """反例：目录外厂商显式拒绝。"""
        from novamind.features.user.exceptions import ModelProviderUnknownError
        from novamind.features.user.schemas.model_config_schema import ModelInstanceCreate

        svc = _make_service(monkeypatch)
        with pytest.raises(ModelProviderUnknownError):
            await svc.create_instance(
                ModelInstanceCreate(provider="no_such_vendor", name="x"), user_id=10,
            )

    async def test_local_provider_requires_base_url(self, monkeypatch):
        """反例：自建厂商（Ollama）缺 base_url 被拦截。"""
        from novamind.features.user.exceptions import ModelInstanceValidationError
        from novamind.features.user.schemas.model_config_schema import ModelInstanceCreate

        svc = _make_service(monkeypatch)
        with pytest.raises(ModelInstanceValidationError, match="Base URL"):
            await svc.create_instance(
                ModelInstanceCreate(provider="ollama", name="本地"), user_id=10,
            )

    async def test_duplicate_name_rejected(self, monkeypatch):
        """反例：同用户同厂商下实例名唯一。"""
        from novamind.features.user.exceptions import ModelInstanceAlreadyExistsError
        from novamind.features.user.schemas.model_config_schema import ModelInstanceCreate

        existing = _make_instance(name="主账号")
        svc = _make_service(monkeypatch, instances=[existing])
        with pytest.raises(ModelInstanceAlreadyExistsError):
            await svc.create_instance(
                ModelInstanceCreate(provider="openai", name="主账号"), user_id=10,
            )


# ========== list_instances ==========


class TestListInstances:
    async def test_lists_models_and_masks_key(self, monkeypatch):
        """正例：实例 eager 携带模型行；密钥脱敏；label 来自目录。"""
        inst = _make_instance(api_key="cipher")
        cfg = _make_config()
        svc = _make_service(monkeypatch, instances=[inst], configs=[cfg])

        resp = await svc.list_instances(user_id=10)
        assert resp.total == 1
        item = resp.items[0]
        assert item.label == "OpenAI"
        assert item.api_key == "****"
        assert item.api_key_configured is True
        assert [m.model for m in item.models] == ["gpt-4o"]

    async def test_other_user_isolated(self, monkeypatch):
        """反例：用户隔离——别人看不到我的实例。"""
        svc = _make_service(monkeypatch, instances=[_make_instance()])
        resp = await svc.list_instances(user_id=99)
        assert resp.total == 0


# ========== update_instance ==========


class TestUpdateInstance:
    async def test_empty_api_key_keeps_original(self, monkeypatch):
        """正例：api_key 留空（None/空串语义）不改原密文。"""
        inst = _make_instance(api_key="ENC-CIPHERTEXT")
        svc = _make_service(monkeypatch, instances=[inst])
        from novamind.features.user.schemas.model_config_schema import ModelInstanceUpdate

        await svc.update_instance(10, 1, ModelInstanceUpdate(name="新名字"))
        assert inst.name == "新名字"
        assert inst.api_key == "ENC-CIPHERTEXT"  # 未洗掉

    async def test_credential_change_clears_bound_model_caches(self, monkeypatch):
        """正例：实例凭据变更后，其下全部模型的客户端缓存逐个失效。"""
        inst = _make_instance()
        rows = [
            _make_config(instance_id=1, model="gpt-4o", model_type=1),
            _make_config(instance_id=1, model="text-embedding-3-small", model_type=2),
        ]
        svc = _make_service(monkeypatch, instances=[inst], configs=rows)
        from novamind.features.user.schemas.model_config_schema import ModelInstanceUpdate

        await svc.update_instance(10, 1, ModelInstanceUpdate(base_url="https://new.example.com"))
        assert svc._cleared == [
            (10, "llm", "gpt-4o"),
            (10, "embedding", "text-embedding-3-small"),
        ]

    async def test_rename_conflict_rejected(self, monkeypatch):
        """反例：改名为同厂商已有实例名被拒。"""
        insts = [_make_instance(name="主账号"), _make_instance(name="备用")]
        insts[1].id = 2
        svc = _make_service(monkeypatch, instances=insts)
        from novamind.features.user.exceptions import ModelInstanceAlreadyExistsError
        from novamind.features.user.schemas.model_config_schema import ModelInstanceUpdate

        with pytest.raises(ModelInstanceAlreadyExistsError):
            await svc.update_instance(10, 1, ModelInstanceUpdate(name="备用"))


# ========== delete_instance ==========


class TestDeleteInstance:
    async def test_delete_with_models_conflicts(self, monkeypatch):
        """反例：实例下仍有模型行 → 409 冲突并携清单，不删。"""
        inst = _make_instance()
        svc = _make_service(monkeypatch, instances=[inst], configs=[_make_config()])
        from novamind.features.user.exceptions import ModelInstanceDeleteConflictError

        with pytest.raises(ModelInstanceDeleteConflictError) as exc_info:
            await svc.delete_instance(10, 1)
        assert exc_info.value.models[0]["name"] == "gpt-4o"
        assert svc.instance_repo.deleted_ids == []

    async def test_empty_instance_deletable(self, monkeypatch):
        """正例：空实例（无绑定模型）可删。"""
        svc = _make_service(monkeypatch, instances=[_make_instance()])
        await svc.delete_instance(10, 1)
        assert svc.instance_repo.deleted_ids == [1]

    async def test_foreign_instance_not_found(self, monkeypatch):
        """反例：他人实例按不存在处理（归属校验）。"""
        svc = _make_service(monkeypatch, instances=[_make_instance()])
        from novamind.features.user.exceptions import ModelInstanceNotFoundError

        with pytest.raises(ModelInstanceNotFoundError):
            await svc.delete_instance(user_id=99, instance_id=1)


# ========== add_model ==========


class TestAddModel:
    async def test_type_not_in_catalog_rejected(self, monkeypatch):
        """反例：DeepSeek 实例下注册 embedding（目录不支持该类型）被拒。"""
        inst = _make_instance(provider="deepseek")
        svc = _make_service(monkeypatch, instances=[inst])
        from novamind.features.user.exceptions import ModelProviderTypeMismatchError
        from novamind.features.user.schemas.model_config_schema import AddInstanceModelRequest

        with pytest.raises(ModelProviderTypeMismatchError):
            await svc.add_model(10, 1, AddInstanceModelRequest(model_type="embedding", model="x"))

    async def test_vlm_resolves_qwen_video_protocol(self, monkeypatch):
        """正例：百炼实例下注册 vlm_video → 协议解析为 qwen_video 并绑定实例。"""
        recording = _RecordingConfigService()
        inst = _make_instance(provider="dashscope_bailian")
        svc = _make_service(monkeypatch, instances=[inst], recording=recording)
        from novamind.features.user.schemas.model_config_schema import AddInstanceModelRequest

        await svc.add_model(10, 1, AddInstanceModelRequest(model_type="vlm_video", model="qwen-vl-max"))
        call = recording.calls[0]
        assert call["data"].protocol == "qwen_video"
        assert call["instance_id"] == 1
        assert call["data"].model_type == "vlm_video"

    async def test_vlm_image_uses_base_protocol(self, monkeypatch):
        """正例：OpenAI 实例下注册 vlm_image → 走厂商主协议 openai（图片无需视频扩展）。"""
        recording = _RecordingConfigService()
        inst = _make_instance(provider="openai")
        svc = _make_service(monkeypatch, instances=[inst], recording=recording)
        from novamind.features.user.schemas.model_config_schema import AddInstanceModelRequest

        await svc.add_model(10, 1, AddInstanceModelRequest(model_type="vlm_image", model="gpt-4o"))
        call = recording.calls[0]
        assert call["data"].protocol == "openai"
        assert call["data"].model_type == "vlm_image"

    async def test_llm_uses_base_protocol(self, monkeypatch):
        """正例（不误伤）：OpenAI 实例下注册 llm → 保持 openai 协议。"""
        recording = _RecordingConfigService()
        inst = _make_instance(provider="openai")
        svc = _make_service(monkeypatch, instances=[inst], recording=recording)
        from novamind.features.user.schemas.model_config_schema import AddInstanceModelRequest

        await svc.add_model(10, 1, AddInstanceModelRequest(model_type="llm", model="gpt-4o"))
        assert recording.calls[0]["data"].protocol == "openai"
