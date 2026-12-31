"""Product Service API HTTP delivery with trusted product runtime ingress."""

from dataclasses import asdict
from typing import AsyncIterator, Literal
from fastapi import APIRouter, Depends, Request, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.task_recruitment import (
    TaskAdmission,
    task_admission_scope,
    validate_search_query,
    validate_selector,
)
from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.response_envelope import trace_id
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.api.task.product_profile_service import (
    ProductProfileServiceProtocol,
    CollaborationOptions,
    DslProductProfile,
)
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    MAX_STAGE_MESSAGES,
)
from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CandidateScopeBinding,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_scope import (
    INITIATOR_BOT_SPACE_CANDIDATE_HOOK,
    PRODUCT_HOOK_GRANTS,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile import (
    ProductProfileStatus,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
    encode_profile,
    encode_profile_response,
)
from agentclaw.community.adapters.http.task.product_body_limits import (
    ProductBodyLimitRoute,
)
from . import goal_entry
from .product_rollout_schemas import RolloutQueryResponse
from agentclaw.community.di import Injected
from agentclaw.community.log import get_logger


async def authenticated_actor(
    user: AuthenticatedUser = Depends(get_current_user),
) -> AsyncIterator[None]:
    with actor_context_scope(ActorContext(PrincipalRef("human", user.staffId), "api")):
        yield


async def trusted_collet_creator() -> AsyncIterator[None]:
    """Bind a fixed create actor for trusted deployment ingress, never claims.

    Deployment must restrict this endpoint; this dependency does not enforce a
    network ACL. Tenant/environment and the service's G1 checks still apply.
    """
    with actor_context_scope(
        ActorContext(
            PrincipalRef("system", "product-runtime-ingress"), "product_create"
        )
    ):
        yield


async def internal_rollout_reader() -> AsyncIterator[None]:
    """Bind a fixed read actor for trusted deployment ingress, never claims.

    Deployment must restrict the trusted product routes using this dependency.
    It does not implement a network ACL. Tenant/environment and service G1 read
    checks remain server-owned.
    """
    with actor_context_scope(
        ActorContext(PrincipalRef("system", "product-runtime-ingress"), "product_query")
    ):
        yield


async def trusted_interactive_actor() -> AsyncIterator[None]:
    """Bind a fixed human-typed actor for the trusted interactive ingress.

    The actor is intentionally human-typed so the interactive adapter still
    follows its human-feedback path (activity recording and receipts) without
    depending on browser login. Deployment ingress must still restrict this
    exact write route; this dependency is not a network ACL.
    """
    with actor_context_scope(
        ActorContext(
            PrincipalRef("human", "product-runtime-ingress"), "product_interactive"
        )
    ):
        yield


router = APIRouter(
    prefix="/api/v1/collaboration/task/products",
    tags=["product-profiles"],
    route_class=ProductBodyLimitRoute,
)
_authenticated_routes = APIRouter(
    route_class=ProductBodyLimitRoute,
    dependencies=[Depends(authenticated_actor)],
)


class ProductRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


logger = get_logger()


def _payload_size(value: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except Exception:
        return 0


def collaboration_options(value):
    if value is None:
        return None
    selection = (
        {
            "kind": "standard_mode",
            "mode": value.mode,
            "parameters": value.parameters,
        }
        if value.mode is not None
        else {
            "kind": "dsl",
            "language": "context-collab-dsl",
            "language_version": 1,
            "source": value.dsl,
        }
    )
    return CollaborationOptions.from_dict(
        {
            "selection": selection,
            "product_key": value.product_key,
            "bindings": value.bindings,
            "request_id": value.request_id,
        }
    )


class CollaborationSelection(ProductRequest):
    mode: (
        Literal[
            "CollabModeWorkflow",
            "CollabModeReact",
            "CollabModeHandOff",
            "CollabModeOpen",
        ]
        | None
    ) = Field(
        default=None,
        description="Explicit standard collaboration-mode domain object name.",
    )
    parameters: dict = Field(
        default_factory=dict,
        description="Mode parameters; defaults are supplied by the mode definition.",
    )
    dsl: str | None = Field(
        default=None,
        min_length=1,
        max_length=32768,
        description="Complete context-collab-dsl@1 source for a custom definition.",
    )
    product_key: str | None = Field(
        default=None, description="Definition namespace; required for Profile creation."
    )
    bindings: dict | None = Field(
        default=None, description="Complete typed binding document."
    )
    request_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Stable creation/retry identity for supported operations.",
    )

    @model_validator(mode="after")
    def require_one_definition(self):
        if (self.mode is None) == (self.dsl is None):
            raise ValueError("select exactly one standard mode or custom DSL")
        if self.mode is None and self.parameters:
            raise ValueError("parameters require a standard mode")
        if self.request_id is not None and (
            not self.request_id.strip() or len(self.request_id.encode()) > 128
        ):
            raise ValueError("request_id must contain 1..128 nonblank characters")
        return self


class ProfileCreate(ProductRequest):
    collaboration: CollaborationSelection | None = Field(
        default=None,
        description="Optional standard collaboration mode or custom DSL selection.",
    )
    name: str = Field(
        min_length=1,
        max_length=256,
        description="ProductProfile configuration name.",
    )
    stages: str = Field(
        min_length=0,
        max_length=262144,
        description="Static Swarm workflow YAML; creation installs human-feedback MultiRollout.",
    )

    @model_validator(mode="after")
    def validate_collaboration(self):
        if self.collaboration is None and not self.stages:
            raise ValueError("legacy stages cannot be empty")
        if self.collaboration is not None:
            for reserved_param in ("target_bot", "search_query"):
                if reserved_param in self.collaboration.parameters:
                    raise ValueError(f"{reserved_param} cannot be stored in a Profile")
            try:
                collaboration_options(self.collaboration)
            except Exception as exc:
                from agentclaw.community.core.task.context_collab.errors import (
                    ContextCollabValidationError,
                )

                if isinstance(exc, ContextCollabValidationError):
                    raise ValueError(str(exc)) from None
                raise
        return self


class ProfileUpdate(ProductRequest):
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        description="Optional new ProductProfile name.",
    )
    description: str | None = Field(
        default=None,
        max_length=2048,
        description="Optional new ProductProfile description; empty string is valid.",
    )
    stages: str | None = Field(
        default=None,
        min_length=1,
        max_length=262144,
        description="Optional static Swarm workflow YAML; only DRAFT Profiles accept this change.",
    )
    status: Literal["ONLINE", "OFFLINE"] | None = Field(
        default=None,
        description="Lifecycle transition to request; DRAFT must be sent only by create.",
    )

    @model_validator(mode="after")
    def require_at_least_one_change(self):
        if all(
            value is None
            for value in (self.name, self.description, self.stages, self.status)
        ):
            raise ValueError("profile update requires at least one field")
        return self


