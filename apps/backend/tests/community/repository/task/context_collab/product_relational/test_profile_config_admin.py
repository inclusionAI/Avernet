"""Internal HTTP -> real admin DI/service/SQLite, including cross-scope writes."""

from datetime import datetime
from inspect import signature
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from agentclaw.community.adapters.http.app import _domain_error_handler
from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.error_logging import (
    capture_call_params,
    REDACTED,
)
from agentclaw.community.adapters.http.middleware import AvernetTenantMiddleware
from agentclaw.community.adapters.http.task.collaboration_registration import (
    mount_collaboration_routers,
)
from agentclaw.community.adapters.http.task.context_collab.product_profile_config import (
    ProfileConfigReplace,
    replace_profile_config,
)
from agentclaw.community.adapters.http.task.product_body_limits import (
    MAX_PRODUCT_BODY_BYTES,
)
from agentclaw.community.api.task.product_profile_config_admin import (
    ProductProfileConfigAdminProtocol,
)
from agentclaw.community.core.access import admin_scopes
from agentclaw.community.core.errors import DomainError, Forbidden
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabNotFoundError,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
    current_actor_context,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    BUSINESS_TABLES,
    ProductProfileRow,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.ports import (
    ProductProfileConfigRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.profile_config_yaml import (
    encode_config,
)
from agentclaw.community.di.modules.task.product_profile_runtime import (
    ProductProfileRuntimeModule,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

BASE = "/api/v1/collaboration/task/context_collab/product_profiles"
ADMIN = ActorContext(PrincipalRef("human", "config-admin"), "api")
TABLE = ProductProfileRow.__table__


def stored_rows(business):
    with business.db.orm_session() as session:
        return {
            table.name: [
                dict(row)
                for row in session.execute(
                    table.select().order_by(table.c.id)
                ).mappings()
            ]
            for table in BUSINESS_TABLES
        }


def profile_row(business, identity):
    with business.db.orm_session() as session:
        return dict(
            session.execute(TABLE.select().where(TABLE.c.id == identity))
            .mappings()
            .one()
        )


def put_config(h, config, *, identity=None, **extra):
    if identity is None:
        identity = h.business.profile.id
    return h.client.put(f"{BASE}/{identity}/config", json={"config": config, **extra})


@pytest.fixture
def admin_http(online, monkeypatch):
    monkeypatch.setenv("SERVER_ENV", "pre")
    monkeypatch.setattr(
        admin_scopes, "super_admin", lambda: frozenset({"config-admin"})
    )
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=online.db)
    service = injector.get(ProductProfileConfigAdminProtocol)
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.add_middleware(AvernetTenantMiddleware)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        "config-admin", "config-admin", "admin"
    )
    mount_collaboration_routers(app)
    attach_injector(app, injector)
    with TestClient(app) as client:
        yield SimpleNamespace(
            business=online, injector=injector, service=service, client=client
        )


@pytest.fixture
def replacement(admin_http):
    h = admin_http.business
    config = yaml.safe_load(encode_config(h.composition, h.stages))
    config["composition"]["required_methods"][0]["policy"]["limits"]["max_rollouts"] = (
        450
    )
    return "# Preserve this operator comment verbatim.\n" + yaml.safe_dump(
        config, allow_unicode=True, sort_keys=False
    )


