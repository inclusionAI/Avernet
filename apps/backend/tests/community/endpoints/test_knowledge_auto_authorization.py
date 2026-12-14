"""Registered policy routes use real admission, policy storage and queue writes."""

from agentclaw.community.api.space_knowledge_service import (
    SpaceKnowledgeServiceProtocol,
)
from agentclaw.community.core.knowledge_management.automation.types import (
    AutomationConfig,
    POLICY_TASK,
)
from agentclaw.community.core.repository.protocols.knowledge_automation import (
    KnowledgeAutomationRepository,
)
from agentclaw.community.core.space_knowledge.service import SpaceKnowledgeService
from agentclaw.community.core.task_queue.repository.models import TaskQueueModel
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.space_knowledge import (
    KnowledgeBaseState,
    SpaceKnowledgeProvider,
)

from tests.community.endpoints.test_knowledge_management import (
    ACTOR,
    KB,
    PARAMS,
    _seed_enabled,
)
from tests.community.endpoints.test_space_knowledge import _Provider
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)


def _seed_policy(world):
    _seed_enabled(world)
    world.injector.binder.bind(AutomationConfig, to=AutomationConfig(enabled=True))
    provider = _Provider()
    provider.state = KnowledgeBaseState(
        "kb", "tenant-endpoint", "Knowledge", "", "active", ACTOR, ACTOR
    )
    world.injector.binder.bind(SpaceKnowledgeProvider, to=provider)
    # Reassemble the real service after selecting the active remote fixture.
    world.injector.binder.bind(SpaceKnowledgeServiceProtocol, to=SpaceKnowledgeService)


def _assert_policy_and_task(response, world):
    enabled = response.status_code == 200 and response.request.method == "PUT"
    policy = world.get(KnowledgeAutomationRepository).policy(1, "kb")
    assert policy["enabled"] is enabled
    assert policy["revision"] == int(enabled)
    with world.get(DatabasePlugin).orm_session() as session:
        tasks = session.query(TaskQueueModel).filter_by(task_type=POLICY_TASK).all()
        assert len(tasks) == int(enabled)
        if enabled:
            assert tasks[0].id == policy["task_id"]
            assert policy["updated_by"] == ACTOR


CASES = [
    (
        "GET",
        "creator_reads_default_off",
        ACTOR,
        {},
        ExpectSuccess(
            json_contains={"enabled": False, "revision": 0, "can_change": True}
        ),
    ),
    (
        "GET",
        "nonmember_cannot_read_policy",
        "outsider",
        {},
        ExpectError(
            status=403,
            json_contains={"detail": {"code": "SPACE_MEMBER_REQUIRED"}},
        ),
    ),
    (
        "PUT",
        "creator_enables_and_queues_fill",
        ACTOR,
        {"enabled": True, "expected_revision": 0, "operation_id": "endpoint-on"},
        ExpectSuccess(
            json_contains={
                "enabled": True,
                "revision": 1,
                "execution_status": "pending",
            }
        ),
    ),
    (
        "PUT",
        "stale_revision_keeps_policy_and_queue_unchanged",
        ACTOR,
        {"enabled": True, "expected_revision": 9, "operation_id": "stale-click"},
        ExpectError(
            status=409,
            json_contains={"detail": {"code": "KNOWLEDGE_POLICY_CONFLICT"}},
        ),
    ),
]

for method, scenario, actor, body, expectation in CASES:
    endpoint_test(
        method=method,
        path=KB + "/auto-authorization",
        scenario=scenario,
        input=CaseInput(
            path_params=PARAMS,
            headers={"x-user-id": actor, "cookie": "test_session=fixture"},
            **({"json_body": body} if body else {}),
        ),
        seed=_seed_policy,
        expect=expectation,
        extra_assertions=(_assert_policy_and_task,),
    )(lambda: None)
