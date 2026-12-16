"""Runtime diagnostics preserve semantics and never serialize user/Agent payloads."""

import asyncio
from inspect import signature
import json
import logging
from types import SimpleNamespace

import pytest

from agentclaw.community.core.task.context_collab.l5_methods.runtime_logging import (
    runtime_logged,
)

PREFIX = "CONTEXT_COLLAB， "
ERROR_PREFIX = "CONTEXT_COLLAB_ERROR, "


class Runtime:
    collet_id = 11

    @runtime_logged
    def run(self, stage_id, content, *, result):
        return result

    @runtime_logged
    async def advance(self, collet_id, feedback, *, failure=None):
        await asyncio.sleep(0)
        if failure is not None:
            raise failure
        return collet_id

    @runtime_logged
    def report(self, event, context):
        raise ValueError("private error body and provider response")

    @runtime_logged
    def reject(self, collet_id, reason):
        return collet_id

    @runtime_logged
    def commit(self, snapshot, intent, payload, fence):
        return snapshot


def messages(caplog):
    result = [entry.getMessage() for entry in caplog.records if entry.name == "start"]
    assert result
    for entry in caplog.records:
        if entry.name == "start":
            expected = ERROR_PREFIX if entry.levelno >= logging.WARNING else PREFIX
            assert entry.getMessage().startswith(expected)
    return result


def test_sync_entry_return_signature_identity_and_payload_redaction(caplog):
    original = object()
    with caplog.at_level(logging.INFO, logger="start"):
        result = Runtime().run(7, "private stage content", result=original)
    assert result is original
    assert signature(Runtime.run) == signature(Runtime.run.__wrapped__)
    logs = messages(caplog)
    assert len(logs) == 2
    assert "state=entered" in logs[0] and "state=returned" in logs[1]
    assert '"collet_id": 11' in logs[0] and '"stage_id": 7' in logs[0]
    assert "elapsed_ms=" in logs[1]
    assert "private stage content" not in "\n".join(logs)


@pytest.mark.asyncio
async def test_async_success_and_concurrent_call_correlation(caplog):
    runtime = Runtime()
    with caplog.at_level(logging.INFO, logger="start"):
        assert await asyncio.gather(
            runtime.advance(31, "private feedback a"),
            runtime.advance(42, "private feedback b"),
        ) == [31, 42]
    logs = messages(caplog)
    assert len(logs) == 4
    for identity in (31, 42):
        correlated = [
            message for message in logs if f'"collet_id": {identity}' in message
        ]
        assert len(correlated) == 2
        assert "state=entered" in correlated[0] and "state=returned" in correlated[1]
    assert "private feedback" not in "\n".join(logs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("private provider reply"),
        asyncio.CancelledError("private cancellation"),
    ],
)
async def test_error_and_cancellation_rethrow_original_without_success_or_secret(
    caplog, error
):
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(type(error)) as raised:
            await Runtime().advance(31, "private feedback", failure=error)
    assert raised.value is error
    record = [entry for entry in caplog.records if entry.name == "start"][-1]
    assert record.levelno == (
        logging.INFO if isinstance(error, asyncio.CancelledError) else logging.ERROR
    )
    logs = messages(caplog)
    assert len(logs) == 2
    assert f"error_type={type(error).__name__}" in logs[-1]
    state = "cancelled" if isinstance(error, asyncio.CancelledError) else "failed"
    assert (
        f"state={state}" in logs[-1]
        and "error_site=test_runtime_logging.py:" in logs[-1]
    )
    assert "state=returned" not in "\n".join(logs)
    assert "private" not in "\n".join(logs)


def test_progress_metadata_is_bounded_escaped_and_error_details_are_payload_free(
    caplog,
):
    event = SimpleNamespace(
        stage_rollout_id=19,
        artifacts=["private artifacts"],
        reason="private event prose",
        skill_name="private reported content",
    )
    context = SimpleNamespace(
        request_id="report\n" + "x" * 200,
        attempt="stage-execution:19",
        expected_revision=4,
    )
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(ValueError, match="private error"):
            Runtime().report(event, context)
    logs = messages(caplog)
    metadata = json.loads(logs[0].split("fields=", 1)[1])
    assert metadata["stage_rollout_id"] == 19
    assert metadata["attempt"] == "stage-execution:19"
    assert len(metadata["request_id"]) == 128
    assert metadata["expected_revision"] == 4
    assert "\n" not in logs[0]
    assert "error_type=ValueError" in logs[-1]
    assert "private" not in "\n".join(logs)


