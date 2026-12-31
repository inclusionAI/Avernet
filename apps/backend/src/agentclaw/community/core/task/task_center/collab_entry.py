"""Trusted Entry admission. No task identity is inferred from a Collet body."""

from __future__ import annotations

import asyncio
import json
from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import dataclass, replace
from sqlalchemy.exc import IntegrityError
from ..context_collab.l6_products.collaboration_runtime.storage import (
    CollaborationStorage,
)

from agentclaw.community.utils.app_utils import get_current_executor_app
from ..context_collab.g1_secure_govern.actor_context import ActorContext
from ..context_collab.l2_agent_network.network_refs import PrincipalRef
from ..context_collab.errors import ContextCollabValidationError as Invalid
from ..context_collab.l6_products.collaboration_runtime.observation import (
    creation_participant,
)
from ..context_collab.l6_products.collaboration_runtime.program import digest
from ..domain.identity import parse_scoped_bot_identity
from ..domain.models import Status, TaskOpResult, TaskSourceType
from ..domain.requests import TaskInfoRequest
from ..repository.collet_binding import TaskColletBinding as Binding
from ..repository.models import TaskInfoModel
from ..repository.serializers import task_spec_from_dict
from ..task_context.collab_projection import MODE, advancement

READER = ActorContext(
    PrincipalRef("system", "product-runtime-ingress"), "product_query"
)

current_submission: ContextVar[Submission | None] = ContextVar(
    "entry_submission", default=None
)


@contextmanager
def entry_control(request):
    """Carry only server-authenticated provenance through existing TaskService calls."""
    token = _control.set(request)
    try:
        yield
    finally:
        _control.reset(token)


_control = ContextVar("entry_control", default=None)


def bindings(storage, session):
    return storage.query(session, Binding).filter_by(
        executor_app=get_current_executor_app()
    )


def validate_entry(request, bot):
    if not isinstance(request, TaskInfoRequest):
        raise Invalid("trusted task Entry context required")
    session = request.execution_config.get("main_session_id")
    if (
        not isinstance(session, str)
        or not session.strip()
        or len(session) > 256
        or not isinstance(request.owner_user_id, str)
        or not request.owner_user_id.strip()
        or type(request.execution_config.get("MAX_LOOP", 3)) is not int
        or request.execution_config.get("MAX_LOOP", 3) < 1
        or request.owner_bot_id != bot
        or not parse_scoped_bot_identity(bot)
        or not request.task_spec.goal.objective.strip()
        or request.task_spec.goal.objective != request.task_spec.goal.objective.strip()
    ):
        raise Invalid("incomplete or mismatched task Entry context")


def check_owner(request, info):
    config = request.execution_config
    if (
        info is None
        or info.owner_bot_id != request.owner_bot_id
        or info.owner_user_id != request.owner_user_id
        or info.executor_app != get_current_executor_app()
        or (info.execution_config or {}).get("orchestration_mode") != MODE
        or info.execution_config.get("main_session_id") != config["main_session_id"]
        or info.task_spec != request.to_task_info(info.task_id).task_spec.to_dict()
    ):
        raise Invalid("Entry context does not own this Goal")


