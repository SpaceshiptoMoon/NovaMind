"""模型实例 API 路由：厂商目录下发、实例 CRUD 与实例下模型注册。

Provider→实例→模型 三层的实例层入口。凭据验证不在实例上发生
（实例无模型可验），在模型注册/测试时进行；存量 /model-configs*
端点全部保留（契约兼容），本路由只增不改。
"""
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Path, Request
from novamind.core.auth import require_active_user
from novamind.core.middleware.rate_limit import get_limiter
from novamind.features.user.api.dependencies import get_model_instance_service
from novamind.features.user.schemas.model_config_schema import (
    AddInstanceModelRequest,
    ModelConfigResponse,
    ModelInstanceCreate,
    ModelInstanceListResponse,
    ModelInstanceResponse,
    ModelInstanceUpdate,
    ModelProviderListResponse,
)
from novamind.features.user.schemas.user_schema import UserMessageResponse
from novamind.features.user.services.model_instance_service import ModelInstanceService

router = APIRouter()


# ========== 厂商目录 ==========

@router.get(
    "/model-providers",
    response_model=ModelProviderListResponse,
    summary="获取厂商目录",
    description="下发厂商目录清单（附当前用户实例统计），驱动注册表单与侧栏",
)
async def list_model_providers(
    current_user: Annotated[dict, Depends(require_active_user)],
    instance_service: Annotated[ModelInstanceService, Depends(get_model_instance_service)],
):
    """获取厂商目录（含 has_instance 绿点与实例计数）。"""
    user_id = current_user["id"]
    return await instance_service.list_providers(user_id)


# ========== 实例 CRUD ==========

@router.get(
    "/model-instances",
    response_model=ModelInstanceListResponse,
    summary="获取模型实例列表",
    description="获取当前用户的全部模型实例（eager 携带其下模型行，密钥脱敏）",
)
async def list_model_instances(
    current_user: Annotated[dict, Depends(require_active_user)],
    instance_service: Annotated[ModelInstanceService, Depends(get_model_instance_service)],
):
    """获取当前用户的模型实例列表。"""
    user_id = current_user["id"]
    return await instance_service.list_instances(user_id)


@router.post(
    "/model-instances",
    response_model=ModelInstanceResponse,
    summary="创建模型实例",
    description="创建厂商接入点（一份 API Key/Base URL 供多个模型共享）",
)
@get_limiter().limit("10/minute")
async def create_model_instance(
    request: Request,
    data: Annotated[ModelInstanceCreate, Body(...)],
    current_user: Annotated[dict, Depends(require_active_user)],
    instance_service: Annotated[ModelInstanceService, Depends(get_model_instance_service)],
):
    """创建模型实例（provider 须在厂商目录内；实例名同厂商下唯一）。"""
    user_id = current_user["id"]
    return await instance_service.create_instance(data, user_id)


@router.put(
    "/model-instances/{instance_id}",
    response_model=ModelInstanceResponse,
    summary="更新模型实例",
    description="更新实例名称/Base URL/API Key；密钥留空表示沿用原值，变更后实例下全部模型客户端缓存失效",
)
@get_limiter().limit("10/minute")
async def update_model_instance(
    request: Request,
    instance_id: Annotated[int, Path(gt=0, description="实例 ID")],
    data: Annotated[ModelInstanceUpdate, Body(...)],
    current_user: Annotated[dict, Depends(require_active_user)],
    instance_service: Annotated[ModelInstanceService, Depends(get_model_instance_service)],
):
    """更新模型实例（api_key 留空 = 沿用原值）。"""
    user_id = current_user["id"]
    return await instance_service.update_instance(user_id, instance_id, data)


@router.delete(
    "/model-instances/{instance_id}",
    response_model=UserMessageResponse,
    summary="删除模型实例",
    description="删除实例；其下仍有模型配置时返回 409 并附模型清单",
    responses={409: {"description": "实例下仍有模型配置"}},
)
async def delete_model_instance(
    instance_id: Annotated[int, Path(gt=0, description="实例 ID")],
    current_user: Annotated[dict, Depends(require_active_user)],
    instance_service: Annotated[ModelInstanceService, Depends(get_model_instance_service)],
):
    """删除模型实例（先删/迁移其下模型）。"""
    user_id = current_user["id"]
    await instance_service.delete_instance(user_id, instance_id)
    return UserMessageResponse(message="实例已删除")


# ========== 实例下模型注册 ==========

@router.post(
    "/model-instances/{instance_id}/models",
    response_model=ModelConfigResponse,
    summary="在实例下注册模型",
    description="凭据取自所属实例；强制连接验证与 embedding 维度探测",
)
@get_limiter().limit("10/minute")
async def add_model_to_instance(
    request: Request,
    instance_id: Annotated[int, Path(gt=0, description="实例 ID")],
    data: Annotated[AddInstanceModelRequest, Body(...)],
    current_user: Annotated[dict, Depends(require_active_user)],
    instance_service: Annotated[ModelInstanceService, Depends(get_model_instance_service)],
):
    """在实例下注册模型（model_type 须在厂商目录支持范围内）。"""
    user_id = current_user["id"]
    return await instance_service.add_model(user_id, instance_id, data)
