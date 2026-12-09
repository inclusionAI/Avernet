"""Shared recording host, isolated database fixture and DSL test helpers."""

from contextlib import contextmanager
from copy import deepcopy
from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScope,
    CandidateScopeBinding,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
    CandidateScopePolicy,
)

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.base import Base
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.product_runtime import (
    OwnerProductRuntimeAuthorization,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.collaboration_access import (
    CollaborationGrantPolicy,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.task_handoff import (
    SkillBinding,
    HandoffSkillBindings,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.models import (
    ContextCollabTaskModel,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    BUSINESS_TABLES,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collaboration_models import (
    DSL_TABLES,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.storage import (
    CollaborationStorage,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.options import (
    CollaborationOptions,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.settings import (
    CollaborationSettings,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
    DslProductRuntime,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.service import (
    ProductProfileService,
)


class Database:
    def __init__(self, engine):
        self.factory = sessionmaker(engine, autoflush=False)

    @contextmanager
    def transactional_orm_session(self):
        with self.factory.begin() as session:
            yield session

    orm_session = transactional_orm_session


class Host:
    def __init__(self):
        self.calls, self.requirements = [], []
        self.fail = None
        self.plans = {}
        self.results = {}

    def require(self, capabilities, skills, roster, context, *, candidate_scope):
        self.requirements.append(
            (capabilities, skills, roster, context, candidate_scope)
        )
        if self.fail == "require":
            raise RuntimeError("host unavailable")

    async def execute(self, kind, key, payload, actor):
        self.calls.append((kind, key, payload, actor))
        if self.fail == kind:
            raise RuntimeError("provider outcome unknown")
        if kind in self.results:
            return deepcopy(self.results[kind])
        if kind == "dispatch":
            return {
                "route": {
                    "provider": "recording",
                    "session_id": payload["group"]["session_id"]
                    if payload.get("group")
                    else key,
                    "run_id": key,
                }
            }
        if kind == "recruit":
            return {"participants": ["bot-a", "bot-b"][: payload["max_participants"]]}
        if kind == "select":
            return {"participants": (payload.get("candidates") or ["bot-a"])[:1]}
        if kind == "group":
            return {"session_id": key, "participants": payload["participants"]}
        if kind == "verify":
            return {"accepted": True}
        if kind == "plan":
            if payload["previous_results"]:
                return {"kind": "finish", "evidence_refs": ["artifact-1"]}
            return {
                "kind": "stage",
                "mode": "single",
                "objective": "implement",
                "acceptance": ["tested"],
                "participants": ["bot-a"],
            }
        if kind == "cancel":
            return {"confirmed": True}
        if kind == "messages":
            return {"messages": [], "complete": True}
        if kind == "reconcile":
            return {"resolved": False}  # No evidence must never become a resend.
        raise AssertionError(kind)


@pytest.fixture
def runtime(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'dsl.db'}",
        connect_args={"check_same_thread": False, "timeout": 10},
    )
    Base.metadata.create_all(
        engine, tables=[*BUSINESS_TABLES, ContextCollabTaskModel.__table__, *DSL_TABLES]
    )
    actor = ActorContext(PrincipalRef("human", "creator"), "test")
    access = CollaborationGrantPolicy(
        (("todo", (actor.actor,)),), (("todo", (actor.actor,)),), (actor.actor,)
    )
    skills = HandoffSkillBindings(
        tuple(
            SkillBinding(
                operation,
                "custom-" + operation.replace("_", "-"),
                "1",
                "center://test/" + operation,
            )
            for operation in (
                "read_dependencies",
                "report_final",
                "report_error",
                "plan_next",
            )
        )
    )
    settings = CollaborationSettings(skills)
    storage = CollaborationStorage(Database(engine), OwnerProductRuntimeAuthorization())
    host = Host()
    dsl = DslProductRuntime(storage, access, host, settings)
    facade = ProductProfileService(
        SimpleNamespace(),
        OwnerProductRuntimeAuthorization(),
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
        candidate_skills=SimpleNamespace(notify=AsyncMock()),
        collaboration_runtime=dsl,
    )
    with actor_context_scope(actor):
        dsl.templates.install_system(actor)
        yield SimpleNamespace(
            dsl=dsl,
            facade=facade,
            actor=actor,
            host=host,
            storage=storage,
            settings=settings,
            engine=engine,
        )
    engine.dispose()


def options(template="relay_central", params=None, request_id=None):
    return CollaborationOptions(
        {
            "kind": "template",
            "origin": "system",
            "template_id": template,
            "template_version": "1" if template == "open_discuss" else "2",
            "parameters": params or {"max_rollout_num": 2},
        },
        "todo",
        request_id=request_id,
    )


def inline(source, bindings=None, request_id=None):
    return CollaborationOptions(
        {
            "kind": "dsl",
            "language": "context-collab-dsl",
            "language_version": 1,
            "source": source,
        },
        "todo",
        bindings,
        request_id,
    )


async def finish(
    h, collet, *, event="report_final", body=None, index=0, request="report-1"
):
    state = h.storage.read(collet.id, h.actor)
    active = [d for d in state.dispatches.values() if d["status"] == "RUNNING"]
    d = active[index]
    bot = next(iter(d["members"]))
    with actor_context_scope(ActorContext(PrincipalRef("bot", bot), "signed-test")):
        return await h.dsl.task_command(
            collet.id,
            request,
            d["task_id"],
            d["dispatch_id"],
            event,
            body or {"artifacts": [{"artifact_id": "artifact-1", "type": "text"}]},
        )


TEST_BINDING = CandidateScopeBinding("test_candidates", "task-1")


class CandidateHook:
    def __init__(self):
        self.scope = CandidateScope("allowlist", ("bot-a", "bot-b", "bot-c"))
        self.calls = []
        self.error = None

    def resolve(self, reference, *, initiator_type, initiator_id):
        self.calls.append(
            (
                reference,
                {"principal_type": initiator_type, "principal_id": initiator_id},
            )
        )
        if self.error:
            raise self.error
        return self.scope


def install_candidate_hook(h):
    h.candidate_hook = CandidateHook()
    policy = CandidateScopePolicy({TEST_BINDING.hook: h.candidate_hook})
    h.dsl.candidate_scopes = h.dsl.worker.candidate_scopes = policy
    return policy
