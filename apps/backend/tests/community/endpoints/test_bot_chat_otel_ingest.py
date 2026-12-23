"""Endpoint coverage for OCB bot-chat OTEL trace ingest."""
from __future__ import annotations

from agentclaw.community.core.bot_chat.models import AcOtelLogObservation, AcOtelLogTrace
from agentclaw.community.plugin_api.database import DatabasePlugin
from tests.community.framework import CaseInput, ExpectError, ExpectSuccess, endpoint_test


_PATH = "/api/bot-chat/otel/traces"


def _attr(key, value):
    if isinstance(value, int):
        otlp_value = {"intValue": str(value)}
    else:
        otlp_value = {"stringValue": value}
    return {"key": key, "value": otlp_value}


_HAPPY_BODY = {
    "resourceSpans": [
        {
            "resource": {
                "attributes": [
                    _attr("identity.owner_id", "197444"),
                    _attr("identity.bot_id", "default"),
                ]
            },
            "scopeSpans": [
                {
                    "spans": [
                        {
                            "traceId": "trace-endpoint-otel",
                            "spanId": "llm-endpoint",
                            "name": "LLM",
                            "attributes": [
                                _attr("gen_ai.span.kind", "LLM"),
                                _attr("gen_ai.usage.input_tokens", 3),
                                _attr("gen_ai.usage.output_tokens", 4),
                            ],
                        },
                        {
                            "traceId": "trace-endpoint-otel",
                            "spanId": "chat-endpoint",
                            "name": "Turn 1",
                            "attributes": [
                                _attr("gen_ai.span.kind", "CHAT"),
                                _attr("gen_ai.session.id", "session-endpoint-real"),
                                _attr("gen_ai.conversation.id", "session-endpoint-key"),
                            ],
                        },
                    ]
                }
            ],
        }
    ]
}


def _assert_persisted(response, world) -> None:
    db = world.get(DatabasePlugin)
    with db.orm_session() as session:
        trace = (
            session.query(AcOtelLogTrace)
            .filter(AcOtelLogTrace.trace_id == "trace-endpoint-otel")
            .one()
        )
        observations = (
            session.query(AcOtelLogObservation)
            .filter(AcOtelLogObservation.trace_id == "trace-endpoint-otel")
            .all()
        )
        trace_values = {
            "session_id": trace.session_id,
            "session_key": trace.session_key,
            "usage_input_tokens": trace.usage_input_tokens,
            "usage_output_tokens": trace.usage_output_tokens,
            "usage_total_tokens": trace.usage_total_tokens,
            "observation_count": len(observations),
        }

    assert trace_values["session_id"] == "session-endpoint-real"
    assert trace_values["session_key"] == "session-endpoint-key"
    assert trace_values["usage_input_tokens"] == 3
    assert trace_values["usage_output_tokens"] == 4
    assert trace_values["usage_total_tokens"] == 7
    assert trace_values["observation_count"] == 2


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="happy",
    input=CaseInput(json_body=_HAPPY_BODY),
    expect=ExpectSuccess(
        status=200,
        json_equals={
            "success": True,
            "message": "ok",
            "error_code": 200,
            "data": {
                "trace_count": 1,
                "observation_count": 2,
            },
        },
    ),
    extra_assertions=(_assert_persisted,),
)
def bot_chat_otel_ingest_happy():
    """Declarative case; the framework owns invocation."""


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="no_spans",
    input=CaseInput(json_body={"resourceSpans": []}),
    expect=ExpectError(
        status=400,
        json_contains={"detail": "No OTLP spans found"},
    ),
)
def bot_chat_otel_ingest_no_spans():
    """Declarative case; the framework owns invocation."""


def _assert_conforms_to_production_ingest_schema(response, world) -> None:
    """Failure-path envelopes must stay inside the production response schema."""
    from agentclaw.community.adapters.http.bot_chat.otel_router import OtlpIngestResult

    OtlpIngestResult(**response.json()["data"])


