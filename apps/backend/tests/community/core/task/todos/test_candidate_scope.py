"""Todo eligibility stays in the business hook; repositories use real scoped SQL."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.core.repository.implementations.bot.bot import BotRepository
from agentclaw.community.core.repository.implementations.task.todos import (
    TodoRepository,
)
from agentclaw.community.core.spaces.models import SpaceType
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ProductActivationCancelledError,
)
from agentclaw.community.core.task.todos.candidate_scope import TodoCandidateScopeHook
from agentclaw.community.core.task.todos.models import TodoMode
from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoModel,
    TodoSourceBindingModel,
    TodoStageInstanceModel,
)
from agentclaw.community.core.base import Base
from agentclaw.community.plugin_api.models import BotModel
from tests.community.core.task.context_collab.collaboration_dsl import (
    fixtures as dsl_fixtures,
)

runtime = dsl_fixtures.runtime


@pytest.fixture
def business(runtime):
    h = runtime
    Base.metadata.create_all(
        h.engine,
        tables=[
            m.__table__
            for m in (
                TodoModel,
                TodoSourceBindingModel,
                TodoStageInstanceModel,
                BotModel,
            )
        ],
    )
    repository = TodoRepository(h.storage.db)
    todo = repository.create_todo(
        space_id=7,
        title="delegate",
        description="goal",
        bot_id=None,
        bot_name=None,
        created_by="creator",
        mode=TodoMode.PLATFORM_AUTO,
    )
    access = Mock(spec=SpaceAccessServiceProtocol)
    access.require_space_member.return_value = (
        SimpleNamespace(id=7, space_type=SpaceType.TEAM),
        Mock(),
    )
    bots = BotRepository(h.storage.db)
    hook = TodoCandidateScopeHook(repository, bots, access)
    h.todo, h.todo_repository, h.bots, h.access, h.hook = (
        todo,
        repository,
        bots,
        access,
        hook,
    )
    return h


def add_bot(h, bot_id, *, space_id=7, entity_id=None, owner_id="creator", **extra):
    with h.storage.transaction(write=True) as session:
        session.add(
            BotModel(
                bot_id=bot_id,
                entity_id=entity_id or bot_id,
                entity_type="bot",
                creator_id="creator",
                owner_id=owner_id,
                space_id=space_id,
                status="ACTIVE",
                **extra,
            )
        )


def test_hook_returns_all_active_bots_only_in_todo_space_including_private_and_other_owners(
    business,
):
    h = business
    add_bot(h, "private", public="0")
    add_bot(h, "colleague", owner_id="colleague")
    add_bot(h, "public-outsider", space_id=8, public="1")
    add_bot(h, "legacy-null", space_id=None)
    scope = h.hook.resolve(
        h.todo.todo_id, initiator_type="human", initiator_id="creator"
    )
    assert scope.to_dict() == {"kind": "allowlist", "bot_ids": ["colleague", "private"]}
    h.access.require_space_member.assert_called_once_with(
        space_id=7, user_id="creator", env=get_current_env()
    )


@pytest.mark.parametrize(
    "change", ["deleted", "inactive", "env", "tenant", "ambiguous", "ownerless"]
)
def test_hook_excludes_unavailable_or_ambiguous_candidates(business, change):
    h = business
    add_bot(h, "bot-a")
    if change == "ambiguous":
        add_bot(h, "bot-a", entity_id="other", owner_id="other", space_id=8)
    else:
        values = {
            "deleted": {"is_delete": 1},
            "inactive": {"status": "FAILED"},
            "env": {"env": "other-env"},
            "tenant": {"avernet_tenant": "other-tenant"},
            "ownerless": {"owner_id": ""},
        }[change]
        with h.storage.transaction(write=True) as session:
            h.storage.query(session, BotModel).filter_by(bot_id="bot-a").update(values)
    assert h.hook.resolve(
        h.todo.todo_id, initiator_type="human", initiator_id="creator"
    ).to_dict() == {
        "kind": "allowlist",
        "bot_ids": [],
    }


def test_hook_lists_every_page_and_observes_move_on_next_resolution(business):
    h = business
    for i in range(205):
        add_bot(h, f"bot-{i:03}")
    assert (
        len(
            h.hook.resolve(
                h.todo.todo_id, initiator_type="human", initiator_id="creator"
            ).bot_ids
        )
        == 205
    )
    with h.storage.transaction(write=True) as session:
        h.storage.query(session, BotModel).filter_by(bot_id="bot-204").update(
            {"space_id": 8}
        )
    scope = h.hook.resolve(
        h.todo.todo_id, initiator_type="human", initiator_id="creator"
    )
    assert len(scope.bot_ids) == 204
    assert "bot-204" not in scope.bot_ids


def test_revoked_space_access_or_lookup_failure_propagates(business):
    h = business
    h.access.require_space_member.side_effect = Forbidden("revoked")
    with pytest.raises(Forbidden):
        h.hook.resolve(h.todo.todo_id, initiator_type="human", initiator_id="creator")
    h.access.require_space_member.side_effect = None
    bots = Mock(spec=h.bots)
    bots.list_by_conditions.side_effect = RuntimeError("Bot storage unavailable")
    hook = TodoCandidateScopeHook(h.todo_repository, bots, h.access)
    with pytest.raises(RuntimeError, match="storage unavailable"):
        hook.resolve(h.todo.todo_id, initiator_type="human", initiator_id="creator")
    assert bots.list_by_conditions.called


@pytest.mark.parametrize(
    "principal_type,principal_id",
    [("human", "other"), ("bot", "creator"), ("system", "creator")],
)
def test_hook_requires_original_human_creator(business, principal_type, principal_id):
    h = business
    with pytest.raises(Invalid, match="original delegated Todo creator"):
        h.hook.resolve(
            h.todo.todo_id, initiator_type=principal_type, initiator_id=principal_id
        )
    h.access.require_space_member.assert_not_called()


def test_todo_hook_is_wired_by_business_composition_not_engine(business):
    from injector import Injector
    from agentclaw.community.core.repository.protocols.bot import (
        BotRepository as BotsContract,
    )
    from agentclaw.community.core.repository.protocols.task.todos import (
        TodoRepositoryProtocol,
    )
    from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
        CandidateScopePolicy,
    )
    from agentclaw.community.core.task.todos.candidate_scope import TODO_CANDIDATE_HOOK
    from agentclaw.community.core.task.context_collab.collaboration import (
        CandidateScopeBinding,
    )
    from agentclaw.community.di.modules.task.todo_platform_auto import (
        TodoPlatformAutoModule,
    )

    h = business
    add_bot(h, "bot-a")
    injector = Injector(auto_bind=False)
    injector.binder.bind(BotsContract, to=h.bots)
    injector.binder.bind(TodoRepositoryProtocol, to=h.todo_repository)
    injector.binder.bind(SpaceAccessServiceProtocol, to=h.access)
    injector.binder.install(TodoPlatformAutoModule())
    scope = injector.get(CandidateScopePolicy).resolve(
        CandidateScopeBinding(TODO_CANDIDATE_HOOK, h.todo.todo_id), h.actor
    )
    assert scope.bot_ids == ("bot-a",)
    assert h.access.require_space_member.called


@pytest.mark.parametrize("missing", ["all", "todos", "bots", "access"])
def test_product_only_di_preserves_public_scope_but_rejects_uninstalled_todo_hook(
    business, missing
):
    from injector import Injector
    from agentclaw.community.core.repository.protocols.bot import (
        BotRepository as BotsContract,
    )
    from agentclaw.community.core.repository.protocols.task.todos import (
        TodoRepositoryProtocol,
    )
    from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
        PUBLIC_BINDING,
    )
    from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
        ProductRuntimeAuthorization,
    )
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
        DslProductRuntime,
    )
    from agentclaw.community.core.task.todos.candidate_scope import TODO_CANDIDATE_HOOK
    from agentclaw.community.plugin_api.database import DatabasePlugin
    from agentclaw.community.core.task.context_collab.collaboration import (
        CandidateScope,
        CandidateScopeBinding,
        CollaborationHost,
    )
    from agentclaw.community.di.modules.task.collaboration_dsl import (
        CollaborationDslModule,
    )
    from agentclaw.community.di.modules.task.todo_platform_auto import (
        TodoPlatformAutoModule,
    )

    h = business
    injector = Injector(auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=h.storage.db)
    injector.binder.bind(ProductRuntimeAuthorization, to=h.storage.authorization)
    injector.binder.bind(CollaborationHost, to=h.host)
    for name, contract, implementation in (
        ("todos", TodoRepositoryProtocol, h.todo_repository),
        ("bots", BotsContract, h.bots),
        ("access", SpaceAccessServiceProtocol, h.access),
    ):
        if missing not in {"all", name}:
            injector.binder.bind(contract, to=implementation)
    injector.binder.install(CollaborationDslModule())
    injector.binder.install(TodoPlatformAutoModule())
    dsl = injector.get(DslProductRuntime)
    assert dsl.candidate_scopes.resolve(PUBLIC_BINDING, h.actor) == CandidateScope(
        "public"
    )
    with pytest.raises(Invalid, match="hook is not installed"):
        dsl.candidate_scopes.resolve(
            CandidateScopeBinding(TODO_CANDIDATE_HOOK, h.todo.todo_id), h.actor
        )


def test_installed_candidate_hook_provider_failure_is_not_hidden(business):
    from injector import Injector
    from agentclaw.community.core.repository.protocols.bot import (
        BotRepository as BotsContract,
    )
    from agentclaw.community.core.repository.protocols.task.todos import (
        TodoRepositoryProtocol,
    )
    from agentclaw.community.core.task.context_collab.g1_secure_govern.candidate_scope import (
        CandidateScopePolicy,
    )
    from agentclaw.community.di.modules.task.todo_platform_auto import (
        TodoPlatformAutoModule,
    )

    def broken_access():
        raise RuntimeError("installed provider failed")

    h = business
    injector = Injector(auto_bind=False)
    injector.binder.bind(BotsContract, to=h.bots)
    injector.binder.bind(TodoRepositoryProtocol, to=h.todo_repository)
    injector.binder.bind(SpaceAccessServiceProtocol, to=broken_access)
    injector.binder.install(TodoPlatformAutoModule())
    with pytest.raises(RuntimeError, match="installed provider failed"):
        injector.get(CandidateScopePolicy)


@pytest.mark.parametrize("failure", ["incomplete", "duplicate"])
def test_unstable_candidate_pagination_fails_closed(business, failure):
    h = business
    add_bot(h, "bot-a")
    _, rows = h.bots.list_by_conditions(space_id="7")
    bots = Mock(spec=h.bots)
    bots.list_by_conditions.side_effect = [
        (2, rows),
        (2, [] if failure == "incomplete" else rows),
    ]
    bots.list_live_by_bot_id.return_value = rows
    hook = TodoCandidateScopeHook(h.todo_repository, bots, h.access)
    with pytest.raises(Invalid, match="Todo Bot candidate listing"):
        hook.resolve(h.todo.todo_id, initiator_type="human", initiator_id="creator")
    assert bots.list_by_conditions.call_count == 2


def test_personal_space_candidate_scope_reuses_owner_policy(business):
    h = business
    h.access.require_space_member.return_value = (
        SimpleNamespace(
            id=7, space_type=SpaceType.PERSONAL, personal_owner_id="creator"
        ),
        Mock(),
    )
    add_bot(h, "owned")
    add_bot(h, "other-owner", owner_id="colleague")
    add_bot(h, "legacy-null", space_id=None)
    assert h.hook.resolve(
        h.todo.todo_id, initiator_type="human", initiator_id="creator"
    ).bot_ids == ("owned",)


def test_hook_rejects_todo_without_platform_auto_delegation(business):
    h = business
    with h.storage.transaction(write=True) as session:
        h.storage.query(session, TodoModel).filter_by(todo_id=h.todo.todo_id).update(
            {"mode": "manual"}
        )
    with pytest.raises(Invalid, match="original delegated Todo creator"):
        h.hook.resolve(h.todo.todo_id, initiator_type="human", initiator_id="creator")
    h.access.require_space_member.assert_not_called()


def test_hook_diagnostics_summarize_eligibility_and_keep_collet_correlation(
    business, caplog
):
    import json
    import logging
    from agentclaw.community.core.task.context_collab.runtime_logging import (
        runtime_span,
    )

    h = business
    add_bot(h, "eligible")
    add_bot(h, "ownerless", owner_id="")
    with caplog.at_level(logging.INFO, logger="start"):
        with runtime_span("worker.preflight", collet_id=7501, operation_id="op-scope"):
            scope = h.hook.resolve(
                h.todo.todo_id, initiator_type="human", initiator_id="creator"
            )
    assert scope.bot_ids == ("eligible",)
    records = [
        r.getMessage() for r in caplog.records if "todo.candidates." in r.getMessage()
    ]
    assert all(message.startswith("CONTEXT_COLLAB， ") for message in records)
    summary = next(
        message for message in records if "todo.candidates.summary" in message
    )
    fields = json.loads(summary.split("fields=", 1)[1])
    assert fields == {
        "todo_id": h.todo.todo_id,
        "collet_id": 7501,
        "operation_id": "op-scope",
        "candidate_count": 2,
        "eligible_count": 1,
        "rejected_count": 1,
    }
    assert any('"reason": "bot_owner_unavailable"' in message for message in records)
    assert "space_id" not in "\n".join(records)
    assert "goal" not in "\n".join(records)


def test_hook_errors_are_logged_without_membership_exception_contents(business, caplog):
    import logging

    h = business
    error = Forbidden("private member list and credential")
    h.access.require_space_member.side_effect = error
    with caplog.at_level(logging.ERROR, logger="start"):
        with pytest.raises(Forbidden) as raised:
            h.hook.resolve(
                h.todo.todo_id, initiator_type="human", initiator_id="creator"
            )
    assert raised.value is error
    records = [
        r.getMessage() for r in caplog.records if "todo.candidates." in r.getMessage()
    ]
    assert any(
        "todo.candidates.space_access state=failed" in message for message in records
    )
    assert all(message.startswith("CONTEXT_COLLAB_ERROR, ") for message in records)
    assert any(
        "error_type=Forbidden" in message
        and f'"todo_id": "{h.todo.todo_id}"' in message
        for message in records
    )
    assert "private" not in "\n".join(records)


def test_hook_refuses_cancelled_todo_before_candidate_resolution(business):
    h = business
    with h.storage.transaction(write=True) as session:
        session.query(TodoModel).filter_by(todo_id=h.todo.todo_id).update(
            {"status": "cancelled"}
        )

    with pytest.raises(ProductActivationCancelledError):
        h.hook.resolve(h.todo.todo_id, initiator_type="human", initiator_id="creator")

    h.access.require_space_member.assert_not_called()
