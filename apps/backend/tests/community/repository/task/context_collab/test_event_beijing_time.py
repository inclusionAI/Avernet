"""Real SQL bindings, defaults and L4 encoding keep Event GMT in Beijing time."""

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from sqlalchemy import text, update

from agentclaw.community.core.task.context_collab.l4_context_primitives.event_envelope import (
    EventRecord,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence import (
    event_time,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.models import (
    ContextCollabEventModel as Event,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.persistence.row_codec import (
    _event_row,
)


def raw_times(engine, event_id):
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT gmt_create, gmt_modified, occurred_at FROM ac_context_collab_event "
                "WHERE event_id = :id"
            ),
            {"id": event_id},
        ).one()
    return tuple(datetime.fromisoformat(value) for value in row)


@pytest.mark.parametrize("offset", [0, 8, -7])
def test_aware_event_gmt_converts_once_but_occurrence_is_unchanged(db, engine, offset):
    utc = datetime(2026, 11, 29, 23, 45, tzinfo=timezone.utc)
    stamp = utc.astimezone(timezone(timedelta(hours=offset)))
    with db.orm_session() as session:
        session.add(
            Event(
                collab_context_id="tz",
                event_id="aware",
                event_kind="message",
                occurred_at=utc,
                gmt_create=stamp,
                gmt_modified=stamp,
            )
        )
    created, modified, occurred = raw_times(engine, "aware")
    assert created == modified == datetime(2026, 11, 30, 7, 45)
    assert occurred == utc.replace(tzinfo=None)


def test_naive_event_gmt_is_already_beijing_wall_time(db, engine):
    local = datetime(2026, 11, 30, 7, 45)
    with db.orm_session() as session:
        session.add(
            Event(
                collab_context_id="tz",
                event_id="naive",
                event_kind="message",
                occurred_at=local,
                gmt_create=local,
                gmt_modified=local,
            )
        )
    assert raw_times(engine, "naive") == (local, local, local)


def test_event_defaults_and_core_updates_do_not_use_database_or_host_timezone(
    db, engine, monkeypatch
):
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2026, 11, 30, 7, 45, tzinfo=event_time.BEIJING)
    monkeypatch.setattr(event_time, "datetime", clock)
    with db.orm_session() as session:
        session.add(
            Event(
                collab_context_id="tz",
                event_id="default",
                event_kind="message",
                occurred_at=datetime(2026, 11, 29, 23, 45),
            )
        )
    assert raw_times(engine, "default")[:2] == (datetime(2026, 11, 30, 7, 45),) * 2
    clock.now.assert_called_with(event_time.BEIJING)
    clock.now.return_value = datetime(2026, 11, 30, 8, 0, tzinfo=event_time.BEIJING)
    with db.orm_session() as session:
        session.execute(
            update(Event).where(Event.event_id == "default").values(payload="{}")
        )
    assert raw_times(engine, "default")[:2] == (
        datetime(2026, 11, 30, 7, 45),
        datetime(2026, 11, 30, 8, 0),
    )


def test_l4_event_codec_uses_same_beijing_binding(db, engine):
    stamp = datetime(2026, 11, 29, 23, 45, tzinfo=timezone.utc)
    event = EventRecord(
        "tz",
        "l4",
        None,
        "message.created",
        "Message",
        PrincipalRef("human", "creator"),
        "private",
        {},
        1,
        stamp,
    )
    with db.orm_session() as session:
        session.add(_event_row(event, now=stamp))
    assert raw_times(engine, "l4") == (
        datetime(2026, 11, 30, 7, 45),
        datetime(2026, 11, 30, 7, 45),
        datetime(2026, 11, 29, 23, 45),
    )
