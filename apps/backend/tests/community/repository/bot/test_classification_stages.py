"""Three-way stage resolution for classification surfaces (online > verify > draft)."""

import pytest
from sqlalchemy.orm import Query

from agentclaw.community.core.repository.implementations.bot.stage_catalog import (
    resolve_classification_stages,
)
from agentclaw.community.core.service_bot.repository.models import BotPublishModel
from tests.community.repository.bot.test_stage_catalog import bot, catalog, publish


def _stages(catalog, sources):
    """Resolve the created Bots in one bounded batch, keyed by fixture name."""
    repo, db = catalog
    with db.orm_session() as session:
        resolved = resolve_classification_stages(session, [s["id"] for s in sources])
    return {s["bot_id"]: resolved.get(s["id"]) for s in sources}


def test_no_publication_is_draft(catalog):
    source = bot(catalog[0], "bare-service")
    assert _stages(catalog, [source]) == {"bare-service": "draft"}


def test_draft_status_publish_only_is_draft(catalog):
    repo, db = catalog
    source = bot(repo, "draft-push")
    publish(db, source, status="draft")
    assert _stages(catalog, [source]) == {"draft-push": "draft"}


def test_success_without_online_binding_is_draft(catalog):
    repo, db = catalog
    source = bot(repo, "unbound-success")
    publish(db, source, bindings={})
    assert _stages(catalog, [source]) == {"unbound-success": "draft"}


def test_online_success_is_online(catalog):
    repo, db = catalog
    source = bot(repo, "online-service")
    publish(db, source, bindings={"online": 71})
    assert _stages(catalog, [source]) == {"online-service": "online"}


def test_validating_with_verify_binding_is_verify(catalog):
    repo, db = catalog
    source = bot(repo, "verifying-service")
    publish(db, source, status="validating", bindings={"verify": 72})
    assert _stages(catalog, [source]) == {"verifying-service": "verify"}


def test_unbound_validating_is_draft(catalog):
    repo, db = catalog
    source = bot(repo, "unbound-validating")
    publish(db, source, status="validating", bindings={})
    assert _stages(catalog, [source]) == {"unbound-validating": "draft"}


def test_concurrent_online_and_validating_resolves_online(catalog):
    repo, db = catalog
    source = bot(repo, "promoting-service")
    publish(db, source, bindings={"online": 71})
    publish(db, source, status="validating", version=2, bindings={"verify": 72})
    assert _stages(catalog, [source]) == {"promoting-service": "online"}


def test_malformed_success_binding_stays_draft_and_isolates_other_bots(catalog):
    repo, db = catalog
    good = bot(repo, "good-service")
    bad = bot(repo, "bad-service")
    publish(db, good, bindings={"online": 71})
    publish(db, bad, bindings={"online": 72})
    with db.orm_session() as session:
        session.query(BotPublishModel).filter(
            BotPublishModel.source_bot_pk == bad["id"],
        ).update({BotPublishModel.ext: '{"binding":{"online":{"}}'})
    assert _stages(catalog, [good, bad]) == {
        "good-service": "online", "bad-service": "draft",
    }


@pytest.mark.parametrize("binding_status,expected", [
    ("ACTIVE", "verify"), ("RELEASED", "draft"), (None, "draft"),
])
def test_retained_verify_follows_active_device_binding(catalog, binding_status, expected):
    repo, db = catalog
    from agentclaw.community.core.devices.repository.models import EntityDeviceBinding
    from agentclaw.community.utils.env_utils import get_current_env

    source = bot(repo, "retained-verify")
    publish(db, source, bindings={"verify": 72})
    if binding_status is not None:
        with db.orm_session() as session:
            session.add(EntityDeviceBinding(
                id=72, entity_id="owner", entity_type="staff", device_id="verify-device",
                device_provider="arca", env=get_current_env(), status=binding_status,
                applied_by="owner",
            ))
    assert _stages(catalog, [source]) == {"retained-verify": expected}


