"""Authenticated HTTP -> real config DI/service/SQLite, including cross-scope writes."""

from datetime import datetime
from inspect import signature
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from agentclaw.community.adapters.http.app import _domain_error_handler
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
from agentclaw.community.core.errors import DomainError, Forbidden, Unauthorized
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
from agentclaw.community.plugin_api.auth import AuthenticatedIdentity, AuthPlugin
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

BASE = "/api/v1/collaboration/task/context_collab/product_profiles"
CALLER = ActorContext(PrincipalRef("human", "config-editor"), "api")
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
def config_http(online, monkeypatch):
    monkeypatch.setenv("SERVER_ENV", "pre")
    monkeypatch.setattr(admin_scopes, "super_admin", lambda: frozenset())
    injector = Injector([ProductProfileRuntimeModule()], auto_bind=False)
    injector.binder.bind(DatabasePlugin, to=online.db)
    auth = AsyncMock(spec=AuthPlugin)
    auth.resolve_user_from_request.return_value = AuthenticatedIdentity(
        id="provider-user", staffId=CALLER.actor.principal_id, operatorName="user"
    )
    injector.binder.bind(AuthPlugin, to=auth)
    service = injector.get(ProductProfileConfigAdminProtocol)
    app = FastAPI()
    app.add_exception_handler(DomainError, _domain_error_handler)
    app.add_middleware(AvernetTenantMiddleware)
    mount_collaboration_routers(app)
    attach_injector(app, injector)
    with TestClient(app) as client:
        yield SimpleNamespace(
            business=online,
            injector=injector,
            service=service,
            client=client,
            auth=auth,
        )


@pytest.fixture
def replacement(config_http):
    h = config_http.business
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
    config_http, replacement, monkeypatch, status, scope
):
    h = config_http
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


def test_same_config_retries_preserve_even_modified_timestamp(config_http, replacement):
    h = config_http
    assert put_config(h, replacement).status_code == 200
    before = stored_rows(h.business)
    assert put_config(h, replacement).status_code == 200
    assert stored_rows(h.business) == before


def test_missing_profile_is_not_created(config_http, replacement):
    before = stored_rows(config_http.business)
    response = put_config(config_http, replacement, identity=999999)
    assert response.status_code == 404, response.text
    assert stored_rows(config_http.business) == before


@pytest.mark.parametrize(
    "identity", ["0", "-1", "true", "invalid", "9223372036854775808"]
)
def test_invalid_profile_id_does_not_write(config_http, replacement, identity):
    before = stored_rows(config_http.business)
    response = put_config(config_http, replacement, identity=identity)
    assert response.status_code == 422, response.text
    assert stored_rows(config_http.business) == before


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
def test_invalid_config_does_not_write(config_http, config):
    before = stored_rows(config_http.business)
    response = put_config(config_http, config)
    assert response.status_code == 422, response.text
    assert stored_rows(config_http.business) == before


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
def test_body_accepts_only_config(config_http, replacement, extra):
    before = stored_rows(config_http.business)
    response = put_config(config_http, replacement, **{extra: "not allowed"})
    assert response.status_code == 422, response.text
    assert stored_rows(config_http.business) == before


def test_duplicate_yaml_keys_and_invalid_dag_do_not_write(config_http, replacement):
    h = config_http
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
def test_route_requires_login_but_not_super_admin(
    config_http, replacement, authenticated, caplog
):
    h = config_http
    caplog.set_level(logging.INFO, logger="start")
    if not authenticated:
        h.auth.resolve_user_from_request.side_effect = Unauthorized("login required")
    before = stored_rows(h.business)
    response = h.client.put(
        f"{BASE}/{h.business.profile.id}/config",
        json={"config": replacement},
        headers={"X-Staff-Id": "impersonated-admin", "X-User-Id": "other-user"},
    )
    h.auth.resolve_user_from_request.assert_awaited_once()
    assert response.status_code == (200 if authenticated else 401), response.text
    if not authenticated:
        assert stored_rows(h.business) == before
        assert not any(
            "product_profile.config.replaced" in entry.getMessage()
            for entry in caplog.records
        )
        return
    assert profile_row(h.business, h.business.profile.id)["config"] == replacement
    messages = [entry.getMessage() for entry in caplog.records]
    audit = next(m for m in messages if "product_profile.config.replaced" in m)
    assert f"profile_id={h.business.profile.id}" in audit
    assert "actor_id='config-editor'" in audit
    assert f"config_bytes={len(replacement.encode('utf-8'))}" in audit
    assert all("impersonated-admin" not in m and replacement not in m for m in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("entrypoint", ["service", "repository"])
async def test_library_and_repository_allow_non_admin_human(
    config_http, replacement, entrypoint
):
    h = config_http
    if entrypoint == "service":
        with actor_context_scope(CALLER):
            identity = await h.service.replace_config(
                h.business.profile.id, replacement
            )
        assert identity == h.business.profile.id
    else:
        h.injector.get(ProductProfileConfigRepository).replace_config(
            h.business.profile.id, replacement, CALLER
        )
    assert profile_row(h.business, h.business.profile.id)["config"] == replacement


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["system", "bot", "org"])
async def test_library_and_repository_require_human_actor(
    config_http, replacement, kind
):
    h = config_http
    actor = ActorContext(PrincipalRef(kind, "config-editor"), "library")
    before = stored_rows(h.business)
    with actor_context_scope(actor), pytest.raises(Forbidden):
        await h.service.replace_config(h.business.profile.id, replacement)
    with pytest.raises(Forbidden):
        h.injector.get(ProductProfileConfigRepository).replace_config(
            h.business.profile.id, replacement, actor
        )
    assert stored_rows(h.business) == before