def test_snapshot_and_intent_emit_only_technical_metadata(caplog):
    snapshot = SimpleNamespace(
        collet=SimpleNamespace(id=12),
        current_rollout_id=23,
        revision=5,
        multi=SimpleNamespace(phase="WAITING_FEEDBACK", generation=2),
        content="private snapshot",
    )
    intent = {
        "id": 29,
        "kind": "adapt",
        "stage_id": 34,
        "route": {"token": "private credential"},
    }
    with caplog.at_level(logging.INFO, logger="start"):
        assert (
            Runtime().commit(
                snapshot, intent, {"secret": "private payload"}, "private fence"
            )
            is snapshot
        )
    metadata = json.loads(messages(caplog)[0].split("fields=", 1)[1])
    assert metadata == {
        "collet_id": 12,
        "rollout_id": 23,
        "revision": 5,
        "phase": "WAITING_FEEDBACK",
        "generation": 2,
        "intent_id": 29,
        "kind": "adapt",
        "stage_id": 34,
    }
    assert "private" not in "\n".join(messages(caplog))


def test_partial_capability_snapshot_does_not_require_full_runtime_state(caplog):
    snapshot = SimpleNamespace(collet=SimpleNamespace(id=12), current_rollout_id=23)
    with caplog.at_level(logging.INFO, logger="start"):
        assert Runtime().commit(snapshot, {"id": 29}, {}, "private fence") is snapshot
    metadata = json.loads(messages(caplog)[0].split("fields=", 1)[1])
    assert metadata == {"collet_id": 12, "rollout_id": 23, "intent_id": 29}


@pytest.mark.parametrize("failure", [False, True])
def test_boundary_span_times_calls_and_allowlists_metadata(
    caplog, monkeypatch, failure
):
    from agentclaw.community.core.task.context_collab import runtime_logging

    ticks = iter([1.0, 1.125])
    monkeypatch.setattr(runtime_logging, "monotonic", lambda: next(ticks))
    error = RuntimeError("private provider exception")
    with caplog.at_level(logging.INFO, logger="start"):
        try:
            with runtime_logging.runtime_span(
                "dispatch.api",
                bot_id="worker",
                metadata={
                    "product_collet_id": 17,
                    "product_rollout_id": 23,
                    "product_stage_attempt": "attempt-42",
                    "session_id": "existing-session",
                    "Authorization": "private credential",
                    "message": "private prompt",
                },
            ):
                if failure:
                    raise error
        except RuntimeError as caught:
            assert caught is error
    logs = messages(caplog)
    assert len(logs) == 2
    assert "elapsed_ms=125" in logs[-1]
    fields = json.loads(logs[-1].split("fields=", 1)[1])
    assert fields == {
        "bot_id": "worker",
        "collet_id": 17,
        "rollout_id": 23,
        "attempt": "attempt-42",
        "session_id": "existing-session",
    }
    assert logs[-1].startswith(ERROR_PREFIX if failure else PREFIX)
    assert "private" not in "\n".join(logs)


def test_failures_remain_visible_when_info_logs_are_disabled(caplog):
    with caplog.at_level(logging.ERROR, logger="start"):
        with pytest.raises(ValueError):
            Runtime().report(SimpleNamespace(stage_rollout_id=19), None)
    logs = messages(caplog)
    assert len(logs) == 1 and logs[0].startswith(ERROR_PREFIX)
    assert "state=failed" in logs[0] and "elapsed_ms=" in logs[0]


class Lookup:
    collet_id = 13

    @runtime_logged(expected=(LookupError,))
    def miss(self, stage_id, *, key):
        raise LookupError("private missing id")

    @runtime_logged(expected=(LookupError,))
    def fault(self, stage_id, *, key):
        raise ValueError("private provider fault")

    @runtime_logged(expected=(LookupError,))
    def hit(self, stage_id, *, key):
        return key