def test_unbound_validating_blocks_retained_verify(catalog):
    repo, db = catalog
    from agentclaw.community.core.devices.repository.models import EntityDeviceBinding
    from agentclaw.community.utils.env_utils import get_current_env

    source = bot(repo, "superseded-retained")
    publish(db, source, bindings={"verify": 72})
    publish(db, source, status="validating", version=2)
    with db.orm_session() as session:
        session.add(EntityDeviceBinding(
            id=72, entity_id="owner", entity_type="staff", device_id="verify-device",
            device_provider="arca", env=get_current_env(), status="ACTIVE",
            applied_by="owner",
        ))
    # A validating record — even unbound — is the newest pre-prod release and
    # must outrank the retained SUCCESS verify binding behind it.
    assert _stages(catalog, [source]) == {"superseded-retained": "draft"}


def test_empty_and_falsy_pks_resolve_to_empty(catalog):
    repo, db = catalog
    with db.orm_session() as session:
        assert resolve_classification_stages(session, []) == {}
        assert resolve_classification_stages(session, [0, None]) == {}


def test_batch_covers_mixed_stages_in_bounded_queries(catalog, monkeypatch):
    repo, db = catalog
    online = bot(repo, "online-service")
    verifying = bot(repo, "verifying-service")
    draft = bot(repo, "bare-service")
    duplicate = bot(repo, "online-service", owner="other")
    publish(db, online, bindings={"online": 71})
    publish(db, verifying, status="validating", bindings={"verify": 72})

    calls = {"all": 0}
    original = Query.all

    def traced_all(query):
        calls["all"] += 1
        return original(query)

    monkeypatch.setattr(Query, "all", traced_all)
    # Duplicate pk input collapse into one resolution; the same bot id under
    # another owner is a distinct Bot row and must not borrow a publication.
    with db.orm_session() as session:
        resolved = resolve_classification_stages(
            session, [online["id"], verifying["id"], draft["id"], online["id"], duplicate["id"]],
        )
    assert resolved[online["id"]] == "online"
    assert resolved[verifying["id"]] == "verify"
    assert resolved[draft["id"]] == "draft"
    assert resolved[duplicate["id"]] == "draft"
    # Two stage probes (SUCCESS + VALIDATING) plus at most one ACTIVE check.
    assert calls["all"] <= 3


def test_batch_addresses_resolve_pairs_unique_and_ambiguity(catalog):
    repo, db = catalog
    online = bot(repo, "addr-online", owner="a")
    other_owner = bot(repo, "shared", owner="a")
    bot(repo, "shared", owner="b")
    with db.orm_session() as session:
        rows = repo.list_bots_by_classification_addresses([
            ("addr-online", "a"),
            ("shared", None),
            ("missing", None),
        ])
    assert [(row["bot_id"], row["entity_id"], row["stage"]) for row in rows] == [
        ("addr-online", "a", "draft"),
    ]
    publish(db, online, bindings={"online": 71})
    with db.orm_session() as session:
        rows = repo.list_bots_by_classification_addresses([
            # duplicate pair entries collapse; stage resolves for the batch hit
            ("addr-online", "a"),
            ("addr-online", "a"),
        ])
    assert [row["stage"] for row in rows] == ["online"]
    # An entity pair names the same bot id the bare form cannot: ambiguity
    # fails closed per bot id, never borrowing the entity-addressable row.
    with db.orm_session() as session:
        rows = repo.list_bots_by_classification_addresses([
            ("shared", "b"),
            ("shared", None),
            ("shared", "a"),
        ])
    assert {row["entity_id"] for row in rows} == {"b", "a"}
    # An unbound unique bot echoes null stage; a bare pair never echoes an
    # entity id it was not given.
    personal = bot(repo, "personal", kind="personal", binding=None)
    with db.orm_session() as session:
        rows = repo.list_bots_by_classification_addresses([(personal["bot_id"], None)])
    assert rows == [{"bot_id": "personal", "entity_id": None, "bot_type": "personal", "stage": None}]