@pytest.mark.asyncio
async def test_unbound_service_caller_is_denied(config_http, replacement):
    with pytest.raises(Forbidden, match="actor scope"):
        await config_http.service.replace_config(
            config_http.business.profile.id, replacement
        )


def test_admin_configuration_is_not_consulted(config_http, replacement, monkeypatch):
    def unexpected_admin_lookup():
        raise AssertionError("config replacement must not read the admin allowlist")

    monkeypatch.setattr(admin_scopes, "super_admin", unexpected_admin_lookup)
    response = put_config(config_http, replacement)
    assert response.status_code == 200, response.text
    assert (
        profile_row(config_http.business, config_http.business.profile.id)["config"]
        == replacement
    )


def test_validation_failure_is_logged_without_yaml(config_http, caplog):
    caplog.set_level(logging.INFO, logger="start")
    before = stored_rows(config_http.business)
    confidential = "private-config-payload-that-must-not-be-logged"
    response = put_config(config_http, f"schema: {confidential}")
    assert response.status_code == 422, response.text
    assert stored_rows(config_http.business) == before
    messages = [entry.getMessage() for entry in caplog.records]
    audit = next(m for m in messages if "product_profile.config.replace.failed" in m)
    assert "actor_id='config-editor'" in audit
    assert "error_type=ContextCollabValidationError" in audit
    assert all(confidential not in m for m in messages)


def test_repair_does_not_parse_old_config(config_http, replacement):
    h = config_http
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


def test_legacy_config_document_remains_supported(config_http, replacement):
    config = yaml.safe_load(replacement)
    config["schema"] = "product-profile/config@1"
    config["stages"] = yaml.safe_dump({"stages": config["stages"]})
    wire = yaml.safe_dump(config)
    response = put_config(config_http, wire)
    assert response.status_code == 200, response.text
    assert (
        profile_row(config_http.business, config_http.business.profile.id)["config"]
        == wire
    )


@pytest.mark.asyncio
async def test_commit_failure_rolls_back_and_propagates(config_http, replacement):
    h = config_http
    before = stored_rows(h.business)

    def fail_commit(_session):
        raise OperationalError("test commit", {}, RuntimeError("database unavailable"))

    event.listen(Session, "before_commit", fail_commit)
    try:
        with actor_context_scope(CALLER), pytest.raises(OperationalError):
            await h.service.replace_config(h.business.profile.id, replacement)
    finally:
        event.remove(Session, "before_commit", fail_commit)
    assert stored_rows(h.business) == before


def test_request_is_redacted_and_body_bounded(config_http):
    params = capture_call_params(
        signature(replace_profile_config),
        (),
        {
            "private_body": ProfileConfigReplace(config="confidential YAML"),
        },
    )
    assert params["private_body"] == REDACTED
    h = config_http
    before = stored_rows(h.business)
    response = h.client.put(
        f"{BASE}/{h.business.profile.id}/config",
        content=b"x" * (MAX_PRODUCT_BODY_BYTES + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert stored_rows(h.business) == before


def test_sql_has_only_id_filter_and_preserves_timestamp(config_http, replacement):
    h = config_http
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


def test_config_replacement_cannot_downgrade_dsl_engine(config_http, replacement):
    h = config_http
    with h.business.db.orm_session() as session:
        session.execute(
            TABLE.update()
            .where(TABLE.c.id == h.business.profile.id)
            .values(execution_engine="collaboration_dsl_v1", config="broken DSL config")
        )
    before = stored_rows(h.business)
    response = put_config(h, replacement)
    assert response.status_code == 422, response.text
    assert stored_rows(h.business) == before
