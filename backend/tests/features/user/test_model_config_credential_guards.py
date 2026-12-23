"""凭据/端点字段格式守卫回归测试：字段互串与非法声明的边界拦截。

背景（2026-10-06 用户实测）：把 Base URL 粘进 API Key 框，请求带着
``Authorization: Bearer https://...`` 打到厂商侧才变成神秘 401。此类
「字段互串」与「声明值拼错被静默吞掉」是同一类边界校验缺失问题，
统一在 schema 层做厂商无关的格式守卫（通用补丁原则：抽象一层修一类）。

验证不变量：
1. api_key 拒绝 http(s):// 形状（凭据不会是 URL）；
2. base_url 必须 http(s) 开头；
3. extra_config 声明类枚举键（auth_type）非法值显式报错而非静默忽略；
4. 正常凭据/URL/声明全部放行（不误伤）；
5. 三个请求 schema（Create/Update/Test）守卫一致生效；
6. extra_config 数值键域校验（timeout/max_retries/max_concurrent）：
   null/bool/非整数/越界显式报错，service 读取点兜底回落默认（M-11）。
"""
import pytest
from novamind.features.user.schemas.model_config_schema import (
    ModelConfigCreate,
    ModelConfigUpdate,
    ModelTestRequest,
)
from pydantic import ValidationError

pytestmark = pytest.mark.unit


SCHEMAS = [ModelConfigCreate, ModelConfigUpdate, ModelTestRequest]


def _kwargs(schema, **extra) -> dict:
    """按 schema 补齐必填字段，只留测试关注的字段在 extra 里。"""
    base: dict = {}
    if schema is ModelConfigCreate:
        base.update(model_type="llm", protocol="openai", model="m")
    elif schema is ModelTestRequest:
        base.update(model_type="llm", model="m")
    base.update(extra)
    return base


class TestApiKeyNotUrl:
    @pytest.mark.parametrize("schema", SCHEMAS)
    def test_url_in_api_key_rejected(self, schema):
        """把 URL 粘进 API Key 字段：边界立即报错，不再漏到厂商侧。"""
        with pytest.raises(ValidationError, match="API Key 字段填入了 URL"):
            schema(**_kwargs(schema, api_key="https://open.bigmodel.cn/api/anthropic"))

    @pytest.mark.parametrize("schema", SCHEMAS)
    def test_normal_credential_allowed(self, schema):
        """正常凭据（API Key 与 token 两种形状）不误伤。"""
        assert schema(**_kwargs(schema, api_key="a1b2c3d4.e5f6g7h8i9j0k1l2")).api_key == "a1b2c3d4.e5f6g7h8i9j0k1l2"

    @pytest.mark.parametrize("schema", SCHEMAS)
    def test_none_and_empty_allowed(self, schema):
        """None/空串放行（未填凭据是合法状态，由厂商侧校验真伪）。"""
        assert schema(**_kwargs(schema, api_key="")).api_key == ""


class TestBaseUrlScheme:
    @pytest.mark.parametrize("schema", SCHEMAS)
    def test_non_http_base_url_rejected(self, schema):
        """Base URL 非 http(s) 开头：报错。"""
        with pytest.raises(ValidationError, match="Base URL 须以"):
            schema(**_kwargs(schema, base_url="open.bigmodel.cn/api/anthropic", api_key="k"))

    @pytest.mark.parametrize("scheme", ["http://", "https://", "HTTPS://X"])
    def test_http_schemes_allowed(self, scheme):
        """http/https（含大写）与空值放行。"""
        assert ModelConfigCreate(
            model_type="llm", protocol="openai", model="m",
            base_url=scheme + "x.example.com",
        ).base_url == scheme + "x.example.com"
        assert ModelConfigCreate(
            model_type="llm", protocol="openai", model="m", base_url=None,
        ).base_url is None


