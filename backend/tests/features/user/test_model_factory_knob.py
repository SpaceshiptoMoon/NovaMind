"""U-5：rerank/embedding 工厂 timeout 旋钮两线默认（30/60）与 _bounded_knob 收敛回归。

工厂线：``get_rerank_client_by_model`` 的 timeout 默认 30、
``get_embedding_client_by_model`` 的 timeout 默认 60（schema validator 是写入口
第一道闸，``_bounded_knob`` 是读取点二道闸）。本文件锁定：

- None/0/越界/bool/非整数 → 回落各自默认（30/60），毒值不直达构造层；
- 合法闭区间值直通（含 max_retries 的 lo=0 合法语义）。
"""
from types import SimpleNamespace

import novamind.features.user.services.model_config_service as mcs_module
import pytest
from novamind.features.user.services.model_config_service import (
    ModelConfigService,
    _bounded_knob,
    _client_cache,
    _key_locks,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_module_cache():
    """模块级缓存/锁表是进程全局的，测试前后清空（对齐 test_model_client_cache_locks 先例）。"""
    _client_cache.clear()
    _key_locks.clear()
    yield
    _client_cache.clear()
    _key_locks.clear()


# ==================== _bounded_knob 纯函数矩阵 ====================


class TestBoundedKnobMatrix:
    """异常输入回落默认、合法输入直通（以 timeout 两线为基准域）。"""

    @pytest.mark.parametrize(
        "bad_value",
        [None, 0, -1, 99999, True, False, "60", 3.5, [60]],
        ids=["none", "zero", "below-lo", "above-hi", "bool-true", "bool-false",
             "str", "float", "list"],
    )
    def test_bad_values_fall_back_to_default(self, bad_value):
        assert _bounded_knob(bad_value, 30, 1, 3600) == 30
        assert _bounded_knob(bad_value, 60, 1, 3600) == 60

    @pytest.mark.parametrize("legal_value", [1, 30, 60, 45, 3600])
    def test_legal_values_pass_through(self, legal_value):
        assert _bounded_knob(legal_value, 30, 1, 3600) == legal_value
        assert _bounded_knob(legal_value, 60, 1, 3600) == legal_value

    def test_zero_is_legal_when_lo_is_zero(self):
        """max_retries 线 lo=0：0 表示禁用重试，是合法直通而非回落默认。"""
        assert _bounded_knob(0, 3, 0, 10) == 0


# ==================== 工厂线默认值缝合 ====================


class _ClientRecorder:
    """替身工厂：捕获 kwargs、返回可辨识哨兵客户端。"""

    def __init__(self, tag: str):
        self.tag = tag
        self.kwargs: dict | None = None

    def __call__(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(_sentinel=self.tag)


def _make_service() -> ModelConfigService:
    """构造不触 DB 的 service（get_credentials_by_model 由用例注入桩）。"""
    svc = ModelConfigService.__new__(ModelConfigService)
    return svc


def _install_credentials(svc: ModelConfigService, extra_config: dict | None) -> None:
    """注入凭据桩：模拟 repo 读出的模型配置行（凭证解密归 repo，此处给明文替身）。"""

    async def _stub(user_id: int, model_type: str, model: str):
        return SimpleNamespace(
            protocol="openai",
            api_key="k",
            base_url="http://stub.local",
            model=model,
            extra_config=extra_config,
        )

    svc.get_credentials_by_model = _stub


async def _call_factory(svc: ModelConfigService, line: str, extra_config: dict | None,
                        monkeypatch_recorder: _ClientRecorder, monkeypatch) -> object:
    """清缓存后调用对应线的工厂方法，返回捕获的 kwargs。"""
    monkeypatch.setattr(
        mcs_module,
        "create_rerank_client" if line == "rerank" else "create_embedding_client",
        monkeypatch_recorder,
    )
    user_id, model = 990001, f"u5-knob-{line}-{id(extra_config)}"
    cache_key = f"{user_id}:{line}:{model}"
    _install_credentials(svc, extra_config)
    mcs_module._client_cache.pop(cache_key, None)
    try:
        if line == "rerank":
            return await svc.get_rerank_client_by_model(user_id, model)
        return await svc.get_embedding_client_by_model(user_id, model)
    finally:
        mcs_module._client_cache.pop(cache_key, None)


class TestFactoryTimeoutKnobDefaults:
    """经真实工厂方法验证：默认值缝合在正确的线（rerank 30 / embedding 60）。"""

    @pytest.mark.asyncio
    async def test_rerank_timeout_defaults_to_30_on_poison(self, monkeypatch):
        """rerank 线：None/0/bool/越界 → 默认 30；毒值不直达构造层。"""
        svc = _make_service()
        for extra in (
            {"timeout": None}, {"timeout": 0}, {"timeout": True},
            {"timeout": 99999},
        ):
            recorder = _ClientRecorder("rerank")
            await _call_factory(svc, "rerank", extra, recorder, monkeypatch)
            assert recorder.kwargs["timeout"] == 30, f"extra_config={extra!r} 未回落 30"

    @pytest.mark.asyncio
    async def test_rerank_timeout_legal_passthrough(self, monkeypatch):
        """rerank 线：合法值 45 直通（不是两线默认也不是 llm 线的 120）。"""
        recorder = _ClientRecorder("rerank")
        await _call_factory(_make_service(), "rerank", {"timeout": 45},
                            recorder, monkeypatch)
        assert recorder.kwargs["timeout"] == 45

    @pytest.mark.asyncio
    async def test_embedding_timeout_defaults_to_60_on_poison(self, monkeypatch):
        """embedding 线：None/0/bool/越界 → 默认 60（不用 rerank 线的 30）。"""
        svc = _make_service()
        for extra in (
            {"timeout": None}, {"timeout": 0}, {"timeout": False},
            {"timeout": -1},
        ):
            recorder = _ClientRecorder("embedding")
            await _call_factory(svc, "embedding", extra, recorder, monkeypatch)
            assert recorder.kwargs["timeout"] == 60, f"extra_config={extra!r} 未回落 60"

    @pytest.mark.asyncio
    async def test_embedding_timeout_legal_passthrough(self, monkeypatch):
        """embedding 线：合法值 90 直通。"""
        recorder = _ClientRecorder("embedding")
        await _call_factory(_make_service(), "embedding", {"timeout": 90},
                            recorder, monkeypatch)
        assert recorder.kwargs["timeout"] == 90

    @pytest.mark.asyncio
    async def test_factory_timeout_isolated_between_lines(self, monkeypatch):
        """两线对照：同一毒值 None 下 rerank=30 与 embedding=60 互不串线。"""
        svc = _make_service()
        rerank_recorder = _ClientRecorder("rerank")
        await _call_factory(svc, "rerank", {"timeout": None}, rerank_recorder, monkeypatch)
        embedding_recorder = _ClientRecorder("embedding")
        await _call_factory(svc, "embedding", {"timeout": None}, embedding_recorder, monkeypatch)
        assert rerank_recorder.kwargs["timeout"] == 30
        assert embedding_recorder.kwargs["timeout"] == 60

    @pytest.mark.asyncio
    async def test_missing_extra_config_uses_defaults(self, monkeypatch):
        """extra_config 整体缺失（None）→ 两线各落默认（``(c.extra_config or {})`` 兜底）。"""
        svc = _make_service()
        rerank_recorder = _ClientRecorder("rerank")
        await _call_factory(svc, "rerank", None, rerank_recorder, monkeypatch)
        assert rerank_recorder.kwargs["timeout"] == 30
        embedding_recorder = _ClientRecorder("embedding")
        await _call_factory(svc, "embedding", None, embedding_recorder, monkeypatch)
        assert embedding_recorder.kwargs["timeout"] == 60
