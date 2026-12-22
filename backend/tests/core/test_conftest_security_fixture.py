"""U-7：conftest autouse 夹具 ``_strong_security_keys`` 兜底行为回归（防 CI 漂移）。

M-05 后 create_app() 对空/仓库公开占位 SECRET_KEY/ENCRYPTION_KEY 拒绝启动；
测试体系依赖 tests/conftest.py 的 autouse 夹具为每个测试注入强随机密钥。
本测试锁定该兜底链路：

1. 夹具在位时首次 create_app() 成功（无 .env 的 CI 环境同样成立）；
2. 测试体内删除两个环境变量（模拟裸环境）后 create_app() 仍成功——
   密钥校验读取的是夹具密钥在位时已完成首次加载的配置单例。

若夹具被移除（漂移），步骤 1 即被启动阻断，本测试失败显性报警。
"""
import pytest

pytestmark = pytest.mark.unit


def test_create_app_not_blocked_by_security_keys(monkeypatch):
    """删密钥环境变量后 create_app() 仍成功（autouse 夹具兜底，不因密钥阻断）。"""
    from fastapi import FastAPI
    from novamind.core.middleware.app_factory import create_app

    # 步骤 1：夹具注入的强密钥在位，首次 create_app() 完成 get_config()
    # 首次加载——夹具被移除时此处即失败（漂移检测点）
    app_first = create_app()
    assert isinstance(app_first, FastAPI)

    # 步骤 2：模拟无密钥裸环境（CI 无 .env 时同效）
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)

    # 仍成功：安全诊断读的是已缓存配置单例（夹具强密钥），不因环境变量
    # 事后缺失而阻断启动
    app_second = create_app()
    assert isinstance(app_second, FastAPI)