def _assert_only_chat_persisted(response, world) -> None:
    """Partial failure persists exactly the writes that did not fail."""
    from agentclaw.community.core.bot_chat.models import AcOtelLogObservation
    from agentclaw.community.plugin_api.database import DatabasePlugin

    db = world.get(DatabasePlugin)
    with db.orm_session() as session:
        ids = sorted(
            row.observation_id
            for row in session.query(AcOtelLogObservation).filter(
                AcOtelLogObservation.trace_id == "trace-endpoint-otel"
            )
        )
    assert ids == ["chat-endpoint"]


def seed_llm_persist_failure(world) -> None:
    """Make the repository reject exactly the llm-endpoint span, DB-path real.

    The rejection error is the sqlalchemy-wrapped DBAPI 1064 family observed in
    production (`sqlalchemy.exc.ProgrammingError`), delivered through the DI
    seam so the handler stays production code.
    """
    from sqlalchemy.exc import ProgrammingError

    from agentclaw.community.core.repository.protocols.chat import (
        BotChatDbRepositoryProtocol,
    )
    from tests.community.framework import bind_overrides

    wired = world.get(BotChatDbRepositoryProtocol)
    original = wired.upsert_ocb_observation

    def selective(self, observation):
        if observation.get("observation_id") == "llm-endpoint":
            raise ProgrammingError(
                "INSERT INTO ac_otel_log_observation ...", {}, RuntimeError("1064")
            )
        return original(observation)

    bind_overrides(
        world, BotChatDbRepositoryProtocol, {"upsert_ocb_observation": selective}
    )


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="partial_write_rejected",
    input=CaseInput(json_body=_HAPPY_BODY),
    seed=seed_llm_persist_failure,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "success": False,
            "error_code": 5999,
            "data": {
                "trace_count": 1,
                "observation_count": 1,
            },
        },
    ),
    extra_assertions=(_assert_only_chat_persisted, _assert_conforms_to_production_ingest_schema),
)
def bot_chat_otel_ingest_partial_write_rejected():
    """One span's persistence failure is isolated; the rest of the batch persists."""


def seed_all_persist_failure(world) -> None:
    from sqlalchemy.exc import ProgrammingError

    from agentclaw.community.core.repository.protocols.chat import (
        BotChatDbRepositoryProtocol,
    )
    from tests.community.framework import bind_overrides

    def always_fails(self, *args, **kwargs):
        raise ProgrammingError(
            "INSERT INTO ac_otel_log_observation ...", {}, RuntimeError("1064")
        )

    bind_overrides(
        world,
        BotChatDbRepositoryProtocol,
        {"upsert_ocb_observation": always_fails, "upsert_ocb_trace": always_fails},
    )


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="write_failed",
    input=CaseInput(json_body=_HAPPY_BODY),
    seed=seed_all_persist_failure,
    expect=ExpectError(
        status=500,
        json_contains={
            "success": False,
            "error_code": 5999,
            "data": {
                "trace_count": 0,
                "observation_count": 0,
            },
        },
    ),
    extra_assertions=(_assert_conforms_to_production_ingest_schema,),
)
def bot_chat_otel_ingest_write_failed():
    """Nothing persisted: the explicit 500 failure envelope, no unhandled bubble."""


def seed_trace_persist_failure(world) -> None:
    from sqlalchemy.exc import ProgrammingError

    from agentclaw.community.core.repository.protocols.chat import (
        BotChatDbRepositoryProtocol,
    )
    from tests.community.framework import bind_overrides

    def always_fails(self, trace, source):
        raise ProgrammingError(
            "INSERT INTO ac_otel_log_trace ...", {}, RuntimeError("1064")
        )

    bind_overrides(world, BotChatDbRepositoryProtocol, {"upsert_ocb_trace": always_fails})


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="root_write_rejected",
    input=CaseInput(json_body=_HAPPY_BODY),
    seed=seed_trace_persist_failure,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "success": False,
            "data": {
                "trace_count": 0,
                "observation_count": 2,
            },
        },
    ),
    extra_assertions=(_assert_conforms_to_production_ingest_schema,),
)
def bot_chat_otel_ingest_root_write_rejected():
    """A failed root-trace write is isolated while both observations persist."""