@pytest.mark.parametrize("status", ["DRAFT", "ONLINE", "OFFLINE"])
@pytest.mark.parametrize("scope", ["environment", "tenant", "both"])
def test_pre_api_changes_only_config_across_scopes(
    admin_http, replacement, monkeypatch, status, scope
):
    h = admin_http
    with monkeypatch.context() as isolated:
        isolated.setenv("SERVER_ENV", "prod" if scope != "tenant" else "pre")
        tenant = "foreign-tenant" if scope != "environment" else "teamclaw"
        with avernet_tenant_scope(tenant):
            target = h.business.repo.create_profile(
                "production-profile",
                h.business.composition,
                h.business.stages,
                h.business.owner,
                description="must remain unchanged",
            )
    with h.business.db.orm_session() as session:
        session.execute(
            TABLE.update()
            .where(TABLE.c.id == target.id)
            .values(
                status=status,
                creator="human:original",
                modifer="human:last-editor",
                gmt_create=datetime(2020, 1, 2),
                gmt_modified=datetime(2020, 2, 3),
            )
        )
    before = stored_rows(h.business)
    old_row = profile_row(h.business, target.id)
    response = put_config(h, replacement, identity=target.id)
    assert response.status_code == 200, response.text
    assert response.json()["data"] == {"profile_id": target.id}
    assert profile_row(h.business, target.id) == {**old_row, "config": replacement}
    before[TABLE.name] = [
        {**row, "config": replacement} if row["id"] == target.id else row
        for row in before[TABLE.name]
    ]
    assert stored_rows(h.business) == before
    # The exception cannot disable the ordinary tenant/environment guards.
    with pytest.raises(ContextCollabNotFoundError):
        h.business.repo.get_profile(target.id)
    with pytest.raises(Forbidden):
        current_actor_context()


def test_same_config_retries_preserve_even_modified_timestamp(admin_http, replacement):
    h = admin_http
    assert put_config(h, replacement).status_code == 200
    before = stored_rows(h.business)
    assert put_config(h, replacement).status_code == 200
    assert stored_rows(h.business) == before


def test_missing_profile_is_not_created(admin_http, replacement):
    before = stored_rows(admin_http.business)
    response = put_config(admin_http, replacement, identity=999999)
    assert response.status_code == 404, response.text
    assert stored_rows(admin_http.business) == before


@pytest.mark.parametrize(
    "identity", ["0", "-1", "true", "invalid", "9223372036854775808"]
)
def test_invalid_profile_id_does_not_write(admin_http, replacement, identity):
    before = stored_rows(admin_http.business)
    response = put_config(admin_http, replacement, identity=identity)
    assert response.status_code == 422, response.text
    assert stored_rows(admin_http.business) == before


@pytest.mark.parametrize(
    "config",
    [
        None,
        True,
        3,
        {},
        [],
        "",
        "   ",
        "not: a-profile",
        "schema: invalid@9",
        "schema: !!python/object:evil {}",
        "x" * 65536,
        "# " + "中" * 22000,
    ],
)
def test_invalid_config_does_not_write(admin_http, config):
    before = stored_rows(admin_http.business)
    response = put_config(admin_http, config)
    assert response.status_code == 422, response.text
    assert stored_rows(admin_http.business) == before


@pytest.mark.parametrize(
    "extra",
    [
        "env",
        "avernet_tenant",
        "name",
        "description",
        "status",
        "creator",
        "modifer",
        "gmt_create",
        "gmt_modified",
        "stages",
        "composition",
        "profile_id",
        "context",
    ],
)
def test_body_accepts_only_config(admin_http, replacement, extra):
    before = stored_rows(admin_http.business)
    response = put_config(admin_http, replacement, **{extra: "not allowed"})
    assert response.status_code == 422, response.text
    assert stored_rows(admin_http.business) == before


def test_duplicate_yaml_keys_and_invalid_dag_do_not_write(admin_http, replacement):
    h = admin_http
    before = stored_rows(h.business)
    invalid = [replacement + "schema: product-profile/config@2\n"]
    data = yaml.safe_load(replacement)
    data["stages"][0]["depends_on"] = ["nonexistent"]
    invalid.append(yaml.safe_dump(data))
    for config in invalid:
        response = put_config(h, config)
        assert response.status_code == 422, response.text
    assert stored_rows(h.business) == before


@pytest.mark.parametrize("authenticated", [False, True])
def test_only_authenticated_super_admin_can_call_route(
    admin_http, replacement, authenticated
):
    h = admin_http

    def caller():
        if not authenticated:
            raise HTTPException(status_code=401, detail="login required")
        return AuthenticatedUser("ordinary-user", "ordinary-user", "user")

    h.client.app.dependency_overrides[get_current_user] = caller
    before = stored_rows(h.business)
    response = h.client.put(
        f"{BASE}/{h.business.profile.id}/config",
        json={"config": replacement},
        headers={"X-Staff-Id": "config-admin", "X-User-Id": "config-admin"},
    )
    assert response.status_code == (403 if authenticated else 401), response.text
    assert stored_rows(h.business) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,identity",
    [
        ("human", "ordinary-user"),
        ("system", "config-admin"),
        ("bot", "config-admin"),
    ],
)
async def test_library_and_repository_calls_also_require_admin(
    admin_http, replacement, kind, identity
):
    h = admin_http
    actor = ActorContext(PrincipalRef(kind, identity), "library")
    before = stored_rows(h.business)
    with actor_context_scope(actor), pytest.raises(Forbidden):
        await h.service.replace_config(h.business.profile.id, replacement)
    with pytest.raises(Forbidden):
        h.injector.get(ProductProfileConfigRepository).replace_config(
            h.business.profile.id, replacement, actor
        )
    assert stored_rows(h.business) == before