def test_expected_domain_outcome_logs_normal_prefix_and_rethrows(caplog):
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(LookupError, match="private missing id") as raised:
            Lookup().miss(7, key="private artifact id")
    assert raised.value.args[0] == "private missing id"
    record = [entry for entry in caplog.records if entry.name == "start"][-1]
    assert record.levelno == logging.INFO
    logs = messages(caplog)
    assert len(logs) == 2
    assert logs[-1].startswith(PREFIX)
    assert "state=expected" in logs[-1]
    assert "error_type=LookupError" in logs[-1]
    assert "error_site=test_runtime_logging.py:" in logs[-1]
    assert "state=failed" not in "\n".join(logs)
    assert "state=returned" not in "\n".join(logs)
    assert "private" not in "\n".join(logs)


def test_expected_declaration_preserves_success_path_and_signature_identity(caplog):
    with caplog.at_level(logging.INFO, logger="start"):
        assert Lookup().hit(7, key="private artifact id") == "private artifact id"
    assert signature(Lookup.miss) == signature(Lookup.miss.__wrapped__)


def test_expected_declaration_does_not_silence_unexpected_failures(caplog):
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(ValueError, match="private provider fault"):
            Lookup().fault(7, key="private artifact id")
    record = [entry for entry in caplog.records if entry.name == "start"][-1]
    assert record.levelno == logging.ERROR
    logs = messages(caplog)
    assert logs[-1].startswith(ERROR_PREFIX)
    assert "state=failed" in logs[-1] and "error_type=ValueError" in logs[-1]
    assert "private" not in "\n".join(logs)


def test_proxy_mode_keeps_expected_classification_and_safe_cause(caplog):
    from agentclaw.community.core.task.context_collab.runtime_logging import (
        NEW_NORMAL_PREFIX,
        new_runtime_logging,
    )

    @runtime_logged(expected=(LookupError,))
    def lookup(*, expected):
        raise LookupError(expected) from ValueError("private cause")

    with caplog.at_level(logging.INFO, logger="start"), new_runtime_logging():
        with pytest.raises(LookupError, match="private input"):
            lookup(expected="private input")

    entered, outcome = [entry for entry in caplog.records if entry.name == "start"]
    assert entered.getMessage().startswith(NEW_NORMAL_PREFIX)
    assert outcome.levelno == logging.INFO
    assert outcome.getMessage().startswith(NEW_NORMAL_PREFIX)
    assert "state=expected" in outcome.getMessage()
    assert "cause_type=ValueError" in outcome.getMessage()
    assert "private" not in caplog.text


def test_span_expected_declaration_classifies_only_listed_outcomes(caplog):
    from agentclaw.community.core.task.context_collab import runtime_logging

    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(LookupError):
            with runtime_logging.runtime_span(
                "query.lookup", expected=(LookupError,), stage_id=3
            ):
                raise LookupError("private missing id")
        with pytest.raises(RuntimeError):
            with runtime_logging.runtime_span(
                "query.lookup", expected=(LookupError,), stage_id=3
            ):
                raise RuntimeError("private provider fault")
    logs = messages(caplog)
    assert len(logs) == 4
    assert logs[1].startswith(PREFIX) and "state=expected" in logs[1]
    assert logs[3].startswith(ERROR_PREFIX) and "state=failed" in logs[3]
    assert "private" not in "\n".join(logs)


@pytest.mark.asyncio
async def test_expected_classification_covers_async_entrypoints(caplog):
    class AsyncLookup:
        collet_id = 14

        @runtime_logged(expected=(LookupError,))
        async def miss(self, stage_id):
            raise LookupError("private missing id")

    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(LookupError):
            await AsyncLookup().miss(5)
    logs = messages(caplog)
    assert logs[-1].startswith(PREFIX) and "state=expected" in logs[-1]
    assert "error_type=LookupError" in logs[-1]
    assert "private" not in "\n".join(logs)


@pytest.mark.asyncio
async def test_nested_thread_spans_keep_per_call_context_and_reset_after_failure(
    caplog,
):
    from agentclaw.community.core.task.context_collab.runtime_logging import (
        runtime_event,
        runtime_span,
    )

    def check(bot_id):
        with runtime_span("candidate.check", bot_id=bot_id):
            runtime_event("candidate.observed", content="private instructions")
            if bot_id == "bot-31":
                raise ValueError("private provider response")

    async def drive(identity):
        with runtime_span(
            "worker.drive", collet_id=identity, operation_id=f"op-{identity}"
        ):
            await asyncio.sleep(0)
            await asyncio.to_thread(check, f"bot-{identity}")

    with caplog.at_level(logging.INFO, logger="start"):
        results = await asyncio.gather(drive(31), drive(42), return_exceptions=True)
        runtime_event("outside.call")
    assert isinstance(results[0], ValueError) and results[1] is None
    observations = [log for log in messages(caplog) if "candidate.observed" in log]
    assert len(observations) == 2
    for log in observations:
        fields = json.loads(log.split("fields=", 1)[1])
        identity = fields["collet_id"]
        assert fields == {
            "collet_id": identity,
            "operation_id": f"op-{identity}",
            "bot_id": f"bot-{identity}",
        }
    assert messages(caplog)[-1].endswith("fields={}")
    assert "private" not in "\n".join(messages(caplog))


