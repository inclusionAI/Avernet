import json
import logging

import pytest
from fastapi import HTTPException

from agentclaw.community.adapters.http.bot_chat import otel_router
from agentclaw.community.adapters.http.bot_chat.otel_router import (
    _payload_digest,
    _span_to_observation,
    _trace_from_root,
    _value_from_otlp,
    _write_otlp_request_log,
    ingest_otlp_traces,
)


def _attr(key, value):
    if isinstance(value, int):
        otlp_value = {"intValue": str(value)}
    elif isinstance(value, float):
        otlp_value = {"doubleValue": value}
    else:
        otlp_value = {"stringValue": value}
    return {"key": key, "value": otlp_value}


def test_span_to_observation_derives_total_tokens_and_cost():
    observation = _span_to_observation(
        {
            "traceId": "trace-1",
            "spanId": "span-1",
            "name": "chat Kimi-K2.5",
            "startTimeUnixNano": "1782736696842000000",
            "endTimeUnixNano": "1782736706842000000",
            "attributes": [
                _attr("gen_ai.span.kind", "LLM"),
                _attr("agentic.biz_task_id", "task-1"),
                _attr("identity.biz_scene", "scene-a"),
                _attr("gen_ai.response.model", "Kimi-K2.5"),
                _attr("gen_ai.usage.input_tokens", 132487),
                _attr("gen_ai.usage.output_tokens", 826),
            ],
        },
        {},
    )

    assert observation["usage"]["total_tokens"] == 133313
    assert observation["biz_task_id"] == "task-1"
    assert observation["biz_scene"] == "scene-a"
    assert observation["usage_details"] == {
        "input": 132487,
        "output": 826,
        "total": 133313,
    }
    assert observation["cost_details"]["input"] == pytest.approx(0.0091737)
    assert observation["cost_details"]["output"] == pytest.approx(0.0000814)
    assert observation["total_cost"] == pytest.approx(0.0092551)


def test_trace_from_root_does_not_derive_zero_cost_without_usage():
    trace = _trace_from_root(
        {
            "traceId": "trace-1",
            "spanId": "chat-1",
            "name": "Turn 1",
            "startTimeUnixNano": "1782736696842000000",
            "endTimeUnixNano": "1782736706842000000",
            "attributes": [
                _attr("gen_ai.span.kind", "CHAT"),
                _attr("identity.biz_task_id", "task-root"),
                _attr("agentic.biz_scene", "scene-root"),
                _attr("identity.owner_id", "197444"),
                _attr("identity.bot_id", "default"),
            ],
        },
        {},
    )

    assert trace["usage_details"] == {}
    assert trace["biz_task_id"] == "task-root"
    assert trace["biz_scene"] == "scene-root"
    assert trace["cost_details"] == {}
    assert trace["total_cost"] is None


def test_value_from_otlp_handles_nested_values():
    value = {
        "kvlistValue": {
            "values": [
                _attr("items", "ignored") | {
                    "value": {
                        "arrayValue": {
                            "values": [
                                {"intValue": "1"},
                                {"boolValue": True},
                            ]
                        }
                    }
                },
                _attr("name", "openclaw"),
            ]
        }
    }

    assert _value_from_otlp(value) == {
        "items": [1, True],
        "name": "openclaw",
    }


def test_tool_span_parses_tool_payload_cache_breakdown_and_explicit_cost():
    observation = _span_to_observation(
        {
            "traceId": "trace-tool",
            "spanId": "tool-1",
            "name": "write",
            "startTimeUnixNano": "1782736696842000000",
            "endTimeUnixNano": "1782736699842000000",
            "status": {"code": 2, "message": "tool failed"},
            "attributes": [
                _attr("gen_ai.span.kind", "TOOL"),
                _attr("gen_ai.tool.call.arguments", '{"path":"a.txt"}'),
                _attr("gen_ai.tool.call.result", '{"ok":false}'),
                _attr("gen_ai.usage.input_tokens", 150),
                _attr("gen_ai.usage.output_tokens", 10),
                _attr("gen_ai.usage.cache_read.input_tokens", 100),
                _attr("gen_ai.usage.cache_creation.input_tokens", 20),
                _attr("cost_details", '{"input":"1.2","output":0.3}'),
            ],
        },
        {},
    )

    assert observation["input"] == {"path": "a.txt"}
    assert observation["output"] == {"ok": False}
    assert observation["status"] == "ERROR"
    assert observation["status_message"] == "tool failed"
    assert observation["latency_ms"] == 3000
    assert observation["usage"]["total_tokens"] == 160
    assert observation["usage_details"] == {
        "input": 30,
        "output": 10,
        "cache_read_input_tokens": 100,
        "cache_creation_input_tokens": 20,
        "total": 160,
    }
    assert observation["cost_details"] == {
        "input": 1.2,
        "output": 0.3,
        "total": 1.5,
    }