class CandidateScopeInput(ProductRequest):
    kind: Literal["allowlist"] = Field(description="Explicit candidate scope kind.")
    bot_ids: list[str] = Field(
        min_length=0,
        max_length=100,
        description="Bounded server-trusted participant allowlist; empty is fail-closed.",
    )

    @model_validator(mode="after")
    def validate_scope(self):
        seen = set()
        for value in self.bot_ids:
            if not value.strip() or len(value) > 256 or value in seen:
                raise ValueError(
                    "bot_ids must be unique and contain 1..256 nonblank characters"
                )
            seen.add(value)
        return self


class ColletSelection(CollaborationSelection):
    """A per-call declaration, never part of a reusable Profile definition."""

    def validate_scoped_handoff(self):
        width = self.parameters.get("max_rollout_num", 1)
        if (
            self.mode != "CollabModeHandOff"
            or self.product_key not in (None, "agent_collaboration")
            or self.bindings not in (None, {})
            or not self.request_id
            or type(width) is not int
            or width != 1
        ):
            raise ValueError(
                "candidate selection requires an explicit single-root HandOff and request_id"
            )
        if "target_bot" in self.parameters:
            try:
                validate_selector(self.parameters["target_bot"])
            except ContextCollabValidationError as exc:
                raise ValueError("invalid task target") from exc
        if "search_query" in self.parameters:
            try:
                validate_search_query(self.parameters["search_query"])
            except ContextCollabValidationError as exc:
                raise ValueError("invalid search_query") from exc
        return self


class ColletCreate(ProductRequest):
    collaboration: ColletSelection | None = Field(
        default=None,
        description="Optional per-instance standard-mode or custom-DSL override.",
    )
    profile_id: int | None = Field(
        default=None,
        gt=0,
        description="Optional persisted Profile; omit only with an explicit standard mode.",
    )
    content: str = Field(
        min_length=1, max_length=262144, description="Collaboration request content."
    )
    candidate_scope_hook: str | None = Field(
        default=None, pattern=r"^[a-z][a-z0-9_]{0,127}$",
        description="Registered candidate policy allowed for this trusted ingress.",
    )
    candidate_scope: CandidateScopeInput | None = Field(
        default=None,
        description="Optional explicit participant allowlist; omission uses public Bot discovery.",
    )
    initiator_bot_uuid: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        description=(
            "Trusted initiator Bot UUID for deployment-network creation; "
            "space-owned initiators constrain candidates to that Space."
        ),
    )

    @model_validator(mode="after")
    def require_profile_or_mode(self):
        if "candidate_scope_hook" in self.model_fields_set:
            if not self.candidate_scope_hook or not self.collaboration:
                raise ValueError("an explicit candidate hook requires a HandOff")
        if self.candidate_scope_hook or (
            self.collaboration
            and (
                "target_bot" in self.collaboration.parameters
                or "search_query" in self.collaboration.parameters
            )
        ):
            if self.profile_id is not None or self.initiator_bot_uuid is None:
                raise ValueError("candidate selection requires a profile-free request and initiator")
            self.collaboration.validate_scoped_handoff()
        if self.profile_id is None and (
            self.collaboration is None or self.collaboration.mode is None
        ):
            raise ValueError("profile_id or an explicit collaboration.mode is required")
        if self.initiator_bot_uuid is not None:
            if self.candidate_scope is not None:
                raise ValueError(
                    "candidate_scope and initiator_bot_uuid are mutually exclusive"
                )
            bot_id, separator, entity_id = self.initiator_bot_uuid.partition(":")
            if not separator or not bot_id.strip() or not entity_id.strip():
                raise ValueError("initiator_bot_uuid must be <bot_id>:<entity_id>")
        return self


