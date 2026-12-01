"""Real HTTP authentication, DI, Bot lookup and durable queue submission."""
import asyncio
from datetime import datetime

from agentclaw.community.api.bot_retirement import BotRetirementProtocol
from agentclaw.community.core.repository.protocols.platform import TaskQueueRepositoryProtocol
from agentclaw.community.core.service_bot.services.bot_retirement import BotRetirementLifecycle, RETIRE_TASK
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.core.task_queue.types import Complete
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.di.config import TaskQueueWorkerConfig
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.plugin_api.models import BotModel
from tests.community.factories.access import make_staff_user
from tests.community.factories.bot_collaborator import make_bot
from tests.community.framework import CaseInput, ExpectError, ExpectSuccess, endpoint_test

ADMIN = "100000"
PATH = "/api/system/bot-retirements"
BODY = {"bot_id": "retirement-target", "owner_id": "owner", "reason": "Resource retirement"}


def seed(world):
    make_staff_user(world, user_id=ADMIN)
    make_bot(world, bot_id="protected-first", owner_id="owner", bot_type="personal")
    make_bot(world, bot_id=BODY["bot_id"], owner_id="owner", bot_type="personal")
    with world.get(DatabasePlugin).orm_session() as db:
        db.query(BotModel).filter(BotModel.bot_id == "protected-first").update(
            {"gmt_create": datetime(2000, 1, 1)},
        )
    # Configuration seam, not a patched application path. Register just as boot
    # does; the harness drives one real worker iteration after the HTTP response.
    world.injector.binder.bind(TaskQueueWorkerConfig, to=TaskQueueWorkerConfig(enabled=True))
    asyncio.run(world.get(BotRetirementLifecycle).bootstrap())


def assert_queued(response, world):
    data = response.json()
    row = world.get(TaskQueueRepositoryProtocol).get_by_id(data["operation_id"])
    assert row.task_type == RETIRE_TASK
    assert row.payload["actor_id"] == ADMIN
    assert row.payload["owner_id"] == "owner"
    service = world.get(BotRetirementProtocol)
    assert service.status(actor_id=ADMIN, operation_id=row.id)["status"] == "SUCCEEDED"
    assert world.get(BotRepository).get_by_id_and_owner(BODY["bot_id"], "owner") is None


@endpoint_test(
    method="POST", path=PATH, scenario="super_admin_enqueues_cross_owner_retirement",
    seed=seed, input=CaseInput(headers={"x-user-id": ADMIN}, json_body=BODY),
    expect=ExpectSuccess(status=202, json_contains={"status": "PENDING", "actor_id": ADMIN}),
    extra_assertions=(assert_queued,),
)
def admin_can_enqueue():
    pass


@endpoint_test(
    method="POST", path=PATH, scenario="owner_not_on_admin_list_is_forbidden",
    seed=lambda world: make_staff_user(world, user_id="owner"),
    input=CaseInput(headers={"x-user-id": "owner"}, json_body=BODY),
    expect=ExpectError(status=403),
)
def owner_is_not_admin():
    pass


@endpoint_test(
    method="POST", path=PATH, scenario="body_cannot_spoof_administrator",
    seed=seed, input=CaseInput(headers={"x-user-id": ADMIN}, json_body=BODY | {"actor_id": ADMIN}),
    expect=ExpectError(status=422),
)
def actor_is_derived_from_authentication():
    pass


@endpoint_test(
    method="POST", path=PATH, scenario="wrong_owner_does_not_address_target",
    seed=seed, input=CaseInput(headers={"x-user-id": ADMIN}, json_body=BODY | {"owner_id": "wrong"}),
    expect=ExpectError(status=404),
)
def exact_owner_required():
    pass


@endpoint_test(
    method="POST", path=PATH, scenario="first_bot_protection_precedes_enqueue",
    seed=seed, input=CaseInput(headers={"x-user-id": ADMIN}, json_body=BODY | {"bot_id": "protected-first"}),
    expect=ExpectError(status=409),
)
def first_bot_stays_protected():
    pass


@endpoint_test(
    method="GET", path=PATH + "/{operation_id}", scenario="non_admin_cannot_read_operations",
    seed=lambda world: make_staff_user(world, user_id="owner"),
    input=CaseInput(headers={"x-user-id": "owner"}, path_params={"operation_id": 1}),
    expect=ExpectError(status=403),
)
def status_requires_admin():
    pass


