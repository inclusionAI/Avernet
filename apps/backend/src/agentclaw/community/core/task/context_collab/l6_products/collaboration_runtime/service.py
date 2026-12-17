"""Internal adapter behind ProductProfileService, not an additional Service API."""

import asyncio
from dataclasses import asdict, replace
from copy import deepcopy
import json
import time
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationArtifactReader,
    CollaborationHost,
    CandidateScope,
    CandidateScopeBinding,
)
from ...errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
    ContextCollabNotFoundError as Missing,
)
from ...g1_secure_govern.actor_context import current_actor_context
from ...g1_secure_govern.candidate_scope import (
    CandidateScopePolicy,
    CandidateScopedCollaborationHost,
    PUBLIC_BINDING,
    snapshot_binding,
)
from ...l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from ...l4_context_primitives.artifact import Artifact, ArtifactContentText
from ...l4_context_primitives.collaboration_collet import CollaborationCollet
from ...l4_context_primitives.product_status import StatusEnum
from ...l4_context_primitives.product_values import positive_id, text
from ...l5_methods.collet_rollout import ColletRollout
from ...l5_methods.stage_rollout import StageRollout
from .program import (
    ENGINE,
    Program,
    canonical,
    digest,
    rollout_width,
)
from .interpreter import tick
from .worker import CollaborationWorker
from .candidate_scope import (
    PRODUCT_COLLET_CANDIDATE_HOOK,
    ProductColletCandidateScopeHook,
    StaticCandidateScopeHook,
)
from ...runtime_logging import runtime_logged, runtime_span, runtime_event
from .task_validation import validate_task_transition, validate_finish_evidence
from .commands import (
    command,
    intervene,
    approve,
    _active,
)
from .views import (
    CollaborationStageDetails,
)
from ..collaboration_dsl.definition import (
    DslProductProfile,
    encode_definition,
    decode_definition,
)
from ..collaboration_dsl.options import CollaborationOptions
from ..collaboration_mode import standard_mode
from ..collaboration_dsl.compiler import compile_program
from ..persistence.product_relational_models import (
    ProductProfileRow,
    ColletRow,
    ColletRolloutRow,
)
from ..persistence.runtime_relational_codec import audit_identity
from ..product_profile_service.profile_config_yaml import decode_config
from .task_admission import freeze_task, task_creation
from .worker_skills import worker_skill_scope
from ..product_profile_service.stages_yaml import compile_stages
from .settings import CollaborationSettings
from .templates import TemplateRepository


_ROLLOUT_STATUS = {
    "CREATED": StatusEnum.CREATE,
    "RUNNING": StatusEnum.RUNNING,
    "SUCCEEDED": StatusEnum.ACCEPTANCE_SUCCEED,
    "FAILED": StatusEnum.RUN_FAILED,
    "CANCELLED": StatusEnum.ACCEPTANCE_FAILED,
    "SUPERSEDED": StatusEnum.ACCEPTANCE_FAILED,
    "BLOCKED": StatusEnum.REVIEWING,
    "RUN_BLOCKED": StatusEnum.RUN_BLOCKED,
}
_STAGE_STATUS = {
    "CREATED": StatusEnum.CREATE,
    "RUNNING": StatusEnum.RUNNING,
    "AWAITING_REVIEW": StatusEnum.REVIEWING,
    "SUCCEEDED": StatusEnum.ACCEPTANCE_SUCCEED,
    "FAILED": StatusEnum.RUN_FAILED,
    "SUPERSEDED": StatusEnum.ACCEPTANCE_FAILED,
    "BLOCKED": StatusEnum.REVIEWING,
    "RUN_BLOCKED": StatusEnum.RUN_BLOCKED,
}


def _status(mapping, value):
    result = mapping.get(value)
    if result is None:
        raise Invalid(f"unknown DSL rollout status: {value!r}")
    return result


def _stage_acceptances(values):
    if type(values) is not list or any(type(value) is not dict for value in values):
        raise Invalid("invalid persisted Stage acceptances")
    return [AcceptanceResult(**value) for value in values]


