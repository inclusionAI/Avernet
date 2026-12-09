"""Full app routes -> signed Bot bridge -> actual DSL SQL task/artifact services.

Only the outbound provider dispatch is isolated; it cannot execute on a test host.
The detailed native Host tests separately exercise real HTTP transport adapters.
"""

import asyncio
import time
import jwt
from injector import InstanceProvider

from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationTaskBridge,
)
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
from agentclaw.community.core.task.context_collab.l6_products.collaboration_dsl.options import (
    CollaborationOptions,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.storage import (
    CollaborationStorage,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.settings import (
    CollaborationSettings,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
    DslProductRuntime,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.task_bridge import (
    TaskBridge,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.candidates import (
    HostCandidates,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_host.journal import (
    HostJournal,
)
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from tests.community.factories.bot_collaborator import make_bot
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

_KEY = "dsl-task-bridge-test-key-at-least-32-bytes"
_BOT = "dsl-endpoint-worker"
_OWNER = "dsl-endpoint-owner"


class _Secret:
    secret_user = "test"
    secret_value = _KEY


class _Resolver:
    def get_secret(self, _name):
        return _Secret()


class _IsolatedProvider:
    def require(self, *args, **kwargs):
        """External provider capability is deliberately isolated at this seam."""

    async def execute(self, kind, key, payload, actor):
        assert kind == "dispatch"
        return {
            "route": {"provider": "endpoint-isolated", "session_id": key, "run_id": key}
        }


def _headers():
    now = int(time.time())
    tenant = get_current_avernet_tenant()
    return {
        "X-Avernet-Principal": jwt.encode(
            {
                "iss": "gateway",
                "aud": "backend",
                "iat": now,
                "exp": now + 3600,
                "principals": [
                    {
                        "type": "bot",
                        "tenant": tenant,
                        "bot": {
                            "bot_uuid": _BOT,
                            "owner_id": _OWNER,
                            "tenant": tenant,
                            "app_id": 1,
                            "agent_code": "worker",
                        },
                    }
                ],
            },
            _KEY,
            algorithm="HS256",
        )
    }


def _seed(world, body):
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)
    make_bot(world, bot_id=_BOT, owner_id=_OWNER, bot_type="personal")
    actor = ActorContext(PrincipalRef("human", _OWNER), "endpoint-seed")
    access = CollaborationGrantPolicy((("endpoint", (actor.actor,)),))
    skills = HandoffSkillBindings(
        tuple(
            SkillBinding(
                operation, "test-" + operation, "1", "center://test/" + operation
            )
            for operation in ("read_dependencies", "report_final", "report_error")
        )
    )
    storage = CollaborationStorage(world.database, OwnerProductRuntimeAuthorization())
    runtime = DslProductRuntime(
        storage, access, _IsolatedProvider(), CollaborationSettings(skills)
    )

    async def create():
        with actor_context_scope(actor):
            profile = await runtime.create_profile(
                "bridge-endpoint",
                "",
                CollaborationOptions(
                    {
                        "kind": "dsl",
                        "language": "context-collab-dsl",
                        "language_version": 1,
                        "source": 'single(candidates=["' + _BOT + '"])',
                    },
                    "endpoint",
                ),
            )
            collet = await runtime.create_collet(
                profile.id, "Produce actual evidence", None
            )
            await runtime.worker.drive(collet.id, actor)
            dispatch = next(iter(storage.read(collet.id, actor).dispatches.values()))
            return collet.id, dispatch

    collet_id, dispatch = asyncio.run(create())
    body.update(
        collet_id=collet_id,
        task_id=dispatch["task_id"],
        attempt_id=dispatch["dispatch_id"],
        request_id="endpoint-request",
    )
    world.injector.binder.bind(
        CollaborationTaskBridge,
        to=InstanceProvider(
            TaskBridge(runtime, world.get(HostCandidates), HostJournal(storage))
        ),
        scope=None,
    )


def _register(resource, fields, expected):
    body = dict(fields)
    endpoint_test(
        method="POST",
        path="/api/v1/collaboration/task/dsl/" + resource,
        scenario="signed_assigned_bot_uses_real_sql",
        input=CaseInput(headers=_headers(), json_body=body),
        seed=lambda world: _seed(world, body),
        expect=ExpectSuccess(json_contains=expected),
    )(lambda: None)
    endpoint_test(
        method="POST",
        path="/api/v1/collaboration/task/dsl/" + resource,
        scenario="unsigned_caller_rejected",
        input=CaseInput(json_body={}),
        expect=ExpectError(status=401),
    )(lambda: None)


_register(
    "commands",
    {"event": "read_dependencies", "payload": {}},
    {"data": {"dependencies": [], "artifacts": []}},
)
_register(
    "artifacts",
    {"name": "evidence.txt", "content": "Real immutable endpoint evidence"},
    {"code": 200000},
)