class TestDeclaredEnumValues:
    def test_invalid_auth_type_rejected_not_silenced(self):
        """auth_type 拼错值：显式报错（静默忽略会让错误漏到运行时）。"""
        with pytest.raises(ValidationError, match="auth_type"):
            ModelConfigCreate(
                model_type="llm", protocol="anthropic", model="m",
                api_key="k", extra_config={"auth_type": "bear"},
            )

    def test_valid_auth_type_allowed(self):
        assert ModelConfigCreate(
            model_type="llm", protocol="anthropic", model="m",
            api_key="k", extra_config={"auth_type": "bearer"},
        ).extra_config == {"auth_type": "bearer"}

    def test_unrelated_extra_config_keys_untouched(self):
        """非声明键（dimension 等）不校验不改动。"""
        cfg = {"dimension": 1024, "timeout": 30}
        assert ModelConfigCreate(
            model_type="embedding", protocol="openai", model="m",
            api_key="k", extra_config=cfg,
        ).extra_config == cfg


class TestExtraConfigNumericRanges:
    """extra_config 数值键域校验（M-11：schema 第一道闸 + service 二道闸）。"""

    @pytest.mark.parametrize("schema", SCHEMAS)
    def test_valid_numeric_config_allowed(self, schema):
        """正例：域内整数全放行（timeout 300 / max_concurrent 8）。"""
        cfg = {"timeout": 300, "max_concurrent": 8}
        assert schema(**_kwargs(schema, api_key="k", extra_config=cfg)).extra_config == cfg

    def test_max_retries_zero_is_valid(self):
        """正例：max_retries=0 合法（表示禁用重试），下界含 0 不误伤。"""
        assert ModelConfigCreate(
            model_type="llm", protocol="openai", model="m",
            extra_config={"max_retries": 0},
        ).extra_config == {"max_retries": 0}

    @pytest.mark.parametrize(
        ("key", "value", "match"),
        [
            ("timeout", None, "须为整数"),
            ("timeout", 0, "越界"),
            ("timeout", 3601, "越界"),
            ("timeout", True, "须为整数"),
            ("timeout", "120", "须为整数"),
            ("max_concurrent", 0, "越界"),
            ("max_concurrent", True, "须为整数"),
            ("max_retries", -1, "越界"),
            ("max_retries", 11, "越界"),
        ],
    )
    def test_invalid_numeric_config_rejected(self, key, value, match):
        """反例：null/越界/bool/非整数显式报错，不再放行到构造层。"""
        with pytest.raises(ValidationError, match=match):
            ModelConfigCreate(
                model_type="llm", protocol="openai", model="m",
                extra_config={key: value},
            )


    def test_update_schema_same_guard(self):
        """Update 请求同样拦截（实例层已退场，仅余 Update 一个带 extra_config 的更新入口）。"""
        from novamind.features.user.schemas.model_config_schema import ModelConfigUpdate

        with pytest.raises(ValidationError, match="须为整数"):
            ModelConfigUpdate(extra_config={"timeout": None})


class TestSnapshotObjectKeys:
    """快照透传键（options/extra_body）须为 JSON 对象（2026-12-23）。

    运行时整包并入调用，写错形态（字符串/数组/数字）会被运行时 isinstance
    静默忽略——边界层显式报错（fail fast），不让坏快照带病上线。
    """

    @pytest.mark.parametrize("schema", SCHEMAS)
    def test_valid_object_keys_allowed(self, schema):
        """正例：对象形态全放行（options 与 extra_body 同时声明）。"""
        cfg = {"options": {"top_k": 20, "repeat_penalty": 1.1}, "extra_body": {"top_k": 40}}
        assert schema(**_kwargs(schema, api_key="k", extra_config=cfg)).extra_config == cfg

    def test_keys_absent_allowed(self):
        """正例：不声明两个键不误伤（既有配置零影响）。"""
        assert ModelConfigCreate(
            model_type="llm", protocol="openai", model="m",
            extra_config={"timeout": 120},
        ).extra_config == {"timeout": 120}

    @pytest.mark.parametrize(
        ("key", "value", "match"),
        [
            ("options", '{"top_k": 20}', "须为 JSON 对象"),
            ("options", 20, "须为 JSON 对象"),
            ("options", ["top_k"], "须为 JSON 对象"),
            ("extra_body", '{"top_k": 40}', "须为 JSON 对象"),
            ("extra_body", None, "须为 JSON 对象"),
            ("client", '{"organization": "org"}', "须为 JSON 对象"),
            ("client", ["organization"], "须为 JSON 对象"),
        ],
    )
    def test_wrong_shape_rejected(self, key, value, match):
        """反例：字符串/数字/数组/null 形态显式报错，不静默失效。"""
        with pytest.raises(ValidationError, match=match):
            ModelConfigCreate(
                model_type="llm", protocol="openai", model="m",
                extra_config={key: value},
            )

    def test_valid_client_dict_allowed(self):
        """正例：client 对象（SDK 构造参数集）原样放行，SDK 自身是校验器。"""
        cfg = {"client": {"organization": "org-1", "default_headers": {"X": "1"}}}
        assert ModelConfigCreate(
            model_type="llm", protocol="openai", model="m",
            extra_config=cfg,
        ).extra_config == cfg

    @pytest.mark.parametrize("schema", SCHEMAS)
    def test_three_schemas_same_guard(self, schema):
        """三个请求 schema（Create/Update/Test）守卫一致生效。"""
        with pytest.raises(ValidationError, match="须为 JSON 对象"):
            schema(**_kwargs(schema, api_key="k", extra_config={"options": "top_k=20"}))


