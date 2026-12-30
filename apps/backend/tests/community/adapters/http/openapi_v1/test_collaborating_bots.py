"""Contract tests for ``GET /openapi/v1/bots/collaborations``."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi_injector import attach_injector
from injector import Injector, Module

from agentclaw.community.adapters.http.openapi_v1.collaborating_bots import router
from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.adapters.http.openapi_v1.admission import ActingCaller
from agentclaw.community.adapters.http.openapi_v1.principal import require_acting_caller
from agentclaw.community.api.bot_service import BotServiceProtocol
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.api.collaborator_service import (
    CollaboratorServiceProtocol,
    PermissionLevel,
)
from agentclaw.community.core.bot_collaborator.models import CollaboratorRecord
from agentclaw.community.core.bot_inventory.protocols import (
    BotInventoryTemplatePort,
    BusinessSpaceContextProtocol,
)
from agentclaw.community.core.bot_inventory.types import BusinessSpaceRef
from tests.community.adapters.http.openapi_v1.conftest import user_scoped_client


def _relation(*, bot_id: str = "shared-1", owner_id: str = "owner-1"):
    return CollaboratorRecord(
        id=17,
        bot_pk=92 if owner_id == "owner-2" else 91,
        bot_id=bot_id,
        owner_id=owner_id,
        user_id="collab-1",
        user_name="Collaborator",
        role="admin",
        operator_id=owner_id,
        env="pre",
        gmt_create=datetime(2026, 9, 1, 10, 30),
        gmt_modified=datetime(2026, 9, 1, 10, 30),
    )


def _live_row(bot_pk: int, *, bot_id: str = "shared-1", owner_id: str = "owner-1"):
    return {
        "id": bot_pk,
        "bot_id": bot_id,
        "bot_name": "Shared Bot",
        "bot_desc": "Works together",
        "entity_id": "team-entity-8",
        "owner_id": owner_id,
        "active_engine": "teclaw",
        "bot_type": "personal",
        "status": "ACTIVE",
        "template_type": "applicationCoding",
        "space_id": "18",
    }


def _standing(bots, collaborators, rows, levels):
    """Wire the pre-pagination standing recheck of the listing route."""
    bots.get_live_bots_by_pks.return_value = rows
    collaborators.get_operable_permission_levels.return_value = levels


def _client(*, bots, collaborators, caller=None, template_port=None, space_context=None):
    if template_port is None:
        template_port = MagicMock()
        template_port.list_template_configs_by_bot_ids.return_value = {}
    if space_context is None:
        space_context = MagicMock()
        space_context.bot_space.return_value = None

    legacy_result = bots.list_bots_by_owner_bot_pairs.return_value
    bots.page_live_bots_by_pks.return_value = (legacy_result["total"], legacy_result["items"])

    class _M(Module):
        def configure(self, binder):
            binder.bind(BotServiceProtocol, to=bots)
            binder.bind(BotRepository, to=bots)
            binder.bind(CollaboratorServiceProtocol, to=collaborators)
            binder.bind(BotInventoryTemplatePort, to=template_port)
            binder.bind(BusinessSpaceContextProtocol, to=space_context)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_principal] = lambda: {"user_id": "collab-1"}
    if caller is not None:
        app.dependency_overrides[require_acting_caller] = lambda: caller
    attach_injector(app, Injector([_M()]))
    return user_scoped_client(app, "collab-1")


@pytest.mark.parametrize("call_type", ["owner", "caller", None])
def test_lists_only_collaborations_and_keeps_entity_and_owner_separate(call_type):
    bots = MagicMock()
    bots.list_bots_by_owner_bot_pairs.return_value = {
        "total": 1,
        "items": [
            {
                "id": 91,
                "bot_id": "shared-1",
                "bot_name": "Shared Bot",
                "bot_desc": "Works together",
                "entity_id": "team-entity-8",
                "owner_id": "owner-1",
                "owner_name": "Current Owner",
                "active_engine": "teclaw",
                "bot_type": "personal",
                "call_type": call_type,
                "status": "ACTIVE",
                "template_type": "applicationCoding",
                "space_id": "18",
            }
        ],
    }
    collaborators = MagicMock()
    collaborators.list_user_collaborations.return_value = [_relation()]
    _standing(
        bots,
        collaborators,
        rows=[_live_row(91)],
        levels={91: PermissionLevel.ADMIN},
    )
    template_port = MagicMock()
    template_port.list_template_configs_by_bot_ids.return_value = {
        "shared-1": {"token": "test-token"}
    }
    space_context = MagicMock()
    space_context.bot_space.return_value = BusinessSpaceRef(
        space_id="18", name="Product", kind="team"
    )

    response = _client(
        bots=bots,
        collaborators=collaborators,
        template_port=template_port,
        space_context=space_context,
    ).get(
        "/openapi/v1/bots/collaborations", params={"page": 2, "page_size": 7}
    )

    assert response.status_code == 200, response.json()
    data = response.json()["data"]
    assert data["total"] == 1
    assert data["items"] == [
        {
            "bcn_bot_id": "shared-1:team-entity-8",
            "avatar_url": None,
            "bot_id": "shared-1",
            "bot_name": "Shared Bot",
            "bot_desc": "Works together",
            "entity_id": "team-entity-8",
            "owner_id": "owner-1",
            "owner_name": "Current Owner",
            "engine": "teclaw",
            "cluster_name": "ANDC",
            "bot_type": "personal",
            "call_type": call_type,
            "status": "ACTIVE",
            "template_type": "applicationCoding",
            "template_config": {"token": "test-token"},
            "space": {"space_id": "18", "name": "Product", "kind": "team"},
            "collaboration": {
                "id": 17,
                "role": "admin",
                "joined_at": "2026-09-01T10:30:00",
            },
        }
    ]
    assert "owner_entity_id" not in data["items"][0]
    template_port.list_template_configs_by_bot_ids.assert_called_once_with(["shared-1"])
    space_context.bot_space.assert_called_once_with(
        bot=bots.list_bots_by_owner_bot_pairs.return_value["items"][0],
        owner_id="owner-1",
        current_space=None,
    )
    collaborators.list_user_collaborations.assert_called_once_with("collab-1")
    collaborators.get_operable_permission_levels.assert_called_once_with(
        bots=[_live_row(91)], user_id="collab-1"
    )
    bots.page_live_bots_by_pks.assert_called_once_with(
        bot_pks=[91], exclude_owner_id="collab-1", entity_pairs=None, page=2, page_size=7, stage="draft"
    )


def test_empty_collaborations_do_not_query_bots():
    bots = MagicMock()
    collaborators = MagicMock()
    collaborators.list_user_collaborations.return_value = []

    response = _client(bots=bots, collaborators=collaborators).get(
        "/openapi/v1/bots/collaborations"
    )

    assert response.status_code == 200, response.json()
    assert response.json()["data"] == {"total": 0, "items": []}
    bots.page_live_bots_by_pks.assert_not_called()


def test_application_filter_uses_exact_bot_and_owner_pair():
    bots = MagicMock()
    bots.list_bots_by_owner_bot_pairs.return_value = {"total": 0, "items": []}
    collaborators = MagicMock()
    collaborators.list_user_collaborations.return_value = [
        _relation(bot_id="default", owner_id="owner-1"),
        _relation(bot_id="default", owner_id="owner-2"),
    ]
    _standing(
        bots,
        collaborators,
        rows=[_live_row(91, bot_id="default"), _live_row(92, bot_id="default", owner_id="owner-2")],
        levels={91: PermissionLevel.ADMIN, 92: PermissionLevel.ADMIN},
    )
    grants = MagicMock()
    grants.list_for_app.return_value = [
        MagicMock(bot_id="default", owner_id="owner-2")
    ]
    caller = ActingCaller(user_id="collab-1", app_id=42, grants=grants)

    response = _client(
        bots=bots, collaborators=collaborators, caller=caller
    ).get("/openapi/v1/bots/collaborations")

    assert response.status_code == 200, response.json()
    bots.page_live_bots_by_pks.assert_called_once_with(
        bot_pks=[91, 92], exclude_owner_id="collab-1", entity_pairs=[("default", "owner-2")], page=1, page_size=20, stage="draft"
    )


def test_lapsed_team_space_standing_is_filtered_before_pagination():
    """A collaborator row on a Team Space the user left never reaches the page.

    The single-Bot admission path masks such a Bot behind a 404, so listing
    it as a live collaboration only offers a row that cannot be opened.
    """
    bots = MagicMock()
    bots.list_bots_by_owner_bot_pairs.return_value = {
        "total": 1,
        "items": [_live_row(91)],
    }
    collaborators = MagicMock()
    collaborators.list_user_collaborations.return_value = [
        _relation(),
        _relation(bot_id="shared-2", owner_id="owner-2"),
    ]
    _standing(
        bots,
        collaborators,
        rows=[_live_row(91), _live_row(92, bot_id="shared-2", owner_id="owner-2")],
        levels={91: PermissionLevel.ADMIN, 92: PermissionLevel.NONE},
    )

    response = _client(bots=bots, collaborators=collaborators).get(
        "/openapi/v1/bots/collaborations"
    )

    assert response.status_code == 200, response.json()
    bots.page_live_bots_by_pks.assert_called_once_with(
        bot_pks=[91], exclude_owner_id="collab-1", entity_pairs=None, page=1, page_size=20, stage="draft"
    )
    assert response.json()["data"]["total"] == 1


def test_all_lapsed_standing_skips_paging_entirely():
    bots = MagicMock()
    collaborators = MagicMock()
    collaborators.list_user_collaborations.return_value = [_relation()]
    _standing(
        bots,
        collaborators,
        rows=[_live_row(91)],
        levels={91: PermissionLevel.NONE},
    )

    response = _client(bots=bots, collaborators=collaborators).get(
        "/openapi/v1/bots/collaborations"
    )

    assert response.status_code == 200, response.json()
    assert response.json()["data"] == {"total": 0, "items": []}
    bots.page_live_bots_by_pks.assert_not_called()


def test_dead_relation_target_is_dropped_like_lapsed_standing():
    """A relation whose Bot is no longer live resolves to no level at all."""
    bots = MagicMock()
    collaborators = MagicMock()
    collaborators.list_user_collaborations.return_value = [_relation()]
    _standing(bots, collaborators, rows=[], levels={})

    response = _client(bots=bots, collaborators=collaborators).get(
        "/openapi/v1/bots/collaborations"
    )

    assert response.status_code == 200, response.json()
    assert response.json()["data"] == {"total": 0, "items": []}
    bots.page_live_bots_by_pks.assert_not_called()