def test_otlp_request_log_excludes_full_payload_keeps_digest(tmp_path, monkeypatch):
    log_file = tmp_path / "backend-agent-logs.log"
    original_handlers = list(otel_router.agent_log_logger.handlers)
    original_level = otel_router.agent_log_logger.level
    original_propagate = otel_router.agent_log_logger.propagate
    for handler in list(otel_router.agent_log_logger.handlers):
        otel_router.agent_log_logger.removeHandler(handler)

    handler = logging.FileHandler(log_file, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    otel_router.agent_log_logger.addHandler(handler)
    otel_router.agent_log_logger.setLevel(logging.INFO)
    otel_router.agent_log_logger.propagate = False

    payload = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "trace-log",
                                "spanId": "span-log",
                                "name": "Turn 1",
                            }
                        ]
                    }
                ]
            }
        ]
    }
    try:
        _write_otlp_request_log(
            payload=payload,
            status="success",
            trace_count=1,
            observation_count=1,
            trace_ids=["trace-log"],
        )
    finally:
        otel_router.agent_log_logger.removeHandler(handler)
        handler.close()
        for original_handler in original_handlers:
            otel_router.agent_log_logger.addHandler(original_handler)
        otel_router.agent_log_logger.setLevel(original_level)
        otel_router.agent_log_logger.propagate = original_propagate

    line = log_file.read_text(encoding="utf-8").strip()
    record = json.loads(line.split("INFO ", 1)[1])
    assert record["message"] == "otlp_traces_request"
    assert "payload" not in record, "full payload must not be logged"
    assert record["trace_ids"] == ["trace-log"]
    assert record["payload_digest"].startswith("sha256:")


@pytest.mark.asyncio
async def test_ingest_otlp_traces_rejects_payload_without_spans(monkeypatch):
    logged = []
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: logged.append(kwargs))

    with pytest.raises(HTTPException) as exc_info:
        await ingest_otlp_traces(payload={"resourceSpans": []}, repo=object())

    assert exc_info.value.status_code == 400
    assert logged == [
        {
            "payload": {"resourceSpans": []},
            "status": "rejected",
            "error": "no_spans",
        }
    ]


@pytest.mark.asyncio
async def test_ingest_otlp_traces_persists_observations_and_chat_trace(monkeypatch):
    calls = {
        "observations": [],
        "traces": [],
        "logs": [],
    }

    class FakeRepo:
        def upsert_ocb_observation(self, observation):
            calls["observations"].append(observation)

        def upsert_ocb_trace(self, trace, source):
            calls["traces"].append((trace, source))

    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: calls["logs"].append(kwargs))

    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attr("identity.owner_id", "197444"),
                        _attr("identity.bot_id", "default"),
                        _attr("agentic.runtime.name", "openclaw"),
                    ]
                },
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "trace-ingest",
                                "spanId": "llm-1",
                                "name": "LLM",
                                "attributes": [
                                    _attr("gen_ai.span.kind", "LLM"),
                                    _attr("gen_ai.usage.input_tokens", 1),
                                    _attr("gen_ai.usage.output_tokens", 2),
                                ],
                            },
                            {
                                "traceId": "trace-ingest",
                                "spanId": "chat-1",
                                "name": "Turn 1",
                                "attributes": [
                                    _attr("gen_ai.span.kind", "CHAT"),
                                    _attr("gen_ai.session.id", "session-real"),
                                    _attr("gen_ai.conversation.id", "session-key"),
                                ],
                            },
                        ]
                    }
                ],
            }
        ]
    }

    result = await ingest_otlp_traces(payload=payload, repo=FakeRepo())

    assert result.success is True
    assert result.data.trace_count == 1
    assert result.data.observation_count == 2
    assert len(calls["observations"]) == 2
    trace, source = calls["traces"][0]
    assert trace["trace_id"] == "trace-ingest"
    assert trace["session_id"] == "session-real"
    assert trace["session_key"] == "session-key"
    assert source == {
        "engine": "openclaw",
        "collector": "observ-openclaw",
    }
    assert calls["logs"][0]["status"] == "success"
    assert calls["logs"][0]["trace_ids"] == ["trace-ingest"]