class TestServiceBoundedKnob:
    """service 读取点二道闸：存量脏数据（绕过 schema 直接入库）兜底回落默认。"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (None, 120),      # 键存在但值为 None：.get 默认值不生效的原始危害场景
            ("120", 120),     # 非整数类型回落默认
            (0, 120),         # 越界（<1）回落默认
            (99999, 120),     # 越界（>3600）回落默认
            (300, 300),       # 域内合法值原样通过（不误伤）
        ],
    )
    async def test_llm_timeout_knob_bounded(self, monkeypatch, raw, expected):
        """service 直喂脏 timeout → 构造出的客户端 timeout 收敛到默认/合法值。"""
        from novamind.features.user.schemas.model_config_schema import ModelCredentials
        from novamind.features.user.services import model_config_service
        from novamind.features.user.services.model_config_service import ModelConfigService

        model_config_service._client_cache.clear()  # 隔离模块级缓存

        svc = ModelConfigService(db=None)

        async def fake_credentials(user_id, model_type, model):
            return ModelCredentials(
                protocol="openai", model="m", api_key="sk-test",
                base_url="https://api.example.com/v1",
                extra_config={"timeout": raw},
            )

        monkeypatch.setattr(svc, "get_credentials_by_model", fake_credentials)
        client = await svc.get_llm_client_by_model(user_id=999_001, model="m")
        assert client.timeout == expected
        assert client._max_concurrent == 5  # max_concurrent 未受污染，保持默认

    @pytest.mark.asyncio
    async def test_embedding_timeout_none_falls_back_to_60(self, monkeypatch):
        """embedding 线同款兜底（default 按线传 60），不只修 llm 一处。"""
        from novamind.features.user.schemas.model_config_schema import ModelCredentials
        from novamind.features.user.services import model_config_service
        from novamind.features.user.services.model_config_service import ModelConfigService

        model_config_service._client_cache.clear()

        svc = ModelConfigService(db=None)

        async def fake_credentials(user_id, model_type, model):
            return ModelCredentials(
                protocol="openai", model="e", api_key="sk-test",
                base_url="https://api.example.com/v1",
                extra_config={"timeout": None},
            )

        monkeypatch.setattr(svc, "get_credentials_by_model", fake_credentials)
        client = await svc.get_embedding_client_by_model(user_id=999_002, model="e")
        assert client.timeout == 60

    def test_bounded_knob_unit(self):
        """helper 单元语义：bool 显式回落（bool 是 int 子类，不得穿透）。"""
        from novamind.features.user.services.model_config_service import _bounded_knob

        assert _bounded_knob(True, 120, 1, 3600) == 120
        assert _bounded_knob(False, 120, 1, 3600) == 120
        assert _bounded_knob(3.5, 120, 1, 3600) == 120
        assert _bounded_knob(None, 30, 1, 3600) == 30
        assert _bounded_knob(0, 30, 1, 3600) == 30
        assert _bounded_knob(600, 30, 1, 3600) == 600
