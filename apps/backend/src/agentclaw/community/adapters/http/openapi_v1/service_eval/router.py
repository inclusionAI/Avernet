"""Public OpenAPI v1 service-Bot evaluation API.

The bot-first addresses remain in the backend module. They delegate to
:protocol:`ServiceBotEvalServiceProtocol` and return the standard OpenAPI v1
envelope. Query identity follows the public-surface convention: ``user_id``
names the caller (injected by the frontend HTTP client), and ``owner_id`` is
the addressed-owner alias accepted by ``OwnerIdDep``.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Form, Path, Query, Request

from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.contracts import BotIdPath, Envelope
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.params import OwnerIdDep
from agentclaw.community.adapters.http.openapi_v1.principal import UserIdDep
from agentclaw.community.adapters.http.openapi_v1.responses import envelope, envelope_errors
from agentclaw.community.adapters.http.service_bot.eval_env_selection import eval_env_selector
from agentclaw.community.adapters.http.service_bot.eval_files import read_upload_files
from .schemas import (
    ServiceBotEvalSubmissionForm,
    ServiceBotStandardEvalEnvironmentCreateForm,
    ServiceBotStandardEvalResultForm,
    ServiceBotStandardEvalTaskForm,
)
from agentclaw.community.api.service_bot_eval import ServiceBotEvalServiceProtocol
from agentclaw.community.core.service_bot.errors import ServicePublicationConflictError
from agentclaw.community.di import Injected

router = APIRouter(
    prefix="/openapi/v1/bots/{bot_id}/eval",
    tags=["service-bot-evaluation"],
    route_class=PublicAPIRoute,
)

def _environment_selector(request: Request, eval_env_id: str | None) -> dict[str, str]:
    try:
        return eval_env_selector(
            eval_env_id, *request.headers.getlist("X-Eval-Env-Id")
        )
    except ValueError as exc:
        raise ServicePublicationConflictError(str(exc)) from exc


BotVersionPath = Annotated[str, Path(min_length=1, description="服务Bot版本号")]
SubmissionIdPath = Annotated[str, Path(min_length=1, description="评测提交ID")]


@router.get(
    "/versions/{bot_version}",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def detail(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Read a service-Bot version's evaluation-mode visibility and certification state."""
    result = await service.detail(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return envelope(result, request)


@router.post(
    "/versions/{bot_version}/simple-cert/precheck",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def precheck(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Run the simple-cert precheck before draft-to-staging publication advances."""
    result = await service.precheck(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return envelope(result, request)


@router.post(
    "/versions/{bot_version}/simple-cert/submissions",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def submit(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    upload: Annotated[
        ServiceBotEvalSubmissionForm,
        Form(media_type="multipart/form-data"),
    ],
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Upload the sample and report archives used for simple certification."""
    files = await read_upload_files(upload.sample_files, upload.report_files)
    result = await service.submit(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
        files=files,
        trigger_source=upload.trigger_source,
    )
    return envelope(result, request, message="评测数据已提交，等待认证结果")


@router.get(
    "/submissions/{submission_id}",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def get_submission(
    bot_id: BotIdPath,
    submission_id: SubmissionIdPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Read one pollable simple-cert submission task."""
    result = await service.get_submission(
        bot_id,
        submission_id,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return envelope(result, request)


@router.get(
    "/versions/{bot_version}/sample-sets",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def list_standard_sample_sets(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Read the MASA sample sets available to one service-Bot version."""
    result = await service.list_standard_sample_sets(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return envelope(result, request)


@router.post(
    "/versions/{bot_version}/tasks",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def create_standard_task(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    payload: ServiceBotStandardEvalTaskForm,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Create one server-driven standard evaluation task."""
    result = await service.create_standard_task(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
        task=payload.model_dump(),
    )
    return envelope(result, request, message="标准评测任务已创建")


@router.get(
    "/versions/{bot_version}/tasks/current",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def get_current_standard_task(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Read the current server-driven standard evaluation task."""
    result = await service.get_current_standard_task(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return envelope(result, request)


@router.post(
    "/versions/{bot_version}/standard-eval/results",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def save_standard_result(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    payload: ServiceBotStandardEvalResultForm,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Persist a finished standard evaluation as the release's gate result."""
    result = await service.save_standard_result(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
        result=payload.model_dump(exclude={"trigger_source"}),
        trigger_source=payload.trigger_source,
    )
    return envelope(result, request, message="标准评测结果已保存")


@router.post(
    "/versions/{bot_version}/environments",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def create_standard_environment(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    payload: ServiceBotStandardEvalEnvironmentCreateForm,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Create or request the current server-managed standard evaluation environment."""
    result = await service.create_standard_environment(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
        environment=payload.model_dump(exclude_none=True),
    )
    return envelope(result, request, message="评测环境创建请求已提交，请轮询构建状态")


@router.get(
    "/versions/{bot_version}/environments/current",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def get_current_standard_environment(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    eval_env_id: Annotated[
        str | None,
        Query(description="Exact standard evaluation environment lifecycle ID; omit to select the zone's main environment"),
    ] = None,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Read the current server-managed standard evaluation environment."""
    result = await service.get_current_standard_environment(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
        **_environment_selector(request, eval_env_id),
    )
    return envelope(result, request)


@router.delete(
    "/versions/{bot_version}/environments/current",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def destroy_standard_environment(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    reason: Annotated[
        str,
        Query(max_length=256, description="The business reason recorded for destroying the evaluation environment"),
    ] = "standard_eval_finished",
    eval_env_id: Annotated[
        str | None,
        Query(description="Exact standard evaluation environment lifecycle ID; omit to select the zone's main environment"),
    ] = None,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Destroy the current server-managed evaluation environment after use."""
    result = await service.destroy_standard_environment(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
        **_environment_selector(request, eval_env_id),
        reason=reason,
    )
    return envelope(result, request, message="评测环境销毁请求已处理")


@router.get(
    "/versions/{bot_version}/history",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def history(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    page_no: Annotated[int, Query(ge=1, le=100, description="页码")] = 1,
    page_size: Annotated[int, Query(ge=1, le=100, description="每页数量")] = 10,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Read completed evaluation records and report links for one Bot version."""
    result = await service.history(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
        page_no=page_no,
        page_size=page_size,
    )
    return envelope(result, request)


@router.post(
    "/versions/{bot_version}/simple-cert/sync",
    response_model=Envelope[dict[str, Any]],
)
@envelope_errors
async def sync(
    bot_id: BotIdPath,
    bot_version: BotVersionPath,
    request: Request,
    actor_id: UserIdDep,
    owner_id: OwnerIdDep,
    service: ServiceBotEvalServiceProtocol = Injected(ServiceBotEvalServiceProtocol),
) -> Envelope[dict[str, Any]]:
    """Refresh the certification decision cached by the evaluation service."""
    result = await service.sync(
        bot_id,
        bot_version,
        actor_id=actor_id,
        owner_id=owner_id,
    )
    return envelope(result, request)


__all__ = ["router"]