@pytest.mark.asyncio
async def test_ingest_otlp_traces_does_not_promote_child_span_to_trace(monkeypatch):
    calls = {
        "observations": [],
        "traces": [],
        "logs": [],
    }

    class FakeRepo:
        def upsert_ocb_observation(self, observation):
            calls["observations"].append(observation)

        def upsert_ocb_trace(self, trace, source):
            calls["traces"].append((trace, source))

    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: calls["logs"].append(kwargs))

    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attr("identity.owner_id", "197444"),
                        _attr("identity.bot_id", "default"),
                        _attr("agentic.runtime.name", "openclaw"),
                    ]
                },
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "trace-child-only",
                                "spanId": "tool-1",
                                "parentSpanId": "chat-1",
                                "name": "tool exec",
                                "attributes": [
                                    _attr("gen_ai.span.kind", "TOOL"),
                                    _attr("gen_ai.conversation.id", "session-key"),
                                ],
                            },
                        ]
                    }
                ],
            }
        ]
    }

    result = await ingest_otlp_traces(payload=payload, repo=FakeRepo())

    assert result.success is True
    assert result.data.trace_count == 0
    assert result.data.observation_count == 1
    assert calls["observations"][0]["name"] == "tool exec"
    assert calls["observations"][0]["type"] == "TOOL"
    assert calls["traces"] == []
    assert calls["logs"][0]["status"] == "success"
    assert calls["logs"][0]["trace_count"] == 0
    assert calls["logs"][0]["observation_count"] == 1
    assert calls["logs"][0]["trace_ids"] == ["trace-child-only"]


# ── Per-item persistence isolation (unhandled-exception defect fix) ─────────
# Production ingest error: one span whose persisted content trips
# the persistence layer surfaced as `[Unhandled exception] <ErrorClass> on POST
# /api/bot-chat/otel/traces` — a 500 for the whole batch with no accounting.
# The cases below pin the isolation contract: persistence-family failures are
# rejected per item, contract bugs still propagate, and the settlement log
# status distinguishes write failures from the client-side no_spans rejection.


def _ingest_payload(trace_id: str = "trace-isolated"):
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attr("identity.owner_id", "197444"),
                        _attr("identity.bot_id", "default"),
                        _attr("agentic.runtime.name", "openclaw"),
                    ]
                },
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": trace_id,
                                "spanId": "llm-1",
                                "name": "LLM",
                                "attributes": [
                                    _attr("gen_ai.span.kind", "LLM"),
                                    _attr("gen_ai.usage.input_tokens", 1),
                                    _attr("gen_ai.usage.output_tokens", 2),
                                ],
                            },
                            {
                                "traceId": trace_id,
                                "spanId": "chat-1",
                                "name": "Turn 1",
                                "attributes": [
                                    _attr("gen_ai.span.kind", "CHAT"),
                                    _attr("gen_ai.session.id", "session-isolated"),
                                    _attr("gen_ai.conversation.id", "session-key"),
                                ],
                            },
                        ]
                    }
                ],
            }
        ]
    }


def _make_programming_error() -> Exception:
    from sqlalchemy.exc import ProgrammingError

    return ProgrammingError("INSERT INTO ac_otel_log_observation ...", {}, RuntimeError("1064 syntax error"))


@pytest.mark.asyncio
async def test_ingest_isolates_failed_observation_and_persists_rest(monkeypatch):
    """A DB parse failure on one span must not fail the batch."""
    logged = []
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: logged.append(kwargs))

    class SelectiveRepo:
        def upsert_ocb_observation(self, observation):
            if observation.get("observation_id") == "llm-1":
                raise _make_programming_error()
            return "updated"

        def upsert_ocb_trace(self, trace, source):
            return "inserted"

    result = await ingest_otlp_traces(payload=_ingest_payload(), repo=SelectiveRepo())

    assert result.success is False
    assert "rejected 1 of 3 items" in result.message
    assert result.error_code == 5999
    assert result.data.trace_count == 1
    assert result.data.observation_count == 1
    assert logged[0]["status"] == "partial_write"
    assert logged[0]["trace_ids"] == ["trace-isolated"]
    assert "ProgrammingError x1" in logged[0]["error"]


@pytest.mark.asyncio
async def test_ingest_returns_500_envelope_when_all_writes_rejected(monkeypatch):
    from fastapi.responses import JSONResponse

    logged = []
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: logged.append(kwargs))

    class FailingRepo:
        def upsert_ocb_observation(self, observation):
            raise _make_programming_error()

        def upsert_ocb_trace(self, trace, source):
            raise _make_programming_error()

    response = await ingest_otlp_traces(payload=_ingest_payload(), repo=FailingRepo())

    assert isinstance(response, JSONResponse)
    assert response.status_code == 500
    body = json.loads(response.body)
    assert body["success"] is False
    assert body["data"] == {"trace_count": 0, "observation_count": 0}
    assert "rejected 3 of 3 items" in body["message"]
    assert logged[0]["status"] == "write_failed"