class Interaction(ProductRequest):
    interactive_uuid: str = Field(
        min_length=1,
        max_length=128,
        description="Unique intervention ID; reuse only for identical retries.",
    )
    interactive_context: str = Field(
        min_length=1,
        max_length=262144,
        description="Feedback for the trusted interaction capability.",
    )


@_authenticated_routes.post("/profiles", response_model=Envelope[dict])
@envelope_errors
async def create_profile(
    private_body: ProfileCreate,
    request: Request,
    service: ProductProfileServiceProtocol = Injected(ProductProfileServiceProtocol),
) -> Envelope[dict]:
    logger.info(
        "product_profile.http.create.start path=%r request_id=%r caller_request_id=%r stage_bytes=%d",
        request.url.path,
        trace_id(request),
        request.headers.get("X-Request-ID", ""),
        _payload_size(private_body.stages),
    )
    result = await service.create_product_profile(
        private_body.name,
        private_body.stages,
        **(
            {"collaboration": collaboration_options(private_body.collaboration)}
            if private_body.collaboration is not None
            else {}
        ),
    )
    return envelope(
        result.to_dict()
        if isinstance(result, DslProductProfile)
        else encode_profile(result),
        request,
    )


@_authenticated_routes.patch("/profiles/{profile_id}", response_model=Envelope[dict])
@envelope_errors
async def update_profile(
    profile_id: int,
    private_body: ProfileUpdate,
    request: Request,
    service: ProductProfileServiceProtocol = Injected(ProductProfileServiceProtocol),
) -> Envelope[dict]:
    logger.info(
        "product_profile.http.update.start path=%r request_id=%r caller_request_id=%r profile_id=%d fields=%r stage_bytes=%d",
        request.url.path,
        trace_id(request),
        request.headers.get("X-Request-ID", ""),
        profile_id,
        sorted(private_body.model_fields_set),
        _payload_size(private_body.stages or ""),
    )
    result = await service.update_product_profile(
        profile_id,
        name=private_body.name,
        description=private_body.description,
        stages=private_body.stages,
        status=ProductProfileStatus(private_body.status)
        if private_body.status is not None
        else None,
    )
    return envelope(
        result.to_dict()
        if isinstance(result, DslProductProfile)
        else encode_profile_response(result),
        request,
    )


def _require_product_ingress():
    actor = current_actor_context()
    if (
        actor.source != "product_create"
        or actor.actor.principal_type != "system"
        or actor.actor.principal_id != "product-runtime-ingress"
    ):
        raise ContextCollabValidationError(
            "initiator_bot_uuid requires trusted Collet creation ingress"
        )


def _trusted_initiator_binding(body: ColletCreate):
    if body.initiator_bot_uuid is None:
        return {}
    _require_product_ingress()
    if body.candidate_scope_hook is not None:
        grant = PRODUCT_HOOK_GRANTS.get(body.candidate_scope_hook)
        if not grant or grant.caller != current_actor_context().actor.principal_id:
            raise ContextCollabValidationError("candidate hook not authorized for ingress")
    return {
        "candidate_scope_binding": CandidateScopeBinding(
            body.candidate_scope_hook or INITIATOR_BOT_SPACE_CANDIDATE_HOOK,
            body.initiator_bot_uuid,
        )
    }


