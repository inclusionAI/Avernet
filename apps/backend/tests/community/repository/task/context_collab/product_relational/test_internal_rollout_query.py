"""No-cookie internal GET -> real DI/service/SQL, with isolation and no writes."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector
from sqlalchemy import event

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.adapters.http.middleware import AvernetTenantMiddleware
from agentclaw.community.adapters.http.task.collaboration_registration import (
    mount_collaboration_routers,
)
from agentclaw.community.api.task.product_profile_service import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.errors import DomainError, Forbidden
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.product_runtime import (
    OwnerProductRuntimeAuthorization,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    OpenApiBotDeliveryPort,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ProductRuntimeAuthorization,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    BUSINESS_TABLES,
)
from agentclaw.community.core.task.task_config.repository_protocol import (
    TaskConfigRepositoryProtocol,
)
from agentclaw.community.core.task.task_discovery.notify_messages_provider import (
    NotifyMessagesProvider,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)
from agentclaw.community.plugin_api.auth import AuthPlugin
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.repository.task.context_collab.product_runtime_fakes import (
    FakeBot,
    FakeSender,
    LiveBots,
)

BASE = "/api/v1/collaboration/task/context_collab/collets"
LEGACY = "/api/v1/collaboration/task/products/collets"


class ReadAuthorization(OwnerProductRuntimeAuthorization):
    def __init__(self):
        self.denied = False
        self.calls = []

    def check(self, action, context, owner):
        self.calls.append((action, context, owner))
        if self.denied:
            raise Forbidden("read denied")
        super().check(action, context, owner)


@pytest.fixture
def query_http(online, replanning_configs):
    business = online
    snapshot = business.repo.create_collet(
        business.profile.id, "implement", business.owner
    )
    bot, auth, authorization = (
        FakeBot(),
        AsyncMock(spec=AuthPlugin),
        ReadAuthorization(),
    )
    auth.resolve_user_from_request.side_effect = RuntimeError("missing login cookie")
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=business.db)
    injector.binder.bind(TaskConfigRepositoryProtocol, to=replanning_configs)
    injector.binder.bind(BotRepository, to=LiveBots())
    injector.binder.bind(OpenApiBotDeliveryPort, to=bot)
    injector.binder.bind(NotifyMessagesProvider, to=FakeSender())
    injector.binder.bind(AuthPlugin, to=auth)
    injector.binder.bind(ProductRuntimeAuthorization, to=authorization)
    # Resolve the real service before HTTP, without replacing its query/repository.
    assert injector.get(ProductProfileServiceProtocol) is not None
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.add_middleware(AvernetTenantMiddleware)
    mount_collaboration_routers(app)
    attach_injector(app, injector)
    with TestClient(app) as client:
        yield SimpleNamespace(
            business=business,
            snapshot=snapshot,
            path=f"{BASE}/{snapshot.collet.id}/rollouts",
            client=client,
            bot=bot,
            auth=auth,
            authorization=authorization,
        )


def stored_rows(business):
    with business.db.orm_session() as session:
        return {
            table.name: session.execute(table.select().order_by(table.c.id))
            .mappings()
            .all()
            for table in BUSINESS_TABLES
        }


def test_no_cookie_query_reads_real_snapshot_without_auth_writes_or_dispatch(
    query_http,
):
    h = query_http
    before = stored_rows(h.business)
    statements = []

    def capture(_conn, _cursor, statement, *_):
        statements.append(statement)

    event.listen(h.business.engine, "before_cursor_execute", capture)
    try:
        response = h.client.get(h.path, params={"all_rollout": "false"})
    finally:
        event.remove(h.business.engine, "before_cursor_execute", capture)
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 200000
    data = response.json()["data"]
    assert data["revision"] == h.snapshot.revision
    assert data["current_rollout_id"] == h.snapshot.current_rollout_id
    assert data["stopped"] is False
    assert len(data["rollouts"]) == 1
    current = data["rollouts"][0]
    assert current["rollout_id"] == h.snapshot.current_rollout_id
    assert current["collet_id"] == h.snapshot.collet.id
    assert [s["name"] for s in current["stages"]] == ["z_design", "a_build"]
    assert current["content"] == "implement"
    assert h.authorization.calls == [
        (
            "read",
            ActorContext(
                PrincipalRef("system", "product-runtime-ingress"), "product_query"
            ),
            h.business.owner.actor,
        )
    ]
    h.auth.resolve_user_from_request.assert_not_awaited()
    assert stored_rows(h.business) == before
    assert not any(
        sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        for sql in statements
    )
    for port in (
        h.bot.send_message,
        h.bot.get_session_messages,
        h.bot.get_session_runtime_status,
        h.bot.get_run,
        h.bot.cancel_run,
    ):
        port.assert_not_awaited()


def test_legacy_query_reads_without_login_and_uses_internal_reader(query_http):
    h = query_http
    response = h.client.get(
        f"{LEGACY}/{h.snapshot.collet.id}/rollouts",
        follow_redirects=False,
    )
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 200000
    assert response.json()["data"]["revision"] == h.snapshot.revision
    h.auth.resolve_user_from_request.assert_not_awaited()
    assert h.authorization.calls == [
        (
            "read",
            ActorContext(
                PrincipalRef("system", "product-runtime-ingress"), "product_query"
            ),
            h.business.owner.actor,
        )
    ]


@pytest.mark.parametrize("axis", ["tenant", "environment"])
def test_no_cookie_query_cannot_read_another_scope(query_http, monkeypatch, axis):
    h = query_http
    business = h.business
    foreign_env = "prod" if get_current_env() != "prod" else "pre"

    def create_foreign():
        profile = business.repo.create_profile(
            "foreign", business.composition, business.stages, business.owner
        )
        return business.repo.create_collet(
            profile.id, "private content", business.owner
        )

    if axis == "tenant":
        with avernet_tenant_scope("outside-internal"):
            foreign = create_foreign()
    else:
        with monkeypatch.context() as isolated:
            isolated.setenv("SERVER_ENV", foreign_env)
            foreign = create_foreign()
    # Neither ambient scope nor untrusted request claims override internal middleware.
    with avernet_tenant_scope("outside-internal"):
        response = h.client.get(
            f"{BASE}/{foreign.collet.id}/rollouts",
            params={"avernet_tenant": "outside-internal", "env": foreign_env},
            headers={"X-Avernet-Tenant": "outside-internal", "X-User-Id": "creator"},
        )
    assert response.status_code == 404, response.text
    assert "private content" not in response.text
    h.auth.resolve_user_from_request.assert_not_awaited()
    assert h.client.get(h.path).status_code == 200


@pytest.mark.parametrize("collet_id", ["0", "-1", "not-an-id"])
def test_no_cookie_query_rejects_invalid_ids(query_http, collet_id):
    response = query_http.client.get(f"{BASE}/{collet_id}/rollouts")
    assert response.status_code == 422, response.text


def test_no_cookie_query_rejects_invalid_flag(query_http):
    response = query_http.client.get(query_http.path, params={"all_rollout": "invalid"})
    assert response.status_code == 422, response.text


def test_no_cookie_query_returns_not_found_for_unknown_collet(query_http):
    response = query_http.client.get(f"{BASE}/999999/rollouts")
    assert response.status_code == 404, response.text


def test_no_cookie_query_still_enforces_g1_read_authorization(query_http):
    h = query_http
    h.authorization.denied = True
    before = stored_rows(h.business)
    response = h.client.get(h.path)
    assert response.status_code == 403, response.text
    assert h.authorization.calls[-1][0] == "read"
    assert stored_rows(h.business) == before
    h.auth.resolve_user_from_request.assert_not_awaited()