@pytest.mark.asyncio
async def test_ingest_isolates_failed_trace_root(monkeypatch):
    logged = []
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: logged.append(kwargs))

    class TraceFailingRepo:
        def upsert_ocb_observation(self, observation):
            return "inserted"

        def upsert_ocb_trace(self, trace, source):
            raise _make_programming_error()

    result = await ingest_otlp_traces(payload=_ingest_payload(), repo=TraceFailingRepo())

    assert result.success is False
    assert result.data.trace_count == 0
    assert result.data.observation_count == 2
    assert logged[0]["status"] == "partial_write"
    assert logged[0]["trace_count"] == 0
    assert logged[0]["observation_count"] == 2


@pytest.mark.asyncio
async def test_ingest_isolates_unicode_decode_errors_not_contract_ones(monkeypatch):
    """UnicodeDecodeError subclasses ValueError but is content-triggered — isolate it."""
    logged = []
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: logged.append(kwargs))

    class DecodeFailingRepo:
        def upsert_ocb_observation(self, observation):
            if observation.get("observation_id") == "llm-1":
                raise UnicodeDecodeError("utf-8", b"\xe2", 0, 1, "unexpected end of data")
            return "inserted"

        def upsert_ocb_trace(self, trace, source):
            return "inserted"

    result = await ingest_otlp_traces(payload=_ingest_payload(), repo=DecodeFailingRepo())

    assert result.success is False
    assert result.data.observation_count == 1
    assert "UnicodeDecodeError x1" in logged[0]["error"]
    assert logged[0]["status"] == "partial_write"


@pytest.mark.asyncio
async def test_ingest_isolates_data_errors(monkeypatch):
    from sqlalchemy.exc import DataError

    logged = []
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: logged.append(kwargs))

    class DataFailingRepo:
        def upsert_ocb_observation(self, observation):
            raise DataError("INSERT ...", {}, RuntimeError("Out of range value"))

        def upsert_ocb_trace(self, trace, source):
            return "inserted"

    result = await ingest_otlp_traces(payload=_ingest_payload(), repo=DataFailingRepo())

    assert result.success is False
    assert result.data.observation_count == 0
    assert result.data.trace_count == 1
    assert logged[0]["status"] == "partial_write"
    assert logged[0]["trace_ids"] == ["trace-isolated"]


@pytest.mark.asyncio
async def test_ingest_records_trace_id_when_all_observations_fail_but_root_trace_persists(
    monkeypatch,
):
    """When every observation write fails but the root trace persists, trace_ids stays consistent."""
    from sqlalchemy.exc import InterfaceError

    logged = []
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: logged.append(kwargs))

    class AllObservationsFailRepo:
        def upsert_ocb_observation(self, observation):
            raise InterfaceError("INSERT INTO ac_otel_log_observation ...", {}, RuntimeError("connection lost"))

        def upsert_ocb_trace(self, trace, source):
            return "inserted"

    result = await ingest_otlp_traces(payload=_ingest_payload(), repo=AllObservationsFailRepo())

    assert result.success is False
    assert result.error_code == 5999
    assert "rejected 2 of 3 items" in result.message
    assert result.data.trace_count == 1
    assert result.data.observation_count == 0
    assert logged[0]["status"] == "partial_write"
    assert logged[0]["trace_count"] == 1
    assert logged[0]["observation_count"] == 0
    assert logged[0]["trace_ids"] == ["trace-isolated"]
    assert "InterfaceError x2" in logged[0]["error"]


@pytest.mark.asyncio
async def test_ingest_propagates_contract_errors(monkeypatch):
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: None)

    class ContractBreakingRepo:
        def upsert_ocb_observation(self, observation):
            raise ValueError("observation_id is required")

        def upsert_ocb_trace(self, trace, source):
            return "inserted"

    with pytest.raises(ValueError, match="observation_id is required"):
        await ingest_otlp_traces(payload=_ingest_payload(), repo=ContractBreakingRepo())


