from contextlib import contextmanager
from datetime import datetime
import json
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import InterfaceError
from sqlalchemy.orm import sessionmaker

from agentclaw.community.core.bot_chat.models import AcOtelLogObservation, AcOtelLogTrace, AwLangfuseTrace
from agentclaw.community.core.repository.implementations.chat.db import BotChatDbRepository
from agentclaw.community.core.repository.implementations.chat.db import _decimal_for_column_or_none
from agentclaw.community.plugin_api.models import Base


class _Db:
    def __init__(self):
        self._engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(self._engine)
        self._factory = sessionmaker(bind=self._engine, autoflush=False)

    @contextmanager
    def orm_session(self):
        session = self._factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


@pytest.mark.parametrize(
    "name",
    [None, "", "a" * 255, "中" * 256, "😀" * 257, "tool " + "x" * 265],
    ids=["missing", "empty", "below-limit", "at-limit", "emoji-over-limit", "long-tool"],
)
def test_otel_upserts_limit_only_long_names(name):
    db = _Db()
    repo = BotChatDbRepository(db)
    metadata = {"attributes": {"detail": "x" * 300}}

    for current in (name, "新" * 270, "short"):
        span = {"trace_id": "trace-name", "name": current, "metadata": metadata}
        repo.upsert_ocb_observation({**span, "observation_id": "obs-name"})
        repo.upsert_ocb_trace(span)

        with db.orm_session() as session:
            observation = session.query(AcOtelLogObservation).one()
            trace = session.query(AcOtelLogTrace).one()
            assert observation.name == (current or "")[:256]
            assert trace.name == (current or "bot_chat")[:256]
            assert json.loads(observation.metadata_json) == metadata
            assert json.loads(trace.metadata_json) == metadata


def test_ocb_trace_usage_falls_back_to_observation_usage():
    db = _Db()
    repo = BotChatDbRepository(db)

    repo.upsert_ocb_observation(
        {
            "observation_id": "llm-1",
            "trace_id": "trace-usage",
            "type": "LLM",
            "usage": {
                "input_tokens": 100,
                "output_tokens": 20,
                "total_tokens": 120,
            },
            "total_cost": "0.0003",
        }
    )
    repo.upsert_ocb_trace(
        {
            "trace_id": "trace-usage",
            "user_id": "197444",
            "bot_id": "default",
            "usage": {},
            "total_cost": None,
        }
    )

    with db.orm_session() as session:
        row = session.query(AcOtelLogTrace).filter(AcOtelLogTrace.trace_id == "trace-usage").one()
        assert row.usage_input_tokens == 100
        assert row.usage_output_tokens == 20
        assert row.usage_total_tokens == 120
        assert float(row.total_cost) == 0.0003


def test_ocb_trace_usage_is_populated_when_trace_is_written_after_observations():
    db = _Db()
    repo = BotChatDbRepository(db)

    repo.upsert_ocb_observation(
        {
            "observation_id": "llm-written",
            "trace_id": "trace-written-usage",
            "type": "LLM",
            "model": "Kimi-K2.5",
            "usage": {
                "input_tokens": 10000,
                "output_tokens": 2000,
                "total_tokens": 12000,
            },
            "total_cost": 0.06,
        }
    )
    repo.upsert_ocb_trace(
        {
            "trace_id": "trace-written-usage",
            "user_id": "197444",
            "bot_id": "default",
            "usage": {},
            "total_cost": None,
        }
    )

    with db.orm_session() as session:
        db_row = session.query(AcOtelLogTrace).filter(AcOtelLogTrace.trace_id == "trace-written-usage").one()
        assert db_row.usage_input_tokens == 10000
        assert db_row.usage_output_tokens == 2000
        assert db_row.usage_total_tokens == 12000
        assert float(db_row.total_cost) == 0.06


def test_ocb_trace_empty_usage_overwrites_zero_with_observation_usage():
    db = _Db()
    repo = BotChatDbRepository(db)

    repo.upsert_ocb_trace(
        {
            "trace_id": "trace-zero",
            "user_id": "197444",
            "bot_id": "default",
            "usage": {
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
            },
            "total_cost": 0,
        }
    )
    repo.upsert_ocb_observation(
        {
            "observation_id": "llm-zero",
            "trace_id": "trace-zero",
            "type": "LLM",
            "usage": {
                "input_tokens": 132487,
                "output_tokens": 826,
                "total_tokens": 133313,
            },
            "total_cost": 0.0092551,
        }
    )
    repo.upsert_ocb_trace(
        {
            "trace_id": "trace-zero",
            "user_id": "197444",
            "bot_id": "default",
            "usage": {},
            "total_cost": None,
        }
    )

    with db.orm_session() as session:
        db_row = session.query(AcOtelLogTrace).filter(AcOtelLogTrace.trace_id == "trace-zero").one()
        assert db_row.usage_input_tokens == 132487
        assert db_row.usage_output_tokens == 826
        assert db_row.usage_total_tokens == 133313
        assert float(db_row.total_cost) == 0.0092551


