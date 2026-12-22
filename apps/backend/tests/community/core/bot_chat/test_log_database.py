"""Exercise independently switched Bot log storage on two isolated databases."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentclaw.community.adapters.http.bot_chat import otel_router, relation_router
from agentclaw.community.core.bot_chat.log_database import (
    ChatLogDatabases,
    log_operation,
)
from agentclaw.community.core.bot_chat.models import (
    AcOtelLogBizRef,
    AcOtelLogObservation,
    AcOtelLogTrace,
    AwLangfuseObservation,
    AwLangfuseTrace,
    BcsGroupSession,
)
from agentclaw.community.core.repository.implementations.chat.db import (
    BotChatDbRepository,
)
from agentclaw.community.core.repository.implementations.chat.open import (
    OpenBotChatRepository,
)
from agentclaw.community.core.repository.protocols.chat import (
    BotChatDbRepositoryProtocol,
)
from agentclaw.community.plugin_api.models import Base, BotModel
from agentclaw.community.utils.env_utils import get_current_env


class LocalDatabase:
    def __init__(self, *, logs_only=False):
        engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        tables = [
            m.__table__
            for m in (
                AcOtelLogBizRef,
                AcOtelLogObservation,
                AcOtelLogTrace,
                AwLangfuseObservation,
                AwLangfuseTrace,
            )
        ]
        Base.metadata.create_all(engine, tables=tables if logs_only else None)
        self.orm_session = sessionmaker(bind=engine).begin


class Routes(ChatLogDatabases):
    def __init__(self, logs):
        self.logs = logs
        self.read = self.write = False
        self.calls = []

    def select(self, primary, *, write):
        self.calls.append(write)
        use_logs = self.write if write else self.read
        return self.logs if use_logs else primary


@pytest.mark.parametrize("read", [False, True])
@pytest.mark.parametrize("write", [False, True])
def test_http_ingest_and_query_use_independent_databases(read, write):
    main, logs = LocalDatabase(), LocalDatabase(logs_only=True)
    routes = Routes(logs)
    routes.read, routes.write = read, write
    repo = BotChatDbRepository(main, routes)
    app = FastAPI()
    attach_injector(
        app, Injector(lambda b: b.bind(BotChatDbRepositoryProtocol, to=repo))
    )
    app.include_router(otel_router.router)
    app.include_router(relation_router.router)
    key = "agent:main:bcs:group:g:s"
    attrs = {
        "gen_ai.span.kind": "CHAT",
        "identity.owner_id": "owner",
        "identity.bot_id": "bot",
        "gen_ai.conversation.id": key,
    }
    span = {
        "traceId": "trace",
        "spanId": "root",
        "startTimeUnixNano": "1000000000",
        "attributes": [
            {"key": k, "value": {"stringValue": v}} for k, v in attrs.items()
        ],
    }
    payload = {
        "resourceSpans": [
            {"scopeSpans": [{"spans": [span, {"traceId": "trace", "spanId": "child"}]}]}
        ]
    }
    relation = {
        "biz_scene": "scenario",
        "biz_task_id": "task",
        "bot_id": "bot",
        "user_id": "owner",
        "refs": [{"ref_type": "trace_id", "ref_value": "trace"}],
    }
    with TestClient(app) as client:
        for _ in range(2):
            assert (
                client.post("/api/bot-chat/otel/traces", json=payload).status_code
                == 200
            )
            assert (
                client.post("/api/bot-chat/log-relations", json=relation).status_code
                == 200
            )
    assert routes.calls == [True] * 4
    for db in (main, logs):
        count = int(db is (logs if write else main))
        with db.orm_session() as session:
            assert session.query(AcOtelLogTrace).count() == count
            assert session.query(AcOtelLogObservation).count() == count * 2
            assert session.query(AcOtelLogBizRef).count() == count
    with main.orm_session() as session:
        session.add(
            BcsGroupSession(
                session_id="g:s",
                group_id="g",
                env=get_current_env(),
                session_kind="chat",
            )
        )
        session.add(
            BotModel(
                bot_id="bot",
                bot_name="Example",
                entity_id="owner",
                entity_type="staff",
                creator_id="owner",
                owner_id="owner",
                env=get_current_env(),
            )
        )
    with log_operation():
        visible = read == write
        assert (repo.get_ocb_trace("trace") is not None) == visible
        routes.read = not read
        assert len(repo.list_ocb_observations("trace")) == 2 * visible
        assert repo.has_group_trace_access("owner", None, key) == visible
        assert not repo.has_group_trace_access("other", None, key)
        result = OpenBotChatRepository(main, routes).list_scope_traces(
            from_ms=0, to_ms=2000, page=1, limit=10, group_id="g", biz_task_id="task"
        )
        assert result.total == int(visible)
    assert routes.calls.count(False) == 1
    assert (repo.get_ocb_trace("trace") is not None) != visible


def test_operation_pins_each_router_and_primary_independently():
    first, second = LocalDatabase(), LocalDatabase()
    routes, other = Routes(second), Routes(second)
    other.read = True
    with log_operation():
        assert routes.database(first) is first
        assert routes.database(second) is second
        assert other.database(first) is second
        other.read = False
        assert other.database(first) is second
        assert routes.database(first) is first
    assert routes.calls == [False, False]
    assert other.calls == [False]
    assert other.database(first) is first