def _collet_selection(selected):
    selected = deepcopy(selected)
    if selected["kind"] == "standard_mode" and selected["mode"] != "CollabModeOpen":
        selected["parameters"].setdefault("max_rollout_num", 1)
    return selected


class UnavailableCollaborationHost:
    def __init__(self, reason="DSL host capabilities and scheduler are not installed"):
        self.reason = reason

    @runtime_logged
    def require(self, capabilities, skills, roster, context, *, candidate_scope):
        raise Invalid(self.reason)

    @runtime_logged
    async def execute(self, kind, operation_id, payload, context):
        raise Invalid("DSL host capability is unavailable")


class DslProductRuntime:
    def __init__(
        self,
        storage,
        host: CollaborationHost,
        settings: CollaborationSettings | None,
        *,
        settings_provider=None,
        candidate_scopes: CandidateScopePolicy | None = None,
        artifact_reader: CollaborationArtifactReader | None = None,
    ):
        self.storage, self.host, self.settings = storage, host, settings
        self.settings_provider = settings_provider
        self.templates = TemplateRepository(storage)
        supplied_scopes = candidate_scopes or CandidateScopePolicy({})
        self.candidate_scopes = CandidateScopePolicy(
            {
                **supplied_scopes.hooks,
                PRODUCT_COLLET_CANDIDATE_HOOK: ProductColletCandidateScopeHook(storage),
            }
        )
        self.artifact_reader = artifact_reader
        self.worker = CollaborationWorker(
            storage, host, candidate_scopes=self.candidate_scopes
        )

    async def handles(self, kind, identity=None, name=None):
        # Engine probing must not reach SQL before the legacy caller's auth and
        # scalar validation. Invalid input falls through to its original error.
        current_actor_context()
        try:
            if name is not None:
                text(name, maximum=256)
            else:
                positive_id(identity)
        except Invalid:
            return False
        return (
            await asyncio.to_thread(self.storage.engine_for, kind, identity, name)
            == ENGINE
        )

    @staticmethod
    def _profile(row):
        decode_definition(row.config)
        return DslProductProfile(
            row.id, row.name, row.config, row.status, row.description
        )

    @staticmethod
    def _bindings(stages, bindings):
        result = deepcopy(bindings or {})
        if stages:
            if "workflow" in result:
                raise Invalid(
                    "stages and bindings.workflow cannot both define the workflow"
                )
            compiled = compile_stages(stages)
            result["workflow"] = {
                "stages": [
                    {
                        "name": s.name,
                        "candidates": [a.agent_id for a in s.candidates],
                        "depends_on": list(s.depends_on),
                        "acceptance": list(s.conditions),
                        "need_manual_review": s.need_manual_review or s.review_required,
                    }
                    for s in compiled
                ]
            }
        return result

    def _definition(self, session, options, stages, actor, frozen_template=None):
        if (
            type(options) is not CollaborationOptions
            or options.selection is None
            or options.product_key is None
        ):
            raise Invalid(
                "Profile collaboration requires explicit selection and product_key"
            )
        bindings = self._bindings(stages, options.bindings)
        chosen = options.selection
        template_snapshot = None
        execution_selection = chosen
        if chosen["kind"] == "standard_mode":
            mode = standard_mode(chosen["mode"])
            execution_selection = mode.internal_selection(chosen["parameters"])
        if execution_selection["kind"] == "template":
            if frozen_template is None:
                template, template_snapshot = self.templates.select(
                    session, execution_selection, options.product_key, actor
                )
            else:
                from ..collaboration_dsl.templates import CollaborationTemplate

                template_snapshot = deepcopy(frozen_template)
                data = template_snapshot["definition"]
                template = CollaborationTemplate.from_dict(data)
                if template.definition_digest != template_snapshot["template_digest"]:
                    raise Invalid("frozen template digest mismatch")
            program, _ = template.expand(chosen["parameters"], bindings)
        else:
            program = compile_program(chosen["source"], bindings)
        return encode_definition(
            options.product_key, chosen, bindings, program, template_snapshot
        )

    @runtime_logged
    async def create_profile(self, name, stages, options):
        actor = current_actor_context()
        text(name, maximum=256)
        if type(stages) is not str:
            raise Invalid("stages must remain a required string")
        if options is not None and type(options) is not CollaborationOptions:
            raise Invalid("collaboration must be CollaborationOptions")
        if options is not None:
            options = CollaborationOptions.from_dict(asdict(options))
        if options is not None and options.request_id is not None:
            raise Invalid("Profile creation does not accept request_id")
        self.storage.authorization.check("create", actor, actor.actor)

        def write():
            with self.storage.transaction(write=True) as session:
                existing = (
                    self.storage.query(session, ProductProfileRow)
                    .filter_by(name=name)
                    .with_for_update()
                    .one_or_none()
                )
                if existing is not None:
                    if existing.execution_engine != ENGINE:
                        raise Conflict(
                            "DSL selection conflicts with existing legacy Profile name"
                        )
                    profile = self._profile(existing)
                    base = decode_definition(existing.config)
                    frozen = (
                        base["resolved_definition"]["template"]
                        if options is not None
                        and options.selection == base["collaboration"]
                        else None
                    )
                    if (
                        options is not None
                        and self._definition(session, options, stages, actor, frozen)
                        != existing.config
                    ):
                        raise Conflict("same-name Profile definition conflict")
                    return profile
                if options is None:
                    raise Missing("DSL Profile name not found")
                definition = self._definition(session, options, stages, actor)
                row = ProductProfileRow(
                    **self.storage.axes(),
                    name=name,
                    description="",
                    config=definition,
                    execution_engine=ENGINE,
                    status="ONLINE",
                    creator=audit_identity(actor),
                    modifer=audit_identity(actor),
                )
                session.add(row)
                session.flush()
                return self._profile(row)

        return await asyncio.to_thread(write)

    @runtime_logged
    async def update_profile(self, identity, **changes):
        actor = current_actor_context()
        positive_id(identity)
        if not any(v is not None for v in changes.values()):
            raise Invalid("Profile update requires a field")
        if changes.get("name") is not None:
            text(changes["name"], maximum=256)
        if changes.get("description") is not None and (
            type(changes["description"]) is not str
            or len(changes["description"]) > 2048
        ):
            raise Invalid("invalid Profile description")
        if changes.get("status") is not None:
            from ..product_profile import ProductProfileStatus

            if type(changes["status"]) is not ProductProfileStatus or changes[
                "status"
            ].value not in {"ONLINE", "OFFLINE"}:
                raise Invalid("invalid DSL Profile lifecycle transition")
        if changes.get("stages") is not None:
            raise Invalid(
                "published DSL definitions are immutable; create a new Profile"
            )

        def write():
            with self.storage.transaction(write=True) as session:
                row = (
                    self.storage.query(session, ProductProfileRow)
                    .filter_by(id=identity, execution_engine=ENGINE)
                    .with_for_update()
                    .one_or_none()
                )
                if row is None:
                    raise Missing("DSL Profile not found")
                self.storage.authorization.check("update", actor, actor.actor)
                for key in ("name", "description", "status"):
                    value = changes.get(key)
                    if value is not None:
                        setattr(row, key, value.value if key == "status" else value)
                row.modifer = audit_identity(actor)
                session.flush()
                return self._profile(row)

        return await asyncio.to_thread(write)

    @runtime_logged
    async def create_collet(
        self,
        profile_id,
        content,
        options,
        *,
        _pending=None,
        candidate_scope_binding: CandidateScopeBinding | None = None,
        candidate_scope: CandidateScope | None = None,
    ):
        actor = current_actor_context()
        if profile_id is not None:
            positive_id(profile_id)
        text(content)
        if candidate_scope is not None:
            if type(candidate_scope) is not CandidateScope:
                raise Invalid("candidate scope is invalid")
            if candidate_scope.kind != "allowlist" or not candidate_scope.bot_ids:
                raise Invalid("candidate scope contains no eligible Bots")
            if candidate_scope_binding is not None or _pending is not None:
                raise Invalid("candidate scope and hook binding are mutually exclusive")
        if options is not None and type(options) is not CollaborationOptions:
            raise Invalid("collaboration must be CollaborationOptions")
        if options is not None:
            options = CollaborationOptions.from_dict(asdict(options))
        if profile_id is None and (
            options is None
            or options.selection is None
            or options.selection["kind"] != "standard_mode"
        ):
            raise Invalid("profile-free creation requires an explicit standard mode")
        request_key = (
            digest(["create", actor.actor.to_dict(), profile_id, options.request_id])
            if options and options.request_id
            else None
        )
        scope_token = (
            request_key or uuid4().hex if candidate_scope is not None else None
        )
        binding = (
            CandidateScopeBinding(PRODUCT_COLLET_CANDIDATE_HOOK, scope_token)
            if candidate_scope is not None
            else PUBLIC_BINDING
            if candidate_scope_binding is None
            else candidate_scope_binding
        )
        if type(binding) is not CandidateScopeBinding:
            raise Invalid("invalid candidate scope binding")
        admission = task_creation(binding, options, profile_id, _pending)
        fingerprint = digest(
            [profile_id, content, asdict(options) if options else None]
            + (["task", admission.caller, admission.selector] if admission else [])
            + (
                [binding.to_dict(), candidate_scope.to_dict()]
                if candidate_scope is not None
                else [binding.to_dict()]
                if binding != PUBLIC_BINDING
                else []
            )
        )

        # Keep receipt fingerprints in the caller's original shape. Only explicit
        # choices get the invocation default; deferred prediction is unchanged.
        if options and options.selection is not None and _pending is None:
            options = replace(options, selection=_collet_selection(options.selection))

        def prepare():
            with self.storage.transaction() as session:
                row = None
                if profile_id is not None:
                    row = (
                        self.storage.query(session, ProductProfileRow)
                        .filter_by(id=profile_id)
                        .one_or_none()
                    )
                    if row is None:
                        raise Missing("Profile not found in scope")
                self.storage.authorization.check("create", actor, actor.actor)
                if request_key:
                    from ..persistence.product_relational_models import EventRow

                    event = (
                        self.storage.query(session, EventRow)
                        .filter_by(event_id="dsl_create_" + request_key)
                        .one_or_none()
                    )
                    if event:
                        receipt = json.loads(event.payload)
                        if receipt["fingerprint"] != fingerprint:
                            raise Conflict("Collet creation request_id conflict")
                        return receipt, None
                selected_binding = binding
                if _pending is not None:
                    pending_row = (
                        self.storage.query(session, ColletRow)
                        .filter_by(id=_pending[0])
                        .one_or_none()
                    )
                    if pending_row is None:
                        raise Missing("pending Collet not found")
                    selected_binding = snapshot_binding(
                        {
                            **json.loads(pending_row.execution_snapshot),
                            "platform_auto": True,
                        }
                    )
                if profile_id is None:
                    effective = self._definition(
                        session,
                        CollaborationOptions(
                            options.selection,
                            options.product_key or "agent_collaboration",
                            options.bindings if options.bindings is not None else {},
                        ),
                        "",
                        actor,
                    )
                    return None, {
                        "candidate_scope_binding": selected_binding,
                        "explicit_candidate_scope": (
                            candidate_scope.to_dict()
                            if candidate_scope is not None
                            else None
                        ),
                        "profile_digest": None,
                        "base_profile_schema": None,
                        "definition": decode_definition(effective),
                    }
                if row.status != "ONLINE":
                    raise Conflict("Profile must be ONLINE")
                if row.execution_engine == ENGINE:
                    base = decode_definition(row.config)
                    key = base["product_key"]
                    if (
                        options
                        and options.product_key is not None
                        and options.product_key != key
                    ):
                        raise Invalid("Collet override cannot change product namespace")
                    if (
                        options is None
                        or options.selection is None
                        and options.bindings is None
                    ):
                        effective = row.config
                    else:
                        selected = options.selection or base["collaboration"]
                        bindings = (
                            options.bindings
                            if options.bindings is not None
                            else base["bindings"]
                        )
                        frozen = (
                            base["resolved_definition"]["template"]
                            if options.selection is None
                            else None
                        )
                        effective = self._definition(
                            session,
                            CollaborationOptions(selected, key, bindings),
                            "",
                            actor,
                            frozen,
                        )
                else:
                    if (
                        options is None
                        or options.selection is None
                        or options.product_key is None
                    ):
                        raise Invalid(
                            "legacy Profile requires explicit DSL selection/product_key"
                        )
                    _, old_stages = decode_config(row.config)
                    bound = options.bindings
                    effective = self._definition(
                        session,
                        CollaborationOptions(
                            options.selection,
                            options.product_key,
                            bound,
                        ),
                        old_stages if bound is None else "",
                        actor,
                    )
                return None, {
                    "candidate_scope_binding": selected_binding,
                    "explicit_candidate_scope": (
                        candidate_scope.to_dict()
                        if candidate_scope is not None
                        else None
                    ),
                    "profile_digest": digest(row.config),
                    "base_profile_schema": "product-profile/config@3"
                    if row.execution_engine == ENGINE
                    else "product-profile/config@2",
                    "definition": decode_definition(effective),
                }

        replay, prepared = await asyncio.to_thread(prepare)
        if replay is not None:
            state = await asyncio.to_thread(
                self.storage.read, replay["collet_id"], actor
            )
            return CollaborationCollet(
                state.collet["id"],
                state.collet["content"],
                state.collet["status"],
                profile_id,
            )
        settings = (
            await asyncio.to_thread(self.settings_provider)
            if self.settings_provider is not None
            else self.settings
        )
        if settings is None:
            raise Invalid("DSL platform skill bindings and budgets are not configured")
        definition = prepared["definition"]
        program = Program.from_dict(definition["resolved_definition"]["program"])
        skills = settings.skills.for_task("plan_next" in program.capabilities)
        binding = prepared["candidate_scope_binding"]
        scoped_host = CandidateScopedCollaborationHost(
            self.host,
            CandidateScopePolicy(
                {
                    PRODUCT_COLLET_CANDIDATE_HOOK: StaticCandidateScopeHook(
                        candidate_scope
                    )
                }
            )
            if candidate_scope is not None
            else self.candidate_scopes,
            binding,
            actor,
        )
        with runtime_span(
            "dsl.collet.preflight", collet_id=_pending[0] if _pending else None
        ):
            recruitment = (
                await asyncio.to_thread(freeze_task, admission, scoped_host, skills)
                if admission
                else None
            )
            target = recruitment.get("initial_target_uuid") if recruitment else None
            with worker_skill_scope(recruitment):
                await asyncio.to_thread(
                    scoped_host.require,
                    program.capabilities,
                    skills,
                    [target] if target else [],
                    actor,
                )
        body = program.node()
        width = rollout_width(body) if body["method"] == "multi_rollout" else 1
        if (
            width > settings.limits["max_total_rollout_revisions"]
            or program.max_stages > settings.limits["max_stage_count"]
        ):
            raise Invalid("program exceeds configured platform execution budget")
        snapshot = {
            "execution_engine": ENGINE,
            "candidate_scope_binding": binding.to_dict(),
            **(
                {"explicit_candidate_scope": candidate_scope.to_dict()}
                if candidate_scope is not None
                else {}
            ),
            "definition": definition,
            "base_profile_id": profile_id,
            "base_profile_schema": prepared["base_profile_schema"],
            "base_profile_digest": prepared["profile_digest"],
            "selection_source": (
                "collet"
                if profile_id is None
                else "collet_override"
                if options and (options.selection or options.bindings is not None)
                else "profile"
            ),
            "body": body["args"][0] if body["method"] == "multi_rollout" else body,
            "skills": skills,
            "limits": deepcopy(settings.limits),
            "deadline": int(time.time()) + settings.timeout_seconds,
        }
        if recruitment:
            snapshot["task_recruitment"] = recruitment
        snapshot["snapshot_digest"] = digest(snapshot)

        def create():
            with self.storage.transaction(write=True) as session:
                if profile_id is not None:
                    profile = (
                        self.storage.query(session, ProductProfileRow)
                        .filter_by(id=profile_id)
                        .with_for_update()
                        .one_or_none()
                    )
                    if (
                        profile is None
                        or profile.status != "ONLINE"
                        or digest(profile.config) != prepared["profile_digest"]
                    ):
                        raise Conflict("base Profile changed during Collet admission")
                if request_key:
                    from ..persistence.product_relational_models import EventRow

                    prior = (
                        self.storage.query(session, EventRow)
                        .filter_by(event_id="dsl_create_" + request_key)
                        .one_or_none()
                    )
                    if prior:
                        receipt = json.loads(prior.payload)
                        if receipt["fingerprint"] != fingerprint:
                            raise Conflict("Collet creation request_id conflict")
                        return receipt["collet_id"]
                pending_row = None
                if _pending is not None:
                    from .pending_modes import PENDING_ENGINE

                    pending_row = (
                        self.storage.query(session, ColletRow)
                        .filter_by(id=_pending[0])
                        .with_for_update()
                        .one_or_none()
                    )
                    if pending_row is None:
                        raise Missing("pending Collet not found")
                    if pending_row.execution_engine == ENGINE:
                        return pending_row.id
                    pending_data = json.loads(pending_row.execution_snapshot)
                    if (
                        pending_row.execution_engine != PENDING_ENGINE
                        or pending_row.status != "PENDING_MODE"
                        or pending_data["fence"] != _pending[1]
                        or pending_row.product_profile_id != profile_id
                        or pending_row.content != content
                        or snapshot_binding({**pending_data, "platform_auto": True})
                        != binding
                    ):
                        raise Conflict("stale mode decision")
                    snapshot["platform_auto"] = {
                        "selection": pending_data["selection"],
                        "created_at": pending_data["created_at"],
                    }
                    snapshot["snapshot_digest"] = digest(
                        {k: v for k, v in snapshot.items() if k != "snapshot_digest"}
                    )
                row = pending_row or ColletRow(
                    **self.storage.axes(),
                    collab_context_id="collet_"
                    + (
                        scope_token
                        if scope_token is not None
                        else request_key
                        if profile_id is None and request_key
                        else uuid4().hex
                    ),
                    content=content,
                    status="CREATED",
                    product_profile_id=profile_id,
                    current_rollout_id=None,
                    actor_ref=canonical(actor.actor.to_dict()),
                    context_spec="{}",
                    context_version=1,
                    execution_engine=ENGINE,
                    execution_snapshot=canonical(snapshot),
                )
                if pending_row is not None:
                    row.execution_engine = ENGINE
                    row.execution_snapshot = canonical(snapshot)
                    row.status = "CREATED"
                session.add(row)
                session.flush()
                for index in range(width):
                    rollout = ColletRolloutRow(
                        **self.storage.axes(),
                        collet_id=row.id,
                        ordinal=index + 1,
                        predecessor_id=None,
                        content=content
                        + f"\n候选 {index + 1}/{width}：独立探索并保留本候选证据。",
                        status="CREATED",
                        generation=0,
                    )
                    session.add(rollout)
                    session.flush()
                    rollout.root_rollout_id = rollout.id
                session.flush()
                self.storage.event(
                    session, row, "created", {"profile_id": profile_id}, actor, 1
                )
                if request_key:
                    from ..persistence.product_relational_models import EventRow

                    session.add(
                        EventRow(
                            **self.storage.axes(),
                            collab_context_id=row.collab_context_id,
                            event_id="dsl_create_" + request_key,
                            event_kind="collaboration_dsl.create_receipt",
                            primitive_type="Collaboration",
                            actor_ref=canonical(actor.actor.to_dict()),
                            visibility="private",
                            payload=canonical(
                                {"fingerprint": fingerprint, "collet_id": row.id}
                            ),
                            context_version_after=1,
                            occurred_at=datetime.now(timezone.utc),
                        )
                    )
                session.flush()
                state = self.storage._load(session, row)
                tick(state)
                self.storage.save(session, row, state, actor)
                return row.id

        try:
            identity = await asyncio.to_thread(create)
        except IntegrityError:
            if profile_id is not None or request_key is None:
                raise
            # The scoped deterministic context key serializes profile-free races.
            # The losing transaction rolls back; only a matching durable receipt
            # can turn that uniqueness race into an idempotent success.
            replay, _ = await asyncio.to_thread(prepare)
            if replay is None:
                raise
            identity = replay["collet_id"]
        runtime_event("dsl.collet.activated", collet_id=identity)
        return CollaborationCollet(identity, content, "RUNNING", profile_id)

    def _stage_artifacts(self, collet_id, references):
        if self.artifact_reader is None:
            return []
        if type(references) is not list:
            raise Invalid("invalid persisted Stage artifacts")
        result = []
        for reference in references:
            if (
                type(reference) is not dict
                or type(reference.get("artifact_id")) is not str
            ):
                raise Invalid("invalid persisted Stage artifact reference")
            record = self.artifact_reader.get(reference["artifact_id"], collet_id)
            result.append(
                Artifact(
                    "text",
                    record["name"],
                    ArtifactContentText(record["content"]),
                )
            )
        return result

    async def query(self, collet_id, all_rollout):
        if type(all_rollout) is not bool:
            raise Invalid("all_rollout must be boolean")
        from ..product_profile_service.contracts import RolloutList

        positive_id(collet_id)
        state = await asyncio.to_thread(
            self.storage.read, collet_id, current_actor_context()
        )
        values = state.rollouts if all_rollout else state.heads()
        result = []
        for rollout in values:
            typed_stages = []
            for stage in state.stages:
                if stage["rollout_id"] != rollout["id"]:
                    continue
                task = state.tasks[stage["active_task_id"]]
                attempts = [
                    dispatch
                    for dispatch in state.dispatches.values()
                    if dispatch["task_id"] == task["task_id"]
                ]
                typed_stages.append(
                    StageRollout(
                        name=stage["name"],
                        stage_rollout_id=stage["id"],
                        status=_status(_STAGE_STATUS, stage["status"]),
                        assignee_type=stage["assignee_type"],
                        assignee_uuid=stage["assignee_uuid"],
                        input=stage["input"],
                        session_id=stage["session_id"],
                        artifacts=self._stage_artifacts(collet_id, stage["artifacts"]),
                        acceptances=_stage_acceptances(stage["acceptances"]),
                        error_msg=next(
                            (
                                attempt.get("error", "")
                                for attempt in reversed(attempts)
                                if attempt.get("error")
                            ),
                            "",
                        ),
                    )
                )
            result.append(
                ColletRollout(
                    collet_id=collet_id,
                    rollout_id=rollout["id"],
                    stages=typed_stages,
                    content=rollout["content"],
                    status=_status(_ROLLOUT_STATUS, rollout["status"]),
                )
            )
        if len(canonical([r.to_dict() for r in result]).encode()) > 8 * 1024 * 1024:
            raise Invalid("complete DSL result exceeds response budget")
        return RolloutList(
            result,
            state.collet["revision"],
            state.heads()[0]["id"],
            state.collet["stopped"],
            execution_engine=ENGINE,
        )

    @runtime_logged
    async def interactive(self, rollout_id, request_id, content):
        actor = current_actor_context()
        positive_id(rollout_id)
        text(request_id, maximum=128)
        text(content)
        identity = await asyncio.to_thread(self.storage.locate, "rollout", rollout_id)
        try:
            instruction = json.loads(content)
        except (ValueError, TypeError):
            raise Invalid(
                "DSL interaction currently requires a typed JSON command"
            ) from None
        return await asyncio.to_thread(
            self.storage.mutate,
            identity,
            actor,
            "interactive",
            lambda state: intervene(state, rollout_id, request_id, instruction, actor),
        )

    @runtime_logged
    async def approve(self, stage_id, review_id):
        text(review_id, maximum=128)
        actor = current_actor_context()
        positive_id(stage_id)
        identity = await asyncio.to_thread(self.storage.locate, "stage", stage_id)
        return await asyncio.to_thread(
            self.storage.mutate,
            identity,
            actor,
            "review",
            lambda state: approve(state, stage_id, review_id, actor),
        )

    async def stage_details(self, stage_id, limit):
        actor = current_actor_context()
        positive_id(stage_id)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise Invalid("invalid Stage message limit")
        identity = await asyncio.to_thread(self.storage.locate, "stage", stage_id)
        state = await asyncio.to_thread(self.storage.read, identity, actor)
        sessions = []
        for dispatch in state.dispatches.values():
            if dispatch["stage_id"] == stage_id:
                for bot, member in dispatch["members"].items():
                    if member["route"]:
                        result = await self.host.execute(
                            "messages",
                            uuid4().hex,
                            {"route": member["route"], "limit": limit},
                            actor,
                        )
                        sessions.append(
                            {
                                "attempt_id": dispatch["dispatch_id"],
                                "bot": bot,
                                **result,
                            }
                        )
        return CollaborationStageDetails(stage_id, sessions)

    @runtime_logged
    async def task_command(
        self, collet_id, request_id, task_id, attempt_id, event, payload
    ):
        actor = current_actor_context()
        positive_id(collet_id)
        text(request_id, maximum=128)
        if type(payload) is not dict or len(canonical(payload).encode()) > 65535:
            raise Invalid("task command requires bounded structured payload")
        # Read/authority fence before any verification I/O; late requests do not
        # fetch new provider evidence, and cannot advance a superseded task.
        state = await asyncio.to_thread(self.storage.read, collet_id, actor)
        task, dispatch, stage, active = _active(state, task_id, attempt_id, actor)
        receipt_key = digest([actor.actor.to_dict(), "command", request_id])
        if receipt_key in state.receipts:
            receipt = state.receipts[receipt_key]
            if receipt["fingerprint"] != digest([task_id, attempt_id, event, payload]):
                raise Conflict("task command receipt conflict")
            return receipt["result"]
        if active:
            validate_task_transition(state, task, stage, event)
            if event == "propose_finish":
                validate_finish_evidence(payload)
        if (
            active
            and event in {"report_final", "report_error", "report_blocked"}
            and task["spec"]["stage_mode"] == "group"
            and actor.actor.principal_id != task["spec"]["roster"][0]
        ):
            from agentclaw.community.core.errors import Forbidden

            raise Forbidden(
                "only the frozen group coordinator may report aggregate completion"
            )
        if active and event == "propose_next":
            scoped_host = self.candidate_scopes.host(
                self.host, state.snapshot, state.collet["owner"]
            )
            await asyncio.to_thread(scoped_host.check_selection, payload)
        evidence_valid = False
        if active and event in {"report_final", "propose_finish"}:
            result = await self.host.execute(
                "verify",
                digest([attempt_id, actor.actor.to_dict(), request_id, event]),
                {
                    "collet_id": collet_id,
                    "handoff": dispatch["payload"],
                    "members": dispatch["members"],
                    "event": event,
                    "evidence": payload,
                },
                actor,
            )
            evidence_valid = type(result) is dict and result.get("accepted") is True
        return await asyncio.to_thread(
            self.storage.mutate,
            collet_id,
            actor,
            "report",
            lambda s: command(
                s,
                actor,
                request_id,
                task_id,
                attempt_id,
                event,
                payload,
                evidence_valid=evidence_valid,
            ),
        )