def test_upsert_ocb_observation_quantizes_total_cost_to_db_scale():
    db = _Db()
    repo = BotChatDbRepository(db)

    repo.upsert_ocb_observation(
        {
            "observation_id": "llm-cost-scale",
            "trace_id": "trace-cost-scale",
            "type": "LLM",
            "usage": {
                "input_tokens": 18273,
                "output_tokens": 88,
                "total_tokens": 18361,
            },
            "total_cost": 0.001273847263123,
        }
    )

    with db.orm_session() as session:
        row = session.query(AcOtelLogObservation).filter(
            AcOtelLogObservation.observation_id == "llm-cost-scale"
        ).one()
        assert str(row.total_cost) == "0.0012738473"


def test_decimal_normalization_uses_column_scale_and_drops_overflow():
    assert str(_decimal_for_column_or_none(0.001273847263123, AwLangfuseTrace.total_cost)) == "0.001274"
    assert _decimal_for_column_or_none(12345.1, AwLangfuseTrace.total_cost) is None


def test_upsert_ocb_trace_normalizes_user_default_bot_and_preserves_breakdown_metadata():
    db = _Db()
    repo = BotChatDbRepository(db)

    status = repo.upsert_ocb_trace(
        {
            "trace_id": "trace-meta",
            "user_id": "197444",
            "bot_id": "197444_default",
            "engine": "openclaw",
            "collector": "observ-openclaw",
            "metadata": {"attributes": {"existing": "value"}},
            "usage": {
                "input_tokens": 10,
                "output_tokens": 2,
                "total_tokens": 12,
            },
            "usage_details": {
                "input": 10,
                "output": 2,
                "total": 12,
            },
            "cost_details": {
                "input": 0.1,
                "output": 0.2,
                "total": 0.3,
            },
            "total_cost": 0.3,
        }
    )

    assert status == "inserted"
    with db.orm_session() as session:
        row = session.query(AcOtelLogTrace).filter(AcOtelLogTrace.trace_id == "trace-meta").one()
        metadata = json.loads(row.metadata_json)
        assert row.bot_id == "default"
        assert metadata["original_bot_id"] == "197444_default"
        assert metadata["attributes"]["existing"] == "value"
        assert metadata["attributes"]["usage_details"]["total"] == 12
        assert metadata["attributes"]["cost_details"]["total"] == 0.3


def test_list_ocb_traces_filters_by_owner_default_bot_and_sessions():
    db = _Db()
    repo = BotChatDbRepository(db)

    repo.upsert_ocb_trace(
        {
            "trace_id": "trace-list",
            "biz_task_id": "biz-task-1",
            "biz_scene": "biz-scene-a",
            "session_id": "real-session",
            "session_key": "conversation-key",
            "user_id": "197444",
            "bot_id": "default",
            "name": "Deploy Plan",
            "input": [{"role": "user", "content": "hello"}],
            "metadata": {"attributes": {}},
            "start_time_ms": 1000,
            "usage": {"total_tokens": 5},
        }
    )
    repo.upsert_ocb_trace(
        {
            "trace_id": "trace-other-user",
            "user_id": "other",
            "bot_id": "default",
            "start_time_ms": 1001,
            "usage": {},
        }
    )

    sessions, total = repo.list_ocb_traces(
        owner_id="197444",
        from_ms=0,
        to_ms=2000,
        page=1,
        limit=20,
        bot_id="default",
        session_id="real-session",
        session_key="conversation-key",
        query="Deploy",
    )

    assert total == 1
    assert len(sessions) == 1
    assert sessions[0].biz_task_id == "biz-task-1"
    assert sessions[0].biz_scene == "biz-scene-a"
    assert sessions[0].session_id == "real-session"
    assert sessions[0].session_key == "conversation-key"

    sessions_by_session_id, total_by_session_id = repo.list_ocb_traces(
        owner_id="197444",
        from_ms=0,
        to_ms=2000,
        page=1,
        limit=20,
        bot_id="default",
        session_id="real-session",
    )
    assert total_by_session_id == 1
    assert sessions_by_session_id[0].id == "trace-list"

    sessions_by_session_key, total_by_session_key = repo.list_ocb_traces(
        owner_id="197444",
        from_ms=0,
        to_ms=2000,
        page=1,
        limit=20,
        bot_id="default",
        session_key="conversation-key",
    )
    assert total_by_session_key == 1
    assert sessions_by_session_key[0].id == "trace-list"
    session = sessions[0]
    assert session.id == "trace-list"
    assert session.input == "hello"
    assert session.session_id == "real-session"
    assert session.session_key == "conversation-key"
    assert session.total_tokens == 5
    assert session.metadata.attributes["gen_ai.session.id"] == "real-session"
    assert session.metadata.attributes["gen_ai.conversation.id"] == "conversation-key"
    detail = repo._row_to_detail(repo.get_ocb_trace("trace-list"), [])
    assert detail.biz_task_id == "biz-task-1"
    assert detail.biz_scene == "biz-scene-a"


