"""Bot-reference provenance: which Bot each bot-referenced entry came from.

A bot reference has no definition, so its provenance cannot ride
``ac_agent_swarm_run_agent_ref`` — that record's identity columns are NOT NULL
and the migration policy refuses relaxing them. It gets its own table, keyed the
same way (one row per catalog entry of one run).

These cases pin the round trip and the lifecycle rule it shares with its
sibling: a replay converges rather than colliding, and a delete is a soft one.
"""

from __future__ import annotations

import dataclasses
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.agentswarm.domain.models import (
    RunAgentBotRef,
    RunId,
    TenantId,
)
from agentclaw.community.core.agentswarm.repository.run_agent_ref import (
    bot_model as bm,
)
from agentclaw.community.core.agentswarm.repository.run_agent_ref.impl import (
    RunAgentRefRepository,
)

TENANT = TenantId("teamclaw")
RUN = RunId("run_1")


class _TestDB:
    """Minimal DatabasePlugin stand-in over an in-memory SQLite engine."""

    def __init__(self, engine) -> None:
        self._session = sessionmaker(bind=engine)

    @contextmanager
    def orm_session(self):
        session = self._session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def close(self) -> None:
        self._session.close()


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    from agentclaw.community.core.base import Base

    Base.metadata.create_all(
        engine, tables=[bm.AcAgentSwarmRunAgentBotRefModel.__table__]
    )
    yield _TestDB(engine)
    engine.dispose()


@pytest.fixture()
def repo(db):
    return RunAgentRefRepository(db)


def _ref(name: str, bot_id: str = "bot_1", owner: str = "u1") -> RunAgentBotRef:
    return RunAgentBotRef(
        run_id=RUN,
        tenant=TENANT,
        catalog_name=name,
        source_bot_id=bot_id,
        source_owner_id=owner,
    )


def test_a_written_reference_reads_back_with_its_source_bot(repo):
    repo.replace_bots_for_run(RUN, TENANT, [_ref("executor")])

    found = repo.get_bots_for_run(RUN, TENANT)
    assert set(found) == {"executor"}
    row = found["executor"]
    assert row.source_bot_id == "bot_1"
    assert row.source_owner_id == "u1"
    assert row.catalog_name == "executor"
    assert row.run_id == RUN


def test_several_entries_keep_their_own_source(repo):
    repo.replace_bots_for_run(
        RUN,
        TENANT,
        [_ref("a", bot_id="bot_a"), _ref("b", bot_id="bot_b")],
    )
    found = repo.get_bots_for_run(RUN, TENANT)
    assert {k: v.source_bot_id for k, v in found.items()} == {
        "a": "bot_a",
        "b": "bot_b",
    }


def test_a_replay_converges_instead_of_colliding(repo):
    """A re-executed submit replaces its rows, the same rule the sibling record
    follows — the unique key would otherwise refuse the second write."""
    repo.replace_bots_for_run(RUN, TENANT, [_ref("a", bot_id="bot_a")])
    repo.replace_bots_for_run(RUN, TENANT, [_ref("a", bot_id="bot_a")])
    assert set(repo.get_bots_for_run(RUN, TENANT)) == {"a"}


def test_an_empty_write_clears_the_run(repo):
    repo.replace_bots_for_run(RUN, TENANT, [_ref("a")])
    repo.replace_bots_for_run(RUN, TENANT, [])
    assert repo.get_bots_for_run(RUN, TENANT) == {}


def test_another_tenant_is_not_visible(repo):
    repo.replace_bots_for_run(RUN, TENANT, [_ref("a")])
    assert repo.get_bots_for_run(RUN, TenantId("other")) == {}


def test_a_deleted_entry_is_not_reported(repo, db):
    repo.replace_bots_for_run(RUN, TENANT, [_ref("a")])
    with db.orm_session() as session:
        row = session.query(bm.AcAgentSwarmRunAgentBotRefModel).first()
        row.is_deleted = True
    assert repo.get_bots_for_run(RUN, TENANT) == {}

def test_the_row_is_keyed_by_the_run_the_call_is_for(repo):
    # The adapter cannot know the run id (it is minted in the service), so a
    # reference may arrive carrying the empty placeholder. Writing that
    # verbatim put every run's rows on uk_run_catalog_bot's empty run_id, and
    # the second run collided with 1062 — the live simulator caught it.
    unstamped = dataclasses.replace(_ref("executor"), run_id=RunId(""))
    repo.replace_bots_for_run(RUN, TENANT, [unstamped])

    found = repo.get_bots_for_run(RUN, TENANT)
    assert set(found) == {"executor"}
    assert found["executor"].run_id == RUN
    # And nothing landed on the empty key.
    assert repo.get_bots_for_run(RunId(""), TENANT) == {}
