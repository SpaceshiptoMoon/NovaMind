"""
应用工厂模块
负责创建和配置FastAPI应用实例
"""

import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from novamind.core.security.config_validator import validate_security_config
from novamind.setting.yaml_config import get_config
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from .app_gate import AppGateMiddleware
from .exceptions import setup_exception_handlers
from .rate_limit import get_limiter, rate_limit_exceeded_handler
from .router_manager import RouterManager
from .startup_manager import AppLifespanManager
from .structured_logging import get_logger, setup_structured_logging
from .trace_middleware import TraceIDMiddleware

logger = get_logger(__name__)

# 运行形态诊断入口：main.py 经环境变量把 --workers 传入每个 worker 子进程。
# 环境变量缺失（uvicorn/gunicorn CLI 直接启动）时退回进程名探测——worker
# 子进程名非 MainProcess（reload 子进程经 argv --reload 排除，属开发形态）。
_WORKERS_ENV = "NOVAMIND_WORKERS"


def _detect_worker_shape() -> tuple[int, str]:
    """推断运行形态：返回 (worker 数信号, 来源描述)。

    信号优先级：
    1. 环境变量显式声明（经 main.py 启动，最高置信）；
    2. 环境变量缺失时进程名探测——uvicorn --workers / gunicorn 的 worker
       子进程经 multiprocessing spawn，进程名非 MainProcess。
    无信号时按 1（MainProcess 或 reload 开发子进程）。
    """
    raw = os.environ.get(_WORKERS_ENV)
    if raw is not None:
        try:
            return max(1, int(raw)), "env"
        except ValueError:
            pass  # 非整数值视同缺失，走进程探测
    import multiprocessing
    import sys

    if multiprocessing.current_process().name != "MainProcess" and "--reload" not in sys.argv:
        return 2, "process"  # 数值无关紧要，>1 即触发告警
    return 1, "default"


def _diagnose_runtime_shape() -> None:
    """启动期运行形态诊断（只告警不阻断）：多 worker 部署检测。

    本服务按单 worker 进程设计（WS 路由表/断连审批路由表/进程级锁/嵌入式
    任务 consumer 均为进程内状态），多 worker 部署会产生静默故障。边界清单
    与演进路径见 docs/single-process-boundary-conventions.md。
    """
    workers, source = _detect_worker_shape()
    if workers <= 1:
        return
    if source == "process":
        logger.warning(
            "运行形态诊断：检测到疑似多进程运行形态（仅告警，不阻断启动）",
            hint="uvicorn/gunicorn worker 子进程内运行且未经 main.py 声明 worker 数——"
                 "本服务按单进程设计，多 worker 会静默故障，请确认 --workers 1；"
                 "详见 docs/single-process-boundary-conventions.md",
        )
    else:
        logger.warning(
            "运行形态诊断：检测到多 worker 部署（仅告警，不阻断启动）",
            workers=workers,
            hint="本服务按单进程设计，WS 路由/断连续跑审批/任务消费会静默故障，"
                 "请回退 --workers 1；详见 docs/single-process-boundary-conventions.md",
        )


def create_app() -> FastAPI:
    """
    创建并配置FastAPI应用实例
    """
    # 设置结构化日志
    setup_structured_logging()

    # 加载配置
    config = get_config()

    # 启动期安全配置诊断：弱值（弱密钥/通配 CORS 等）只告警不阻断；
    # SECRET_KEY/ENCRYPTION_KEY 为空或为仓库公开占位值时阻断启动（M-05，
    # 规则文本见 AGENTS.md/CLAUDE.md 硬规则「部署密码禁止弱值」）
    security_ok, _ = validate_security_config(config)
    if not security_ok:
        raise ValueError(
            "SECRET_KEY/ENCRYPTION_KEY 为空或为仓库公开占位值，拒绝启动；"
            "请在仓库根 .env 设置强随机密钥"
            "（python -c \"import secrets; print(secrets.token_hex(32))\"）"
        )

    # 启动期运行形态诊断（只告警不阻断：多 worker 部署检测）
    _diagnose_runtime_shape()

    # 初始化路由管理器
    router_manager = RouterManager()

    # 创建应用生命周期管理器
    lifespan_manager = AppLifespanManager()

    # 创建FastAPI应用实例（docs 常开；公网部署由 nginx 不反代 /docs 挡在入口层）
    app = FastAPI(
        title=config.project.name,
        version=config.project.version,
        description=config.project.description,
        lifespan=lifespan_manager.lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # 设置异常处理器（包含所有模块的异常注册）
    setup_exception_handlers(app)

    # 配置速率限制
    app.state.limiter = get_limiter()
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
    # 注册中间件使 default_limits（100/minute）对未显式标注限流的路由生效
    app.add_middleware(SlowAPIMiddleware)

    # 添加中间件（注意：中间件的顺序很重要）
    _add_middleware(app, config)

    # 注册路由
    _register_routes(app, router_manager)

    return app


def _add_middleware(app: FastAPI, config):
    """
    添加中间件

    注意：FastAPI 中间件执行顺序与添加顺序相反
    最后添加的中间件最先执行
    """
    # 1. Trace ID 中间件（最后添加，最先执行）
    app.add_middleware(TraceIDMiddleware)

    # 2. 应用门禁中间件：先于 CORS 添加（add_middleware 是 insert(0)，后添加的在
    #    更外层），CORS 成为最外层后，AppGate 的 403 短路响应回程会经过 CORS、
    #    带上 CORS 头，前端拦截器能正常读取错误体
    app.add_middleware(AppGateMiddleware)

    # 3. CORS 中间件（最后添加 → 最外层，包裹包括 AppGate 403 在内的全部响应）
    cors_origins = _get_cors_origins(config)

    # 安全检查：通配符与 credentials 组合不安全
    # 默认禁用 credentials，仅在配置了具体域名时才考虑启用
    allow_credentials = False
    if cors_origins and "*" not in cors_origins:
        allow_credentials = True
    elif "*" in cors_origins:
        # 记录警告日志
        get_logger(__name__).warning(
            "CORS 配置警告: allow_origins 包含通配符 '*'，已禁用 credentials。"
            "生产环境请配置具体的允许域名。"
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=allow_credentials,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-Request-ID",
            "X-Space-ID",
            "Accept",
            "Origin",
        ],
        expose_headers=["X-Request-ID", "X-Trace-ID"],
        max_age=600,
    )


def _register_routes(app: FastAPI, router_manager: RouterManager):
    """把 RouterManager 汇总的路由逐一挂载（含 prefix/tags）。"""
    for router, prefix, tags in router_manager.get_all_routers():
        app.include_router(router, prefix=prefix, tags=tags)


def _get_cors_origins(config):
    """从配置获取CORS允许的域名"""
    cors_origins = getattr(config, "cors_origins", [])
    if isinstance(cors_origins, str):
        if cors_origins == "*":
            # 通配符保持原样，但 credentials 会被禁用
            return ["*"]
        # 支持逗号分隔的域名列表
        cors_origins = [origin.strip() for origin in cors_origins.split(",") if origin.strip()]
    return cors_origins