def test_list_ocb_observations_builds_tree_and_parses_payloads():
    db = _Db()
    repo = BotChatDbRepository(db)

    repo.upsert_ocb_observation(
        {
            "observation_id": "root",
            "trace_id": "trace-tree",
            "biz_task_id": "biz-task-tree",
            "biz_scene": "biz-scene-tree",
            "type": "CHAT",
            "name": "Root",
            "input": [{"role": "user", "content": "hello"}],
            "output": {"role": "assistant", "content": "hi"},
            "metadata": {
                "attributes": {
                    "gen_ai.response.model": "model-a",
                }
            },
            "start_time_ms": 1,
        }
    )
    repo.upsert_ocb_observation(
        {
            "observation_id": "child",
            "trace_id": "trace-tree",
            "parent_observation_id": "root",
            "type": "LLM",
            "name": "Child",
            "model": "model-b",
            "usage": {"total_tokens": 9},
            "total_cost": 0.04,
            "start_time_ms": 2,
        }
    )

    observations = repo.list_ocb_observations("trace-tree")

    assert len(observations) == 1
    root = observations[0]
    assert root.id == "root"
    assert root.biz_task_id == "biz-task-tree"
    assert root.biz_scene == "biz-scene-tree"
    assert root.input == [{"role": "user", "content": "hello"}]
    assert root.output == {"role": "assistant", "content": "hi"}
    assert root.model_name == "model-a"
    assert len(root.children) == 1
    assert root.children[0].id == "child"
    assert root.children[0].model_name == "model-b"
    assert root.children[0].total_tokens == 9
    assert root.children[0].total_cost == 0.04


def test_ocb_upsert_validation_errors():
    db = _Db()
    repo = BotChatDbRepository(db)

    with pytest.raises(ValueError, match="trace_id is required"):
        repo.upsert_ocb_trace({})

    with pytest.raises(ValueError, match="observation_id is required"):
        repo.upsert_ocb_observation({"trace_id": "trace"})

    with pytest.raises(ValueError, match="trace_id is required"):
        repo.upsert_ocb_observation({"observation_id": "obs"})


def test_upsert_ocb_observation_updates_existing_row():
    db = _Db()
    repo = BotChatDbRepository(db)

    assert repo.upsert_ocb_observation(
        {
            "observation_id": "obs-update",
            "trace_id": "trace-update",
            "name": "Before",
            "usage_details": {"total": 1},
            "cost_details": {"total": 0.01},
        }
    ) == "inserted"
    assert repo.upsert_ocb_observation(
        {
            "observation_id": "obs-update",
            "trace_id": "trace-update",
            "name": "After",
            "usage": {"input_tokens": 3},
            "usage_details": {"total": 2},
            "cost_details": {"total": 0.02},
        }
    ) == "updated"

    with db.orm_session() as session:
        row = session.query(AcOtelLogObservation).filter(AcOtelLogObservation.observation_id == "obs-update").one()
        metadata = json.loads(row.metadata_json)
        assert row.name == "After"
        assert row.usage_input_tokens == 3
        assert metadata["attributes"]["usage_details"]["total"] == 2
        assert metadata["attributes"]["cost_details"]["total"] == 0.02


@pytest.fixture
def connector_db(monkeypatch):
    db = _Db()
    monkeypatch.setattr(db._engine.dialect, "name", "mysql")
    monkeypatch.setattr(db._engine.dialect, "driver", "mysqlconnector")
    return db