@pytest.mark.asyncio
async def test_ingest_rejection_log_is_structured_and_content_free(monkeypatch, caplog):
    """Rejection logs carry ids/class/digest with the stack, never payload text."""
    logged = []
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: logged.append(kwargs))

    class SelectiveRepo:
        def upsert_ocb_observation(self, observation):
            if observation.get("observation_id") == "llm-1":
                raise _make_programming_error()
            return "inserted"

        def upsert_ocb_trace(self, trace, source):
            return "inserted"

    with caplog.at_level(logging.ERROR):
        result = await ingest_otlp_traces(payload=_ingest_payload(), repo=SelectiveRepo())

    assert result.success is False
    rejection_logs = [r for r in caplog.records if "otlp persist rejected" in r.getMessage()]
    assert len(rejection_logs) == 1
    message = rejection_logs[0].getMessage()
    assert "error_type=ProgrammingError" in message
    assert "item_id=llm-1" in message
    assert "trace_id=trace-isolated" in message
    assert "payload_digest=sha256:" in message
    assert "gen_ai.session.id" not in message
    assert rejection_logs[0].exc_info is not None, "the stack must be preserved for diagnosis"
    assert logged[0]["status"] == "partial_write"


# ── Lone-surrogate content tolerance (unhandled-exception defect fix) ──────
# Production ingest error: `UnicodeEncodeError: 'utf-8' codec can't encode
# character '\udce7' ... surrogates not allowed` on POST /api/bot-chat/otel/traces.
# `_payload_digest` runs outside the per-item isolation boundary (span/root
# transforms and the request settlement log), so surrogate-pair fragments that
# upstream decoders embed via surrogateescape failed the whole batch with a
# 500 and no accounting. The digest itself must tolerate the content; dirty
# items then settle through the existing per-item rejection contract above.


def _surrogate_ingest_payload(trace_id: str = "trace-surrogate"):
    payload = _ingest_payload(trace_id)
    payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"].append(
        _attr("gen_ai.output.frags", "prefix \udce7 suffix")
    )
    return payload


@pytest.mark.asyncio
async def test_ingest_isolates_lone_surrogate_payload(monkeypatch):
    """A lone-surrogate stringValue must route through the normal isolated
    ingest, not escape as an unhandled UnicodeEncodeError."""
    logged = []
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: logged.append(kwargs))
    persisted = []

    class RecordingRepo:
        def upsert_ocb_observation(self, observation):
            persisted.append(observation["observation_id"])
            return "inserted"

        def upsert_ocb_trace(self, trace, source):
            persisted.append(trace["trace_id"])
            return "inserted"

    result = await ingest_otlp_traces(payload=_surrogate_ingest_payload(), repo=RecordingRepo())

    assert result.success is True
    assert result.data.trace_count == 1
    assert result.data.observation_count == 2
    assert persisted == ["llm-1", "chat-1", "trace-surrogate"]
    assert logged[0]["status"] == "success"


@pytest.mark.asyncio
async def test_ingest_isolates_persistence_surrogate_rejection(monkeypatch):
    """A persistence layer that rejects surrogate content must hit the
    per-item rejection accounting with the batch surviving."""
    logged = []
    monkeypatch.setattr(otel_router, "_write_otlp_request_log", lambda **kwargs: logged.append(kwargs))

    class SurrogateRejectingRepo:
        def upsert_ocb_observation(self, observation):
            if observation.get("observation_id") == "llm-1":
                raise UnicodeEncodeError("utf-8", "prefix \udce7 suffix", 7, 8, "surrogates not allowed")
            return "inserted"

        def upsert_ocb_trace(self, trace, source):
            return "inserted"

    result = await ingest_otlp_traces(payload=_surrogate_ingest_payload(), repo=SurrogateRejectingRepo())

    assert result.success is False
    assert "rejected 1 of 3 items" in result.message
    assert result.error_code == 5999
    assert result.data.trace_count == 1
    assert result.data.observation_count == 1
    assert logged[0]["status"] == "partial_write"
    assert "UnicodeEncodeError x1" in logged[0]["error"]


def test_payload_digest_unchanged_for_clean_payload():
    """Clean payloads keep the byte-exact digest stored since the endpoint
    shipped — the tolerance must not rehash historical content."""
    value = {"a": 1, "b": "中文 é", "z": ["x", True, None]}
    assert (
        _payload_digest(value)
        == "sha256:0dc9a0bdfc86afb58e866dbf97fe3b3d8a852aa3c638709e90ab06d8216509ae"
    )


def test_payload_digest_tolerates_lone_surrogates_deterministically():
    """Lone surrogates digest via backslashreplace — deterministic, and pinned
    to a precomputed literal rather than the function under test."""
    value = {"message": "prefix \udce7 suffix \udfff end"}
    assert (
        _payload_digest(value)
        == "sha256:e51244b9363d7c8674efbeade1912dc2235bb59192a92d7ce300f5031749e097"
    )