@dataclass(frozen=True)
class Submission:
    """One authorized product registration. Never run a mode from TaskService."""

    request: TaskInfoRequest
    storage: CollaborationStorage
    request_key: str
    intent_digest: str

    async def execute(self, service):
        if not service._graph.has_repository:
            raise Invalid("durable task graph required")
        return await asyncio.to_thread(self._reserve_or_replay, service)

    def _reserve_or_replay(self, service):
        try:
            return self._reserve(service)
        except IntegrityError:
            # Only a verified same-intent winner makes a concurrent insert a replay.
            with self.storage.transaction() as session:
                winner = self._replay(session)
                if winner is None:
                    raise
                return winner

    def _task(self, session, task_id, *, lock=False):
        query = session.query(TaskInfoModel).filter_by(
            task_id=task_id,
            env=self.storage.axes()["env"],
            executor_app=get_current_executor_app(),
        )
        row = (query.with_for_update() if lock else query).one_or_none()
        check_owner(self.request, row.to_record() if row else None)
        return row

    def _replay(self, session):
        bound = (
            bindings(self.storage, session)
            .filter_by(request_key=self.request_key)
            .one_or_none()
        )
        if bound is None:
            return None
        if not bound.active or bound.intent_digest != self.intent_digest:
            raise Invalid("execution request already registered with different intent")
        row = self._task(session, bound.task_id)
        return TaskOpResult(
            row.task_id,
            True,
            node_id=row.task_id,
            run_id=int(row.graph_run_id),
            extend_props={"orchestration_mode": MODE},
        )

    def _next_round(self, session, service, task_id):
        row = self._task(session, task_id, lock=True)
        prior = (
            bindings(self.storage, session)
            .filter_by(task_id=task_id, active=True)
            .with_for_update()
            .one_or_none()
        )
        if not prior or prior.collet_id is None:
            raise Invalid("no settled execution for this Goal")
        old = self.storage._root(session, prior.collet_id, READER, "read", lock=True)
        plan = advancement(self.storage._load(session, old))
        props = json.loads(row.graph_extend_props)
        config = self.request.execution_config
        if (
            old.context_version != prior.revision
            or plan.uncertain
            or plan.review
            or plan.active
            or row.status != Status.RUNNING
            or plan.reason not in {"SUCCEEDED", "FAILED"}
            or props.get("collet_status") != plan.reason
            or props.get("collet_id") != prior.collet_id
            or prior.collet_id != config.get("collet_id")
            or prior.revision != config.get("collet_revision")
            or prior.revision != props.get("collet_revision")
            or prior.round_no
            >= int(row.to_record().execution_config.get("MAX_LOOP", 3))
        ):
            raise Invalid("previous execution is not eligible for another round")
        # Fence the old projection and delayed verdicts before the next create request.
        sequence = prior.round_no + 1
        service._graph._advance_collaboration_round(row, None, sequence)
        prior.active = False
        return sequence

    def _reserve(self, service):
        config = self.request.execution_config
        with self.storage.transaction(write=True) as session:
            prior = self._replay(session)
            if prior is not None:
                return prior
            if config.get("task_id"):
                task_id = config["task_id"]
                sequence = self._next_round(session, service, task_id)
            else:
                task_id, sequence = service._task_id_provider(), 1
                clean = replace(
                    self.request,
                    execution_config={
                        "orchestration_mode": MODE,
                        "task_type": "dynamic",
                        "main_session_id": config["main_session_id"],
                        **{
                            k: config[k]
                            for k in ("MAX_LOOP", "lifecycle_stage")
                            if k in config
                        },
                    },
                )
                service._graph._initialize_collaboration(
                    session, clean.to_task_info(task_id)
                )
            session.add(
                Binding(
                    **self.storage.axes(),
                    executor_app=get_current_executor_app(),
                    request_key=self.request_key,
                    intent_digest=self.intent_digest,
                    task_id=task_id,
                    round_no=sequence,
                )
            )
            session.flush()
            row = self._task(session, task_id)
            return TaskOpResult(
                task_id,
                True,
                node_id=task_id,
                run_id=int(row.graph_run_id),
                extend_props={"orchestration_mode": MODE},
            )

    def _binding(self, session, *, lock=False):
        query = bindings(self.storage, session).filter_by(request_key=self.request_key)
        bound = (query.with_for_update() if lock else query).one_or_none()
        if not bound or bound.intent_digest != self.intent_digest or not bound.active:
            raise Invalid("missing, superseded or conflicting execution registration")
        return bound

    def attach(self, session, state):
        # Participant is invoked inside the Runtime transaction, not on receipt replay.
        task_id = self._binding(session).task_id
        row = self._task(session, task_id, lock=True)
        bound = self._binding(session, lock=True)
        if row.status != Status.RUNNING or bound.collet_id is not None:
            raise Invalid("Goal is not awaiting execution")
        bound.collet_id = state.collet["id"]
        # Fence a delayed stop of the pending registration before the first projection.
        props = json.loads(row.graph_extend_props)
        props.update(
            collet_id=bound.collet_id, collet_revision=0, collet_status="CREATED"
        )
        row.graph_extend_props = json.dumps(props, ensure_ascii=False)
        row.graph_version += 1
        session.flush()

    def verify(self, cid):
        with self.storage.transaction() as session:
            bound = self._binding(session)
            self._task(session, bound.task_id)
            if bound.collet_id != cid:
                raise Invalid("Collet does not belong to this Goal")