@pytest.mark.parametrize("kind", ["trace", "observation"])
def test_otel_repository_does_not_preprocess_first_attempt(connector_db, kind):
    db = connector_db
    repo = BotChatDbRepository(db)
    # SQLite verifies repository bindings only, not the MySQL script parser.
    text = "Use delimiter to split CSV. " * 2000
    metadata = {"delimiter key": 1, "deli_iter key": 2}
    data = dict(trace_id="t", name="DELIMITER $$", input=text, output=text, metadata=metadata)
    if kind == "trace":
        write, model = repo.upsert_ocb_trace, AcOtelLogTrace
    else:
        write, model = repo.upsert_ocb_observation, AcOtelLogObservation
        data.update(observation_id="o", status_message=text)

    assert write(data) == "inserted"
    assert write(data) == "updated"
    with db.orm_session() as session:
        row = session.query(model).one()
        assert row.input == row.output == text
        assert row.name == data["name"]
        assert json.loads(row.metadata_json) == metadata
        if kind == "observation":
            assert row.status_message == text


def _delimiter_error(statement, value):
    # mysql-connector-python is optional in the public backend.
    original = type("InterfaceError", (Exception,), {"__module__": "mysql.connector.errors"})
    return InterfaceError(
        statement, {"input": value}, original(r"The backslash (\) character is not a valid delimiter."), ismulti=False,
    )