def test_safe_failure_reasons_and_wrapped_causes_are_visible_without_messages(caplog):
    from agentclaw.community.core.task.context_collab.runtime_logging import (
        runtime_failure,
        runtime_span,
    )

    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(RuntimeError):
            with runtime_span("host.execute", collet_id=7501, operation_id="op-1"):
                try:
                    raise ValueError("private credential and prompt")
                except ValueError as error:
                    runtime_failure(
                        "candidate.rejected",
                        error,
                        recoverable=True,
                        reason="runtime_mapping_unverified",
                        bot_id="bot-a",
                        payload={"reason": "private task field", "content": "private"},
                    )
                    raise RuntimeError("private wrapper") from error
    logs = [entry.getMessage() for entry in caplog.records if entry.name == "start"]
    rejected = next(log for log in logs if "candidate.rejected" in log)
    assert rejected.startswith(ERROR_PREFIX)
    assert '"reason": "runtime_mapping_unverified"' in rejected
    assert '"collet_id": 7501' in rejected
    assert "cause_type=ValueError" in logs[-1]
    assert "cause_site=test_runtime_logging.py:" in logs[-1]
    assert "private" not in "\n".join(logs)


def test_entry_logging_failure_does_not_leak_child_correlation(caplog, monkeypatch):
    from agentclaw.community.core.task.context_collab import runtime_logging

    def reject_log(*args, **kwargs):
        raise RuntimeError("logging sink unavailable")

    with caplog.at_level(logging.INFO, logger="start"):
        with runtime_logging.runtime_span("outer", collet_id=31):
            with monkeypatch.context() as patch:
                patch.setattr(runtime_logging.logger, "info", reject_log)
                with pytest.raises(RuntimeError, match="sink unavailable"):
                    with runtime_logging.runtime_span("inner", collet_id=42):
                        pytest.fail("logging failure must not enter the body")
            runtime_logging.runtime_event("after.inner")
    fields = json.loads(
        next(log for log in messages(caplog) if "after.inner" in log).split(
            "fields=", 1
        )[1]
    )
    assert fields == {"collet_id": 31}


def test_decorator_does_not_treat_freeform_reason_as_a_diagnostic_code(caplog):
    with caplog.at_level(logging.INFO, logger="start"):
        assert Runtime().reject(31, "private rejection feedback") == 31
    logs = messages(caplog)
    assert len(logs) == 2
    assert '"collet_id": 31' in logs[0]
    assert "reason" not in "\n".join(logs)
    assert "private" not in "\n".join(logs)


class OptInReasonError(RuntimeError):
    """Model an exception type that publishes a code-composed reason."""

    def __init__(self, message: str, *, collab_reason: str) -> None:
        super().__init__(message)
        self.collab_reason = collab_reason


def test_failure_span_surfaces_only_opt_in_error_reasons(caplog):
    from agentclaw.community.core.task.context_collab import runtime_logging

    plain = RuntimeError("private provider reply")
    opted_in = OptInReasonError(
        "boundary failed", collab_reason="boundary failed: status=503"
    )
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(RuntimeError):
            with runtime_logging.runtime_span("outer.boundary"):
                try:
                    raise plain
                except RuntimeError as error:
                    raise opted_in from error
    logs = messages(caplog)
    assert "error_reason=boundary failed: status=503" in logs[-1]
    assert "private" not in "\n".join(logs)


@pytest.mark.asyncio
async def test_failure_span_omits_reason_for_unmarked_provider_errors(caplog):
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(RuntimeError):
            await Runtime().advance(31, "private feedback", failure=RuntimeError("boom"))
    logs = messages(caplog)
    assert "error_reason=" not in logs[-1]