def _submission(storage, entry, request_id, bot):
    validate_entry(entry, bot)
    if (
        not isinstance(request_id, str)
        or not request_id.strip()
        or len(request_id.encode()) > 128
    ):
        raise Invalid("task Entry requires a stable request_id")
    has_previous = [
        k in entry.execution_config for k in ("task_id", "collet_id", "collet_revision")
    ]
    if any(has_previous) and not (
        all(has_previous)
        and isinstance(entry.execution_config["task_id"], str)
        and entry.execution_config["task_id"].strip()
        and all(
            type(entry.execution_config[k]) is int and entry.execution_config[k] > 0
            for k in ("collet_id", "collet_revision")
        )
    ):
        raise Invalid("incomplete previous execution reference")
    # Request identity locates the reservation. Authorization is checked separately.
    key = _request_key(storage, request_id)
    config = entry.execution_config
    intent = digest(
        [
            entry.owner_user_id,
            entry.owner_bot_id,
            entry.source_type.value,
            entry.to_task_info("").task_spec.to_dict(),
            {
                k: config.get(k)
                for k in (
                    "main_session_id",
                    "task_id",
                    "collet_id",
                    "collet_revision",
                    "MAX_LOOP",
                    "lifecycle_stage",
                )
            },
        ]
    )
    return Submission(entry, storage, key, intent)


async def _register(adapter, submission):
    token = current_submission.set(submission)
    try:
        return await adapter.tasks.execute(submission.request)
    finally:
        current_submission.reset(token)


def _request_key(storage, request_id):
    return digest([storage.axes(), get_current_executor_app(), request_id])


def _lookup(storage, request_id, authenticated_bot):
    """Recover only a registered Goal, never infer ownership from request_id.

    The calling product ingress must authenticate the Bot independently of the
    Collet body. The registration already authorized the user and main session.
    """
    key = _request_key(storage, request_id)
    with storage.transaction() as session:
        bound = bindings(storage, session).filter_by(request_key=key).one_or_none()
        if not bound:
            return None
        row = (
            session.query(TaskInfoModel)
            .filter_by(
                task_id=bound.task_id,
                env=storage.axes()["env"],
                executor_app=get_current_executor_app(),
            )
            .one_or_none()
        )
        if not row or not bound.active or row.owner_bot_id != authenticated_bot:
            raise Invalid("invalid execution owner or superseded registration")
        info = row.to_record()
        entry = TaskInfoRequest(
            task_spec_from_dict(info.task_spec),
            TaskSourceType(info.source_type),
            info.owner_user_id,
            info.owner_bot_id,
            info.execution_config,
        )
        validate_entry(entry, authenticated_bot)
        check_owner(entry, info)
        return Submission(entry, storage, key, bound.intent_digest)


from ..context_collab.l6_products.product_profile_service.task_recruitment import (
    active_task_admission,
    task_admission_scope,
)


async def _create_registered(
    adapter, authenticated_bot, products, content, options, binding
):
    if authenticated_bot != binding.reference:
        raise Invalid("execution does not match authenticated initiator")
    submission = await asyncio.to_thread(
        _lookup, adapter.storage, options.request_id, authenticated_bot
    )
    if submission is None:
        raise Invalid("missing execution registration")
    admission = active_task_admission()
    default_query = submission.request.task_spec.goal.objective.strip()[:2048]

    async def _run_create():
        with creation_participant(submission.attach):
            return await products.create_product_collet(
                None,
                content,
                collaboration=replace(options, request_id=submission.request_key),
                candidate_scope_binding=binding,
            )

    if (
        admission is not None
        and admission.selector is None
        and admission.search_query is None
        and default_query
    ):
        with task_admission_scope(replace(admission, search_query=default_query)):
            result = await _run_create()
    else:
        result = await _run_create()
    await asyncio.to_thread(submission.verify, result.id)
    # A committed receipt must survive a transient projection/delivery outage.
    # The durable watermark and pending wake will be picked up by reconciliation.
    try:
        await adapter.sync(result.id)
    except Exception as exc:
        import logging

        logging.getLogger(__name__).warning(
            "Goal projection pending collet=%s error=%s", result.id, type(exc).__name__
        )
    return result