@router.post(
    "/collets",
    response_model=Envelope[dict],
    dependencies=[Depends(trusted_collet_creator)],
)
@envelope_errors
async def create_collet(
    private_body: ColletCreate,
    request: Request,
    service: ProductProfileServiceProtocol = Injected(ProductProfileServiceProtocol),
) -> Envelope[dict]:
    logger.info(
        "product_collet.http.create.start path=%r request_id=%r caller_request_id=%r profile_id=%r content_bytes=%d",
        request.url.path,
        trace_id(request),
        request.headers.get("X-Request-ID", ""),
        private_body.profile_id,
        _payload_size(private_body.content),
    )
    # Both modes trust the same deployment-restricted Product ingress. The
    # initiator is a scope reference, not an independently authenticated actor.
    # Trusted deployment middleware may pin this request. Never read a grant
    # from headers, content, user parameters or an assistant-supplied identity.
    required = getattr(request.state, "required_candidate_scope", None)
    if required is not None and (
        type(required) is not CandidateScopeBinding
        or required.hook != private_body.candidate_scope_hook
        or required.reference != private_body.initiator_bot_uuid
    ):
        raise ContextCollabValidationError("required candidate scope mismatch")
    binding = _trusted_initiator_binding(private_body)
    selection = private_body.collaboration
    registered = selection is not None and goal_entry.formal(selection.request_id)
    if selection is not None and (
        private_body.candidate_scope_hook
        or "target_bot" in selection.parameters
        or "search_query" in selection.parameters
    ):
        parameters = dict(selection.parameters)
        if not binding:
            raise ContextCollabValidationError("task initiator is required")
        admission = TaskAdmission(
            initiator=binding["candidate_scope_binding"].reference,
            caller=current_actor_context().actor.principal_id,
            selector=parameters.pop("target_bot", None),
            hook=binding["candidate_scope_binding"].hook,
            search_query=parameters.pop("search_query", None),
        )
        options = collaboration_options(
            selection.model_copy(update={"parameters": parameters})
        )
        with task_admission_scope(admission):
            if registered:
                result = await goal_entry.create_registered(request, service, private_body, options, binding)
                return envelope(asdict(result), request)
            result = await service.create_product_collet(
                None,
                private_body.content,
                collaboration=options,
                **binding,
            )
        return envelope(asdict(result), request)
    if registered:
        result = await goal_entry.create_registered(
            request, service, private_body, collaboration_options(selection), binding
        )
        return envelope(asdict(result), request)
    result = await service.create_product_collet(
        private_body.profile_id,
        private_body.content,
        **(
            {"collaboration": collaboration_options(private_body.collaboration)}
            if private_body.collaboration is not None
            else {}
        ),
        **(
            {
                "candidate_scope": CandidateScope(
                    private_body.candidate_scope.kind,
                    tuple(private_body.candidate_scope.bot_ids),
                )
            }
            if private_body.candidate_scope is not None
            else {}
        ),
        **binding,
    )
    return envelope(asdict(result), request)


@router.get(
    "/collets/{collet_id}/rollouts",
    response_model=Envelope[RolloutQueryResponse],
    dependencies=[Depends(internal_rollout_reader)],
)
@envelope_errors
async def query_rollouts(
    collet_id: int,
    request: Request,
    all_rollout: bool = True,
    service: ProductProfileServiceProtocol = Injected(ProductProfileServiceProtocol),
) -> Envelope[dict]:
    await goal_entry.authorize_product_access(request, collet_id=collet_id)
    result = await service.query_collet_rollout(collet_id, all_rollout)
    return envelope(
        {
            "rollouts": [
                (
                    {**r.to_dict(), "execution_engine": result.execution_engine}
                    if result.execution_engine == "collaboration_dsl_v1"
                    else r.to_dict()
                )
                for r in result
            ],
            "revision": result.revision,
            "current_rollout_id": result.current_rollout_id,
            "stopped": result.stopped,
            **(
                {"multi_rollout_control": result.multi_rollout_control}
                if result.multi_rollout_control is not None
                else {}
            ),
        },
        request,
    )


@router.post(
    "/rollouts/{rollout_id}/interactive",
    response_model=Envelope[dict],
    dependencies=[Depends(trusted_interactive_actor)],
)
@envelope_errors
async def interactive(
    rollout_id: int,
    private_body: Interaction,
    request: Request,
    service: ProductProfileServiceProtocol = Injected(ProductProfileServiceProtocol),
) -> Envelope[dict]:
    await goal_entry.authorize_product_access(request, rollout_id=rollout_id)
    result = await service.interactive(
        rollout_id,
        private_body.interactive_uuid,
        private_body.interactive_context,
    )
    return envelope(asdict(result), request)


@router.get(
    "/stages/{stage_rollout_id}/messages",
    response_model=Envelope[dict],
    dependencies=[Depends(internal_rollout_reader)],
)
@envelope_errors
async def stage_messages(
    stage_rollout_id: int,
    request: Request,
    limit: int = Query(default=50, ge=1, le=MAX_STAGE_MESSAGES),
    service: ProductProfileServiceProtocol = Injected(ProductProfileServiceProtocol),
) -> Envelope[dict]:
    await goal_entry.authorize_product_access(request, stage_rollout_id=stage_rollout_id)
    result = await service.query_stage_rollout_details(stage_rollout_id, limit=limit)
    return envelope(asdict(result), request)


router.include_router(_authenticated_routes)
