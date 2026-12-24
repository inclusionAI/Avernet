"""Public Bot-facing Skill routes.

Upload and delete remain Local-only lifecycle operations. Shared Repo and
Center assets reuse the read, parameter, and Direct desired-state operations;
their catalogue, publication, and asynchronous reference semantics remain on
their existing market, Space, and SkillSet surfaces.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import json
import logging
from typing import Annotated, Any, Literal

from agentclaw.community.adapters.http.openapi_v1.admission import ActingCaller
from agentclaw.community.adapters.http.openapi_v1.contracts import (
    EXAMPLE_TRACE_ID,
    BotIdPath,
    Deleted,
    Envelope,
    ErrorEnvelope,
    Page,
    PageParamsDep,
)
from agentclaw.community.adapters.http.openapi_v1.authorization import PublicAPIRoute
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.params import (
    OwnerIdDep,
)
from agentclaw.community.adapters.http.openapi_v1.principal import (
    ActingCallerDep,
    UserIdDep,
    caller_owner_id,
    require_granted_addressed_bot,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    Principal,
    require_principal,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
    mapped_error_response,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    page as page_envelope,
)
from agentclaw.community.adapters.http.openapi_v1.spaces.multipart_limits import (
    SkillUploadTooLarge,
    is_multipart_request,
    parse_bounded_skill_multipart,
)
from agentclaw.community.adapters.http.openapi_v1.schemas_runtime_projection import (
    desired_state_from,
    runtime_projection_from,
)
from agentclaw.community.api.direct_activation_service import (
    DirectActivationServiceProtocol,
)
from agentclaw.community.api.local_skill_delete_service import (
    LocalSkillDeleteServiceProtocol,
)
from agentclaw.community.api.skill_query_service import (
    SkillQueryServiceProtocol,
)
from agentclaw.community.api.local_skill_upload_service import (
    LocalSkillUploadServiceProtocol,
)
from agentclaw.community.core.skill_center.services.skill_query_service import (
    require_addressed_bot,
)
from agentclaw.community.core.skill_center.errors import (
    LocalSkillInvalidPackageError,
    LocalSkillNotFoundError,
    LocalSkillTooLargeError,
)
from agentclaw.community.core.repository.protocols.local_skill_security_observation import (
    LocalSkillSecurityObservationRepositoryProtocol,
)
from agentclaw.community.core.bot_management.addressing import BotAddressResolver, stable_resource_owner_id
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.skill_center.local_skill_security_observation import (
    LocalSkillSecurityObservation,
)
from agentclaw.community.di.local_skill_security_config import (
    LocalSkillSecurityObservationConfig,
)
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.di import Injected
from agentclaw.community.plugin_api.skill_center_client import (
    SkillCenterClient,
    SkillCenterPublishStatusError,
)

from .schemas import (
    Skill,
    SkillContent,
    SkillFolderUpload,
    SkillParameters,
    SkillPublishStatus,
    SkillState,
    SkillUpload,
    SkillSecurityObservation,
    SkillSecurityHandoffFailure,
    SkillSecurityObservations,
)

from fastapi import (
    APIRouter,
    Body,
    Depends,
    Form,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
)
from starlette.formparsers import MultiPartException
from starlette.responses import Response as StarletteResponse

logger = logging.getLogger(__name__)

publish_status_router = APIRouter(
    prefix="/openapi/v1/bots/skills",
    tags=["skills"],
    dependencies=[Depends(require_principal)],
    route_class=PublicAPIRoute,
)

@publish_status_router.get(
    "/{skill_code}/publish/status",
    response_model=Envelope[SkillPublishStatus],
)
@envelope_errors
async def get_skill_publish_status(
    request: Request,
    skill_code: str = Path(
        ...,
        min_length=1,
        max_length=200,
        description="Skill Center skill code.",
    ),
    client: SkillCenterClient = Injected(SkillCenterClient),
) -> Envelope[SkillPublishStatus]:
    """Query a Skill's publish status from Skill Center.

    This is the new Skill Workbench entry point. It deliberately does not
    consult or mutate the legacy local Skill state machine.
    """
    upstream = client.query_publish_status(skill_code)
    if not isinstance(upstream, dict) or upstream.get("success") is not True:
        raise SkillCenterPublishStatusError()
    data = upstream.get("data")
    if not isinstance(data, dict):
        raise SkillCenterPublishStatusError()
    return envelope(SkillPublishStatus.model_validate(data), request)


class LocalSkillPublicAPIRoute(PublicAPIRoute):
    """Public route enforcing receive-time bounds on ``POST /upload-folder`` only."""

    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:
        methods = set(kwargs.get("methods") or ("GET",))
        self._limit_upload_folder = "POST" in methods and path.endswith(
            "/upload-folder"
        )
        super().__init__(path, endpoint, **kwargs)

    def get_route_handler(self) -> Callable[[Request], Awaitable[StarletteResponse]]:
        original = super().get_route_handler()

        async def bounded_upload_folder_handler(request: Request) -> StarletteResponse:
            if self._limit_upload_folder and is_multipart_request(request):
                try:
                    # FastAPI calls Request.form() before dependencies. Seeding
                    # its cache preserves generated Form DTOs while using the
                    # shared bounded Starlette parser.
                    request._form = await parse_bounded_skill_multipart(request)
                except SkillUploadTooLarge as exc:
                    response = mapped_error_response(
                        LocalSkillTooLargeError(exc.reason), request
                    )
                    assert response is not None
                    return response
                except MultiPartException as exc:
                    raise HTTPException(status_code=400, detail=exc.message) from exc
            return await original(request)

        return bounded_upload_folder_handler


router = APIRouter(
    prefix="/openapi/v1/bots/{bot_id}/skills",
    tags=["skills"],
    route_class=LocalSkillPublicAPIRoute,
)

#: The bot authorization for an application caller, on the two operations the
#: shared dependency can decide — the **addressed-bot** dependency, because the
#: collection operations publish ``owner_id`` and may address a shared bot.
#:
#: Declared per route rather than at ``include_router``, because this group is
#: mixed in the one way that matters to this check: the collection operations
#: name their bot's owner in the query, so the dependency can look the grant up
#: against the pair the handler will act on — while the four ``{skill_id}``
#: operations learn that owner only by reading the skill. Mounting the whole
#: group under a grant check refused an application holding a valid grant on a
#: *shared* bot, because the check fell back to the delegating user.
#: ``admission.py`` is the authority on which route is which;
#: ``test_admission_inventory.py`` fails if a declaration and a mode disagree.
_GRANT_CHECKED_ADDRESSED_BOT = [Depends(require_granted_addressed_bot)]

#: The path parameter naming the skill an operation addresses. The id alone
#: still resolves the skill's bot and owner; the address names the bot as well
#: so that every operation in the group is reached the same way, and so the
#: shared grant check can see it. :func:`_require_addressed_bot` is what keeps
#: the two from disagreeing.
SkillIdPath = Annotated[
    str,
    Path(
        description="The skill's id, as returned by the listing or upload "
        "(decimal digits, e.g. '42'). The id alone identifies the skill and "
        "its bot."
    ),
]

readme_router = APIRouter(
    prefix="/openapi/v1/bots/skills",
    tags=["skills"],
    dependencies=[Depends(require_principal)],
    route_class=PublicAPIRoute,
)


@readme_router.get(
    "/{skill_id}/readme",
    response_model=Envelope[SkillContent],
)
@envelope_errors
async def get_skill_readme(
    request: Request,
    skill_id: SkillIdPath,
    principal: Annotated[Principal, Depends(require_principal)],
    query_service: SkillQueryServiceProtocol = Injected(
        SkillQueryServiceProtocol
    ),
) -> Envelope[SkillContent]:
    """Read a visible shared or Local Skill without selecting a Bot."""
    content = await query_service.get_readme_by_skill(
        skill_id=skill_id,
        actor_id=caller_owner_id(principal),
    )
    return envelope(SkillContent(content=content), request)


def _tags(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(tag) for tag in value]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return [value] if value else []
        return [str(tag) for tag in parsed] if isinstance(parsed, list) else []
    return []


#: "This skill belongs to the bot the address names" — a statement about a
#: record, so it lives in ``core`` and manifest apply reaches the same one.
_require_addressed_bot = require_addressed_bot


def _require_skills_grant(caller: ActingCaller, record: dict[str, Any]) -> None:
    """Bind the grant to the ``(bot, owner)`` this skill actually belongs to.

    **Stays in the adapter deliberately** (Rule 7: an adapter may interpret
    auth, it may not own domain policy). It takes an ``ActingCaller``, which is
    an adapter type, and an application grant is a fact about an HTTP caller —
    manifest apply arrives as its own operation with its own grant already
    checked at its own door, so it has nothing to re-ask here.

    Both halves come off the record. A skill can belong to another owner's bot
    and still be readable here — the user-scoped read admits a collaborator — so
    checking the grant against the *caller* rather than the skill's owner would
    authorize work on one bot with a grant for a different, same-named one.
    """
    caller.require_bot(str(record["bolt_id"]), owner_id=str(record["user_id"]))


def _to_skill(record: dict[str, Any]) -> Skill:
    return Skill(
        skill_id=str(record["id"]),
        name=str(record["name"]),
        description=record.get("description"),
        category=record.get("category"),
        tags=_tags(record.get("tags")),
        active=bool(record["active"]),
        created_at=record.get("gmt_created"),
        updated_at=record.get("gmt_modified"),
    )


def _uploaded_skill_response(
    result: dict[str, Any], request: Request, response: Response
) -> Envelope[SkillUpload]:
    operation = str(result["operation"])
    if operation == "updated":
        response.status_code = 200
    runtime_result = result.get("runtime_projection")
    mutation = {"changed": operation == "updated", "runtime_projection": runtime_result}
    return envelope(
        SkillUpload(
            operation=operation,
            skill=_to_skill(result["skill"]),
            desired_state=(
                desired_state_from(mutation) if runtime_result is not None else None
            ),
            runtime_projection=(
                runtime_projection_from(mutation)
                if runtime_result is not None
                else None
            ),
        ),
        request,
        code=201000 if operation == "created" else 200000,
        message="Created" if operation == "created" else "OK",
    )


def _directory_relative_paths(
    raw_paths: str | None, files: list[UploadFile]
) -> list[str]:
    """Preserve the legacy multipart folder wire without trusting filenames.

    **Stays in the adapter deliberately** (Rule 7): parsing a multipart form is
    protocol validation, and a manifest has no multipart wire to parse.
    """
    if raw_paths is None:
        paths = [file.filename or "" for file in files]
    else:
        try:
            paths = json.loads(raw_paths)
        except json.JSONDecodeError as exc:
            raise LocalSkillInvalidPackageError() from exc
        if not isinstance(paths, list) or not all(
            isinstance(path, str) for path in paths
        ):
            raise LocalSkillInvalidPackageError()
    if len(paths) != len(files):
        raise LocalSkillInvalidPackageError()
    return paths


@router.get(
    "", response_model=Envelope[Page[Skill]], dependencies=_GRANT_CHECKED_ADDRESSED_BOT
)
@envelope_errors
async def list_skills(
    page: PageParamsDep,
    user_id: UserIdDep,
    request: Request,
    bot_id: BotIdPath,
    owner_id: OwnerIdDep,
    active: bool | None = Query(
        default=None,
        description="Filter: true for only active skills, false for only "
        "inactive ones; omit for both.",
    ),
    keyword: str | None = Query(
        default=None,
        description="Filter: case-insensitive substring match against the "
        "skill's name and description.",
    ),
    source: Literal["LOCAL"] | None = Query(
        default=None,
        description=(
            "Optional asset-source filter. LOCAL returns only Skills uploaded "
            "to this Bot; omit for every Skill currently reachable by the Bot."
        ),
    ),
    query_service: SkillQueryServiceProtocol = Injected(
        SkillQueryServiceProtocol
    ),
) -> Envelope[Page[Skill]]:
    """List every skill the bot has, from stored desired state (paginated).

    Without the source filter, covers every way a Bot reaches a Skill: uploads to
    this Bot, SkillSet membership, and direct installation. source=LOCAL
    narrows the page to Bot-owned Local uploads. Answers even while the Bot is
    offline — active is desired state, not observed runtime.
    """
    total, records = query_service.list_bot_skills(
        bot_id=bot_id,
        owner_id=owner_id,
        actor_id=user_id,
        page=page.page,
        page_size=page.page_size,
        active=active,
        keyword=keyword,
        source=source,
    )
    return page_envelope(total, [_to_skill(record) for record in records], request)


@router.get(
    "/{skill_id}",
    response_model=Envelope[Skill],
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def get_skill(
    bot_id: BotIdPath,
    skill_id: SkillIdPath,
    owner_id: OwnerIdDep,
    user_id: UserIdDep,
    caller: ActingCallerDep,
    request: Request,
    query_service: SkillQueryServiceProtocol = Injected(
        SkillQueryServiceProtocol
    ),
) -> Envelope[Skill]:
    """Get Bot-facing metadata for one Local, Repo, or Center Skill."""
    record = query_service.get_skill(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id=user_id,
    )
    _require_addressed_bot(record, bot_id)
    # The record is already in hand, so this one checks the grant directly
    # rather than through the helper — one read, not two.
    _require_skills_grant(caller, record)
    return envelope(_to_skill(record), request)


def _to_security_observation(
    observation: LocalSkillSecurityObservation,
) -> SkillSecurityObservation:
    return SkillSecurityObservation(
        observation_id=observation.observation_id,
        sha256=observation.sha256,
        check_id=observation.check_id,
        processing_status=observation.processing_status,
        risk_status=observation.risk_status,
        report=observation.report,
        detail_url=observation.detail_url,
        error_code=observation.error_code,
        error_message=observation.error_message,
        scan_started_at=observation.scan_started_at,
        scan_completed_at=observation.scan_completed_at,
        created_at=observation.created_at,
    )


@router.get(
    "/{skill_id}/security-observations",
    response_model=Envelope[SkillSecurityObservations],
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def get_skill_security_observations(
    bot_id: BotIdPath,
    skill_id: SkillIdPath,
    owner_id: OwnerIdDep,
    user_id: UserIdDep,
    caller: ActingCallerDep,
    page: PageParamsDep,
    request: Request,
    query_service: SkillQueryServiceProtocol = Injected(SkillQueryServiceProtocol),
    security_config: LocalSkillSecurityObservationConfig = Injected(
        LocalSkillSecurityObservationConfig
    ),
    repository: LocalSkillSecurityObservationRepositoryProtocol = Injected(
        LocalSkillSecurityObservationRepositoryProtocol
    ),
    bot_repository: BotRepository = Injected(BotRepository),
    upload_service: LocalSkillUploadServiceProtocol = Injected(
        LocalSkillUploadServiceProtocol
    ),
) -> Envelope[SkillSecurityObservations]:
    """Read the current and historical scans for a visible Bot-local Skill."""
    if not skill_id.isdecimal():
        raise LocalSkillNotFoundError()
    record = query_service.get_local_skill(skill_id=skill_id, actor_id=user_id)
    bot = BotAddressResolver(bot_repository).resolve(
        bot_id=bot_id, legacy_owner_id=owner_id
    ).bot
    owner_id = stable_resource_owner_id(bot)
    if (
        str(record.get("bolt_id")) != bot_id
        or str(record.get("user_id")) != owner_id
        or not str(record.get("git_path") or "").startswith("local://")
    ):
        raise LocalSkillNotFoundError()
    _require_skills_grant(caller, record)
    if not security_config.enabled:
        return envelope(
            SkillSecurityObservations(
                provider_skill_id=None, current=None, current_status="UNKNOWN",
                current_failure=None, history=Page(total=0, items=[]),
            ),
            request,
        )
    incarnation_id = repository.get_observed_incarnation_id(
        env=get_current_env(), bot_id=bot_id, owner_id=owner_id,
        skill_id=int(skill_id),
    )
    if not incarnation_id:
        return envelope(
            SkillSecurityObservations(
                provider_skill_id=None, current=None, current_status="UNKNOWN",
                current_failure=None, history=Page(total=0, items=[]),
            ),
            request,
        )
    scope = {
        "env": get_current_env(),
        "bot_id": bot_id,
        "owner_id": owner_id,
        "skill_id": int(skill_id),
        "incarnation_id": incarnation_id,
    }
    identity = repository.get_identity_for_asset(**scope)
    current = repository.get_current_for_asset(**scope)
    latest_handoff = repository.get_latest_handoff_for_asset(**scope)
    current_failure = None
    current_status = current.processing_status if current else "UNKNOWN"
    if (
        latest_handoff is not None
        and (current is None or latest_handoff.upload_order > current.upload_order)
    ):
        current = None
        if latest_handoff.stage not in {"PENDING", "OBSERVED"}:
            current_status = "OBSERVATION_FAILED"
            current_failure = SkillSecurityHandoffFailure(
                observation_id=latest_handoff.observation_id,
                sha256=latest_handoff.sha256,
                stage=latest_handoff.stage,
                snapshot_verified=latest_handoff.snapshot_verified,
            )
        else:
            current_status = "UNKNOWN"
    # The scan table can be unavailable after a successful observation-mode
    # upload. Never show a prior package's PASS for the currently installed
    # bytes when that exact upload left no durable scan row.
    try:
        installed_digest = (
            await upload_service.installed_package_digest(
                bot=bot, bot_id=bot_id, owner_id=owner_id,
                name=str(record["name"]),
            ) if bot is not None else None
        )
    except Exception:
        logger.exception(
            "Local Skill current security digest read failed bot_id=%s skill_id=%s",
            bot_id, skill_id,
        )
        installed_digest = None
    if latest_handoff is not None and installed_digest != latest_handoff.sha256:
        current_failure = None
        current_status = "UNKNOWN"
    if current is None or installed_digest != current.sha256:
        current = None
        if current_failure is None:
            current_status = "UNKNOWN"
    total, history = repository.page_for_asset(
        **scope, page=page.page, page_size=page.page_size
    )
    return envelope(
        SkillSecurityObservations(
            provider_skill_id=identity.provider_skill_id if identity else None,
            current=_to_security_observation(current) if current else None,
            current_status=current_status,
            current_failure=current_failure,
            history=Page(
                total=total, items=[_to_security_observation(item) for item in history]
            ),
        ),
        request,
    )


@router.get(
    "/{skill_id}/content",
    response_model=Envelope[SkillContent],
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def get_skill_content(
    bot_id: BotIdPath,
    skill_id: SkillIdPath,
    owner_id: OwnerIdDep,
    user_id: UserIdDep,
    caller: ActingCallerDep,
    request: Request,
    query_service: SkillQueryServiceProtocol = Injected(
        SkillQueryServiceProtocol
    ),
) -> Envelope[SkillContent]:
    record = query_service.get_skill(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id=user_id,
    )
    _require_addressed_bot(record, bot_id)
    _require_skills_grant(caller, record)
    content = await query_service.get_content(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id=user_id,
    )
    return envelope(SkillContent(content=content), request)


@router.get(
    "/{skill_id}/parameters",
    response_model=Envelope[SkillParameters],
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def get_skill_parameters(
    bot_id: BotIdPath,
    skill_id: SkillIdPath,
    owner_id: OwnerIdDep,
    user_id: UserIdDep,
    caller: ActingCallerDep,
    request: Request,
    query_service: SkillQueryServiceProtocol = Injected(
        SkillQueryServiceProtocol
    ),
) -> Envelope[SkillParameters]:
    record = query_service.get_skill(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id=user_id,
    )
    _require_addressed_bot(record, bot_id)
    _require_skills_grant(caller, record)
    parameters = await query_service.get_parameters(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id=user_id,
    )
    return envelope(SkillParameters(parameters=parameters), request)


@router.put(
    "/{skill_id}/parameters",
    response_model=Envelope[SkillParameters],
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def replace_skill_parameters(
    bot_id: BotIdPath,
    skill_id: SkillIdPath,
    payload: SkillParameters,
    owner_id: OwnerIdDep,
    user_id: UserIdDep,
    caller: ActingCallerDep,
    request: Request,
    query_service: SkillQueryServiceProtocol = Injected(
        SkillQueryServiceProtocol
    ),
) -> Envelope[SkillParameters]:
    record = query_service.get_skill(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id=user_id,
    )
    _require_addressed_bot(record, bot_id)
    _require_skills_grant(caller, record)
    parameters = await query_service.replace_parameters(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id=user_id,
        parameters=payload.parameters,
    )
    return envelope(SkillParameters(parameters=parameters), request)


@router.post(
    "",
    status_code=201,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
    response_model=Envelope[SkillUpload],
    response_model_exclude_none=True,
    responses={
        200: {
            "model": Envelope[SkillUpload],
            "description": "Existing Local Skill safely replaced.",
        },
        413: {
            "model": ErrorEnvelope,
            "description": "ZIP package exceeds an upload limit.",
            "content": {
                "application/json": {
                    "example": {
                        "code": 413101,
                        "message": "Skill package is too large",
                        "data": None,
                        "request_id": EXAMPLE_TRACE_ID,
                    }
                }
            },
        },
    },
)
@envelope_errors
async def upload_skill(
    bot_id: BotIdPath,
    user_id: UserIdDep,
    request: Request,
    response: Response,
    owner_id: OwnerIdDep,
    package: bytes = Body(..., media_type="application/zip"),
    upload_service: LocalSkillUploadServiceProtocol = Injected(
        LocalSkillUploadServiceProtocol
    ),
) -> Envelope[SkillUpload]:
    """Upload a skill package (raw ZIP) to create or replace a bot's skill.

    The body is the ZIP's raw bytes with content type application/zip — not a
    multipart form. The archive must contain exactly one SKILL.md manifest,
    whose front matter names the skill. When the bot already has a skill of
    that name, its package is replaced in place (200, operation 'updated');
    otherwise a new, inactive skill is created (201, operation 'created').
    Limits: 10 MB compressed, 50 MB uncompressed, 500 files (413 beyond).
    """
    if (
        request.headers.get("content-type", "").split(";", 1)[0].lower()
        != "application/zip"
    ):
        raise LocalSkillInvalidPackageError()
    result = await upload_service.upload_local_skill(
        bot_id=bot_id,
        owner_id=owner_id,
        actor_id=user_id,
        package=package,
    )
    return _uploaded_skill_response(result, request, response)


@router.post(
    "/upload-folder",
    status_code=201,
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
    response_model=Envelope[SkillUpload],
    response_model_exclude_none=True,
    responses={
        200: {
            "model": Envelope[SkillUpload],
            "description": "Existing Local Skill safely replaced.",
        },
        413: {
            "model": ErrorEnvelope,
            "description": "Directory package exceeds an upload limit.",
        },
    },
)
@envelope_errors
async def upload_skill_folder(
    bot_id: BotIdPath,
    user_id: UserIdDep,
    request: Request,
    response: Response,
    owner_id: OwnerIdDep,
    payload: Annotated[SkillFolderUpload, Form(media_type="multipart/form-data")],
    upload_service: LocalSkillUploadServiceProtocol = Injected(
        LocalSkillUploadServiceProtocol
    ),
) -> Envelope[SkillUpload]:
    """Upload a browser-selected local Skill directory.

    This preserves the legacy multipart files and file_paths contract.
    The Service API converts the directory into the exact same validated
    package authority as the existing raw-ZIP endpoint.
    """
    paths = _directory_relative_paths(payload.file_paths, payload.files)
    uploaded = [
        (path, await file.read())
        for path, file in zip(paths, payload.files, strict=True)
    ]
    result = await upload_service.upload_local_skill_files(
        bot_id=bot_id,
        owner_id=owner_id,
        actor_id=user_id,
        files=uploaded,
    )
    return _uploaded_skill_response(result, request, response)


@router.post(
    "/{skill_id}/activate",
    response_model=Envelope[SkillState],
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def activate_skill(
    bot_id: BotIdPath,
    skill_id: SkillIdPath,
    owner_id: OwnerIdDep,
    user_id: UserIdDep,
    caller: ActingCallerDep,
    request: Request,
    query_service: SkillQueryServiceProtocol = Injected(
        SkillQueryServiceProtocol
    ),
    direct_activation: DirectActivationServiceProtocol = Injected(
        DirectActivationServiceProtocol
    ),
) -> Envelope[SkillState]:
    """Activate a skill so its bot can use it.

    Idempotent — activating an already-active skill succeeds with changed
    false. The bot's runtime is reconciled synchronously either way.
    """
    record = query_service.get_skill(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id=user_id,
    )
    _require_addressed_bot(record, bot_id)
    _require_skills_grant(caller, record)
    result = await direct_activation.activate_skill(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        actor_id=user_id,
    )
    return envelope(
        SkillState(
            skill=_to_skill(result),
            changed=bool(result["changed"]),
            desired_state=desired_state_from(result),
            runtime_projection=runtime_projection_from(result),
        ),
        request,
    )


@router.post(
    "/{skill_id}/deactivate",
    response_model=Envelope[SkillState],
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def deactivate_skill(
    bot_id: BotIdPath,
    skill_id: SkillIdPath,
    owner_id: OwnerIdDep,
    user_id: UserIdDep,
    caller: ActingCallerDep,
    request: Request,
    query_service: SkillQueryServiceProtocol = Injected(
        SkillQueryServiceProtocol
    ),
    direct_activation: DirectActivationServiceProtocol = Injected(
        DirectActivationServiceProtocol
    ),
) -> Envelope[SkillState]:
    """Deactivate a skill so its bot stops using it.

    Idempotent — deactivating an already-inactive skill succeeds with changed
    false. The bot's runtime is reconciled synchronously either way.
    """
    record = query_service.get_skill(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id=user_id,
    )
    _require_addressed_bot(record, bot_id)
    _require_skills_grant(caller, record)
    result = await direct_activation.deactivate_skill(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        actor_id=user_id,
    )
    return envelope(
        SkillState(
            skill=_to_skill(result),
            changed=bool(result["changed"]),
            desired_state=desired_state_from(result),
            runtime_projection=runtime_projection_from(result),
        ),
        request,
    )


@router.delete(
    "/{skill_id}",
    response_model=Envelope[Deleted],
    dependencies=_GRANT_CHECKED_ADDRESSED_BOT,
)
@envelope_errors
async def delete_skill(
    bot_id: BotIdPath,
    skill_id: SkillIdPath,
    owner_id: OwnerIdDep,
    user_id: UserIdDep,
    caller: ActingCallerDep,
    request: Request,
    delete_service: LocalSkillDeleteServiceProtocol = Injected(
        LocalSkillDeleteServiceProtocol
    ),
    query_service: SkillQueryServiceProtocol = Injected(
        SkillQueryServiceProtocol
    ),
) -> Envelope[Deleted]:
    """Delete a skill by id.

    Only an inactive skill can be deleted — deactivate it first; deleting an
    active one answers 409.
    """
    record = query_service.get_skill(
        skill_id=skill_id,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id=user_id,
    )
    _require_addressed_bot(record, bot_id)
    _require_skills_grant(caller, record)
    await delete_service.delete_local_skill(
        skill_id=skill_id,
        owner_id=owner_id,
        user_id=user_id,
    )
    return envelope(Deleted(), request)