@pytest.mark.asyncio
async def test_unbound_service_caller_is_denied(admin_http, replacement):
    with pytest.raises(Forbidden, match="actor scope"):
        await admin_http.service.replace_config(
            admin_http.business.profile.id, replacement
        )


def test_empty_admin_configuration_denies_access(admin_http, replacement, monkeypatch):
    monkeypatch.setattr(admin_scopes, "super_admin", lambda: frozenset())
    before = stored_rows(admin_http.business)
    response = put_config(admin_http, replacement)
    assert response.status_code == 403, response.text
    assert stored_rows(admin_http.business) == before


def test_repair_does_not_parse_old_config(admin_http, replacement):
    h = admin_http
    with h.business.db.orm_session() as session:
        session.execute(
            TABLE.update()
            .where(TABLE.c.id == h.business.profile.id)
            .values(config="broken old YAML")
        )
    before = profile_row(h.business, h.business.profile.id)
    response = put_config(h, replacement)
    assert response.status_code == 200, response.text
    assert profile_row(h.business, h.business.profile.id) == {
        **before,
        "config": replacement,
    }


def test_legacy_config_document_remains_supported(admin_http, replacement):
    config = yaml.safe_load(replacement)
    config["schema"] = "product-profile/config@1"
    config["stages"] = yaml.safe_dump({"stages": config["stages"]})
    wire = yaml.safe_dump(config)
    response = put_config(admin_http, wire)
    assert response.status_code == 200, response.text
    assert (
        profile_row(admin_http.business, admin_http.business.profile.id)["config"]
        == wire
    )


@pytest.mark.asyncio
async def test_commit_failure_rolls_back_and_propagates(admin_http, replacement):
    h = admin_http
    before = stored_rows(h.business)

    def fail_commit(_session):
        raise OperationalError("test commit", {}, RuntimeError("database unavailable"))

    event.listen(Session, "before_commit", fail_commit)
    try:
        with actor_context_scope(ADMIN), pytest.raises(OperationalError):
            await h.service.replace_config(h.business.profile.id, replacement)
    finally:
        event.remove(Session, "before_commit", fail_commit)
    assert stored_rows(h.business) == before


def test_request_is_redacted_and_body_bounded(admin_http):
    params = capture_call_params(
        signature(replace_profile_config),
        (),
        {
            "private_body": ProfileConfigReplace(config="confidential YAML"),
        },
    )
    assert params["private_body"] == REDACTED
    h = admin_http
    before = stored_rows(h.business)
    response = h.client.put(
        f"{BASE}/{h.business.profile.id}/config",
        content=b"x" * (MAX_PRODUCT_BODY_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert stored_rows(h.business) == before


def test_sql_has_only_id_filter_and_preserves_timestamp(admin_http, replacement):
    h = admin_http
    statements = []

    def capture(_conn, _cursor, statement, *_):
        statements.append(statement)

    event.listen(h.business.engine, "before_cursor_execute", capture)
    try:
        response = put_config(h, replacement)
    finally:
        event.remove(h.business.engine, "before_cursor_execute", capture)
    assert response.status_code == 200, response.text
    writes = [sql for sql in statements if sql.lstrip().upper().startswith("UPDATE")]
    assert len(writes) == 1
    assert "gmt_modified=ac_context_collab_product_profile.gmt_modified" in writes[0]
    assert "avernet_tenant" not in writes[0] and "env" not in writes[0]
    assert "modifer=" not in writes[0]
