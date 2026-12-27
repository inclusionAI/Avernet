"""Local contract checks for scoped evidence, asset snapshots and reviewed draft delivery."""

import hashlib
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.bot_genome.models import RefMover, RevisionStatus
from agentclaw.community.core.bot_message_feedback.models import AcBotMessageFeedback
from agentclaw.community.core.content_store.tree import canonical_tree_bytes
from agentclaw.community.core.evolution_runs.control.delivery import save_draft
from agentclaw.community.core.evolution_runs.control.protocols import Rejected
from agentclaw.community.core.evolution_runs.experience_exporter import (
    genome_text_files,
)
from agentclaw.community.core.repository.implementations.bot_message_feedback import (
    repo,
)


def test_scope_and_order_of_feedback(monkeypatch):
    engine = create_engine("sqlite://")
    AcBotMessageFeedback.__table__.create(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(repo, "get_current_env", lambda: "dev")
    with sessions.begin() as session:
        for i, (env, user, bot, age) in enumerate(
            [
                ("dev", "me", "target", 3),
                ("dev", "me", "target", 2),
                ("pre", "me", "target", 1),
                ("dev", "other", "target", 1),
                ("dev", "me", "target", 10),
                ("dev", "me", "other", 1),
                ("dev", "me", "target:me", 1),
                ("dev", "me", "target:other", 1),
                ("dev", "other", "target:me", 1),
                ("pre", "me", "target:me", 1),
                ("dev", "me", "target:me", 10),
                ("dev", "me", "target:me-too", 1),
                ("dev", "me", "target:former", 0),
                ("dev", "former", "target:former", 0),
            ],
            1,
        ):
            session.add(
                AcBotMessageFeedback(
                    id=i,
                    env=env,
                    user_id=user,
                    bot_id=bot,
                    message_id=str(i),
                    message_content="answer",
                    user_message_id="q",
                    user_message_content="question",
                    feedback_type="like",
                    gmt_modified=datetime.now() - timedelta(days=age),
                )
            )
    reader = repo.BotMessageFeedbackRepository(NS(orm_session=sessions))
    opts = dict(bot_id="target", user_id="me", days=7)
    assert [r.id for r in reader.recent_for_user(**opts, limit=20)] == [7, 2, 1]
    assert [r.id for r in reader.recent_for_user(**opts, limit=2)] == [7, 2]
    assert [r.id for r in reader.recent_for_user(**opts, limit=1)] == [7]
    moved = reader.recent_for_user(**opts, entity_id="former", limit=20)
    assert [r.id for r in moved] == [13, 7, 2, 1]
    assert [r.id for r in reader.recent_for_user(**opts, entity_id="former", limit=2)] == [13, 7]


def test_text_snapshot_provenance_and_member_names():
    blobs = {}

    def put(data):
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        blobs[digest] = data
        return digest

    tree = put(
        canonical_tree_bytes([("SKILL.md", b"test"), ("asset.bin", b"\x00\xff")])
    )
    spec = NS(
        persona=[NS(type="SOUL.md", digest=put(b"soul"))],
        skills=[
            NS(origin="local", name="demo", digest=tree),
            NS(origin="center", name="external"),
        ],
        resources=[
            NS(path="data/kb/", digest=tree),
            NS(path="data/two words.md", digest=put(b"two")),
        ],
    )
    assert genome_text_files(spec, blobs.__getitem__) == {
        "persona/SOUL.md": b"soul",
        "skills/demo/SKILL.md": b"test",
        "resources/data/kb/SKILL.md": b"test",
        "resources/data/two%20words.md": b"two",
    }
    blobs[tree] += b"x"
    with pytest.raises(ValueError, match="digest"):
        genome_text_files(spec, blobs.__getitem__)


def test_draft_only_cas_and_replay():
    registry = Mock()
    bot = object()
    state = NS(active_base="parent", draft_base="parent", revision_ref="parent")
    child = NS(id="child", parent="parent", status=RevisionStatus.CANDIDATE)
    review = {"reason": "reviewed", "operator": "owner"}
    active = NS(name="active", revision="parent")
    registry.list_refs.return_value = [active, NS(name="draft", revision="parent")]
    assert save_draft(registry, bot, child, state, review)["status"] == "draft"
    args, kwargs = registry.move_ref.call_args
    assert args[1].name == "draft" and args[1].expected_revision == "parent"
    assert args[1].revision == "child" and kwargs["mover"] == RefMover.OWNER
    registry.list_refs.return_value = [active, NS(name="draft", revision="child")]
    save_draft(registry, bot, child, state, review)
    registry.list_refs.return_value = [active, NS(name="draft", revision="manual-edit")]
    with pytest.raises(Rejected):
        save_draft(registry, bot, child, state, review)
    registry.list_refs.return_value = [active, NS(name="draft", revision="child")]
    active.revision = "new-release"
    with pytest.raises(Rejected):
        save_draft(registry, bot, child, state, review)
    registry.move_ref.assert_called_once()