@endpoint_test(
    method="GET", path=PATH + "/{operation_id}", scenario="missing_operation_is_404",
    seed=lambda world: make_staff_user(world, user_id=ADMIN),
    input=CaseInput(headers={"x-user-id": ADMIN}, path_params={"operation_id": 999999}),
    expect=ExpectError(status=404),
)
def missing_operation():
    pass


def seed_operation(world):
    seed(world)
    result = world.get(BotRetirementProtocol).submit(actor_id=ADMIN, **BODY)
    assert result["operation_id"] == 1


@endpoint_test(
    method="GET", path=PATH + "/{operation_id}", scenario="administrator_reads_durable_operation",
    seed=seed_operation,
    input=CaseInput(headers={"x-user-id": ADMIN}, path_params={"operation_id": 1}),
    expect=ExpectSuccess(status=200, json_contains={"operation_id": 1, "status": "PENDING", "actor_id": ADMIN}),
)
def administrator_reads_status():
    pass


def seed_service(world):
    seed(world)
    bots = world.get(BotRepository)
    bots.update_by_owner(BODY["bot_id"], "owner", {"bot_type": "service", "active_engine": "openclaw"})
    bot = bots.get_by_id_and_owner(BODY["bot_id"], "owner")
    world.get(BotPublishRepositoryProtocol).insert({
        "source_bot_pk": bot["id"], "source_bot_id": bot["bot_id"],
        "publish_bot_id": bot["bot_id"], "name": "Service retirement",
        "owner_id": "owner", "permission_owner": "owner", "status": "success",
        "version": 1, "env": get_current_env(), "ext": {},
    })


def assert_service_offline_then_deleted(response, world):
    row = world.get(TaskQueueRepositoryProtocol).get_by_id(response.json()["operation_id"])
    bots = world.get(BotRepository)
    bot = bots.get_by_id_and_owner(BODY["bot_id"], "owner")
    assert bot is not None  # First worker delivery only offlines; not premature deletion.
    records = world.get(BotPublishRepositoryProtocol).list_retirement_candidates(bot["id"], get_current_env())
    assert {r.status for r in records} == {"released", "draft"}
    handler = world.get(BotRetirementLifecycle)
    assert isinstance(handler.handle(row.payload), Complete)
    assert bots.get_by_id_and_owner(BODY["bot_id"], "owner") is None


@endpoint_test(
    method="POST", path=PATH, scenario="service_offlines_then_deletes_through_real_services",
    seed=seed_service, input=CaseInput(headers={"x-user-id": ADMIN}, json_body=BODY | {"delete_after_offline": True}),
    expect=ExpectSuccess(status=202, json_contains={"status": "PENDING", "actor_id": ADMIN}),
    extra_assertions=(assert_service_offline_then_deleted,),
)
def service_offline_delete():
    pass


def assert_service_draft_preserved(response, world):
    row = world.get(TaskQueueRepositoryProtocol).get_by_id(response.json()["operation_id"])
    assert row.payload["delete_after_offline"] is False
    assert isinstance(world.get(BotRetirementLifecycle).handle(row.payload), Complete)
    bot = world.get(BotRepository).get_by_id_and_owner(BODY["bot_id"], "owner")
    assert bot is not None
    records = world.get(BotPublishRepositoryProtocol).list_retirement_candidates(bot["id"], get_current_env())
    assert {r.status for r in records} == {"released", "draft"}


@endpoint_test(
    method="POST", path=PATH, scenario="service_defaults_to_offline_and_preserves_draft",
    seed=seed_service, input=CaseInput(headers={"x-user-id": ADMIN}, json_body=BODY),
    expect=ExpectSuccess(status=202, json_contains={"delete_after_offline": False}),
    extra_assertions=(assert_service_draft_preserved,),
)
def service_default_only_offlines():
    pass


@endpoint_test(
    method="POST", path=PATH, scenario="deletion_flag_must_be_a_json_boolean",
    seed=seed, input=CaseInput(headers={"x-user-id": ADMIN}, json_body=BODY | {"delete_after_offline": "true"}),
    expect=ExpectError(status=422),
)
def deletion_flag_is_strict():
    pass
