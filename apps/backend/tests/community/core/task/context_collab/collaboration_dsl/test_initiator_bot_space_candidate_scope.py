"""Initiator Bot Space candidate resolution stays explicit and fail-closed."""

import pytest

from agentclaw.community.core.task.context_collab.collaboration import CandidateScope
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.candidate_scope import (
    INITIATOR_BOT_SPACE_CANDIDATE_HOOK,
    InitiatorBotSpaceCandidateScopeHook,
)


@pytest.fixture
def repository():
    class Repository:
        def __init__(self):
            self.calls = []

        def get_by_id_and_entity(self, bot_id, entity_id):
            self.calls.append(("get", bot_id, entity_id))
            return {
                "id": 99,
                "bot_id": bot_id,
                "entity_id": entity_id,
                "status": "ACTIVE",
                "space_id": 42,
            }

        def list_by_conditions(self, **kwargs):
            self.calls.append(("list", kwargs))
            return 2, [
                {"id": 1, "bot_id": "bot-a", "entity_id": "entity-a"},
                {"id": 2, "bot_id": "bot-b", "entity_id": "entity-b"},
            ]

    return Repository()


def resolve(repository, reference="bot-a:entity-a"):
    return InitiatorBotSpaceCandidateScopeHook(repository).resolve(
        reference, initiator_type="system", initiator_id="product-runtime-ingress"
    )


def test_space_owned_initiator_receives_complete_space_candidate_uuids(repository):
    scope = resolve(repository)

    assert scope == CandidateScope(
        "allowlist", ("bot-a:entity-a", "bot-b:entity-b")
    )
    assert repository.calls == [
        ("get", "bot-a", "entity-a"),
        (
            "list",
            {
                "space_id": "42",
                "status": "ACTIVE",
                "page": 1,
                "page_size": 200,
            },
        ),
    ]


def test_initiator_without_a_space_resolves_public_discovery(repository):
    repository.get_by_id_and_entity = lambda bot_id, entity_id: {
        "id": 99,
        "bot_id": bot_id,
        "entity_id": entity_id,
        "status": "ACTIVE",
        "space_id": None,
    }
    scope = resolve(repository)

    assert scope == CandidateScope("public")
    assert repository.calls == []


@pytest.mark.parametrize("bot", [None, {"status": "PENDING", "space_id": 42}])
def test_unavailable_or_inactive_initiator_fails_closed(repository, bot):
    repository.get_by_id_and_entity = lambda *_args, **_kwargs: bot
    with pytest.raises(Invalid, match="active initiator Bot"):
        resolve(repository)


@pytest.mark.parametrize(
    "reference",
    ["", "bot-without-entity", ":entity", "bot:", ":", "x" * 257],
)
def test_invalid_initiator_uuid_is_rejected(repository, reference):
    with pytest.raises(Invalid, match="initiator Bot UUID"):
        resolve(repository, reference)
    assert repository.calls == []


def test_incomplete_space_listing_fails_closed(repository):
    def get(*_args, **_kwargs):
        return {
            "id": 99,
            "bot_id": "bot-a",
            "entity_id": "entity-a",
            "status": "ACTIVE",
            "space_id": 42,
        }

    def rows(**_kwargs):
        return 2, []

    repository.get_by_id_and_entity = get
    repository.list_by_conditions = rows
    with pytest.raises(Invalid, match="incomplete initiator Space"):
        resolve(repository)


def test_duplicate_database_rows_in_space_listing_fail_closed(repository):
    def get(*_args, **_kwargs):
        return {
            "id": 99,
            "bot_id": "bot-a",
            "entity_id": "entity-a",
            "status": "ACTIVE",
            "space_id": 42,
        }

    def rows(**kwargs):
        if kwargs["page"] == 1:
            return 2, [{"id": 1, "bot_id": "bot-a", "entity_id": "entity-a"}]
        return 2, [{"id": 1, "bot_id": "bot-a", "entity_id": "entity-a"}]

    repository.get_by_id_and_entity = get
    repository.list_by_conditions = rows
    with pytest.raises(Invalid, match="unstable initiator Space"):
        resolve(repository)


def test_space_hook_name_is_stable(repository):
    assert INITIATOR_BOT_SPACE_CANDIDATE_HOOK == "initiator_bot_space_candidates"