@pytest.mark.parametrize("kind", ["trace", "observation"])
@pytest.mark.parametrize("value, expected", [
    ("Use delimiter Bob's CSV", "Use deli_iter Bob's CSV"),
    ("csv_delimiter Bob's CSV", "csv_deli_iter Bob's CSV"),
    ("myDelimiter Bob's CSV", "myDeli_iter Bob's CSV"),
    ("Use DELIMITER\tBob's CSV", "Use DELI_ITER\tBob's CSV"),
    ("Use delimiter to split CSV, and delimiter Bob's", "Use deli_iter to split CSV, and deli_iter Bob's"),
])
def test_otel_retries_only_failed_insert_on_fresh_session(monkeypatch, connector_db, kind, value, expected):
    db = connector_db
    repo = BotChatDbRepository(db)
    metadata = {"delimiter note": 1}
    data = dict(trace_id="t", input=value, metadata=metadata, payload_digest="original")
    if kind == "trace":
        write, model = repo.upsert_ocb_trace, AcOtelLogTrace
    else:
        write, model = repo.upsert_ocb_observation, AcOtelLogObservation
        data["observation_id"] = "o"
    attempts = []

    @event.listens_for(db._engine, "before_cursor_execute")
    def fail_once(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT"):
            attempts.append(statement)
            if len(attempts) == 1:
                raise _delimiter_error(statement, value)

    select = Mock(return_value=db)
    monkeypatch.setattr(repo._logs, "database", select)
    assert write(data) == "inserted"
    assert len(attempts) == 2
    select.assert_called_once()
    assert data["input"] == value
    with db.orm_session() as session:
        row = session.query(model).one()
        assert row.input == expected
        assert json.loads(row.metadata_json) == {"deli_iter note": 1}
        assert metadata == {"delimiter note": 1}
        assert row.payload_digest == "original"


@pytest.mark.parametrize("value, attempts", [
    ("Use delimiter Bob's CSV", 2),
    ("Use delimiter to split CSV", 2),
    ("No directive here", 1),
    ('{"delimiter Bob\'s key": 1}', 2),
])
def test_otel_delimiter_retry_is_bounded(connector_db, value, attempts):
    db = connector_db
    repo = BotChatDbRepository(db)
    writes = []

    @event.listens_for(db._engine, "before_cursor_execute")
    def fail(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT"):
            writes.append(statement)
            raise _delimiter_error(statement, value)

    with pytest.raises(InterfaceError):
        repo.upsert_ocb_trace(dict(trace_id="t", input=value))
    assert len(writes) == attempts


def test_otel_retry_preserves_concurrent_insert(monkeypatch, connector_db):
    db = connector_db
    repo = BotChatDbRepository(db)
    original_session = db.orm_session
    calls = []

    @contextmanager
    def orm_session():
        calls.append("open")
        if len(calls) == 3:
            with original_session() as other:
                other.add(AcOtelLogTrace(trace_id="t", input="concurrent"))
        try:
            with original_session() as session:
                yield session
        finally:
            calls.append("closed")

    monkeypatch.setattr(db, "orm_session", orm_session)

    @event.listens_for(db._engine, "before_cursor_execute")
    def fail_first_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT") and len(calls) == 1:
            raise _delimiter_error(statement, "delimiter Bob's")

    with pytest.raises(RuntimeError, match="already exists"):
        repo.upsert_ocb_trace(dict(trace_id="t", input="delimiter Bob's"))
    assert calls == ["open", "closed", "open", "closed"]
    with original_session() as session:
        assert session.query(AcOtelLogTrace).one().input == "concurrent"


@pytest.mark.parametrize("update", [False, True])
@pytest.mark.parametrize("failure", ["disconnect", "other_driver", "syntax", "unrelated_decode"])
def test_otel_does_not_replay_uncertain_failures(connector_db, failure, update):
    from sqlalchemy.exc import ProgrammingError

    db = connector_db
    repo = BotChatDbRepository(db)
    if update:
        repo.upsert_ocb_trace(dict(trace_id="t", input="original"))
    if failure == "other_driver":
        db._engine.dialect.driver = "pymysql"
    attempts = []
    value = "delimiter Bob's"

    @event.listens_for(db._engine, "before_cursor_execute")
    def reject(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith(("INSERT", "UPDATE")):
            attempts.append(statement)
            if failure == "unrelated_decode":
                raise UnicodeDecodeError("utf-8", bytes([0xe6]), 0, 1, "unexpected end of data")
            if failure == "syntax":
                raise ProgrammingError(statement, {"input": value}, Exception(1064, "syntax error"))
            error = _delimiter_error(statement, value)
            error.connection_invalidated = failure == "disconnect"
            raise error

    expected = {"syntax": ProgrammingError, "unrelated_decode": UnicodeDecodeError}
    with pytest.raises(expected.get(failure, InterfaceError)):
        repo.upsert_ocb_trace(dict(trace_id="t", input=value))
    assert len(attempts) == 1


@pytest.mark.parametrize("update", [False, True])
def test_otel_unicode_delimiter_with_real_connector_splitter(connector_db, update):
    splitter = pytest.importorskip("mysql.connector._scripting")
    converter = pytest.importorskip("mysql.connector.conversion").MySQLConverter
    repo = BotChatDbRepository(connector_db)
    if update:
        with connector_db.orm_session() as session:
            session.add(AcOtelLogTrace(trace_id="t", input="previous", gmt_modified=datetime(2026, 1, 1)))
    attempts = []

    @event.listens_for(connector_db._engine, "before_cursor_execute")
    def split_bound_text(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith(("INSERT", "UPDATE")):
            value = context.compiled_parameters[0]["input"]
            attempts.append(value)
            query = b"SELECT '" + converter.escape(value.encode()) + b"'"
            list(splitter.split_multi_statement(query))

    text = "Use delimiter 中文 Bob's CSV"
    assert repo.upsert_ocb_trace(dict(trace_id="t", input=text)) == ("updated" if update else "inserted")
    assert attempts == [text, "Use deli_iter 中文 Bob's CSV"]


@pytest.mark.parametrize("kind", ["trace", "observation"])
@pytest.mark.parametrize("outcome", ["success", "failed", "concurrent"])
def test_otel_update_retry(connector_db, kind, outcome):
    db = connector_db
    db._factory.configure(autoflush=True)
    repo = BotChatDbRepository(db)
    data = dict(trace_id="t", input="delimiter Bob's", output="delimiter ok", payload_digest="new")
    if kind == "trace":
        model, write = AcOtelLogTrace, repo.upsert_ocb_trace
    else:
        model, write = AcOtelLogObservation, repo.upsert_ocb_observation
        data["observation_id"] = "o"
    with db.orm_session() as session:
        session.add(model(**{**data, "input": "old", "payload_digest": "old", "gmt_modified": datetime(2026, 1, 1)}))
    updates = []

    @event.listens_for(db._engine, "before_cursor_execute")
    def fail(conn, cursor, statement, parameters, context, executemany):
        if not statement.startswith("UPDATE"):
            return
        updates.append(statement)
        if len(updates) == 1 or outcome == "failed":
            raise _delimiter_error(statement, data["input"])
        if outcome == "concurrent":
            cursor.execute(f"UPDATE {model.__tablename__} SET payload_digest='other'")

    if outcome == "failed":
        with pytest.raises(InterfaceError):
            write(data)
    elif outcome == "concurrent":
        with pytest.raises(RuntimeError, match="changed during update"):
            write(data)
    else:
        assert write(data) == "updated"
    assert len(updates) == 2
    with db.orm_session() as session:
        row = session.query(model).one()
        assert row.output == data["output"]
        assert row.input == ("deli_iter Bob's" if outcome == "success" else "old")
        assert row.payload_digest == ("new" if outcome == "success" else "old")
