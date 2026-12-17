"""Legacy PUT /api/cron/{task_id} boundary tests for the idempotent no-op path.

The rework loop degrades the adapter's deterministic "No fields to update"
rejection (empty-body / recognized-null-field updates) into an idempotent
success. These tests pin the HTTP-boundary contract the auto-review asked
for:

1. a no-op update is answered ``success=True`` and never logged at ERROR
   level (that ERROR log was the original online-error noise);
2. an adapter 400 that must NOT be degraded (request body carrying
   unrecognized/typo'd keys) still surfaces as ``success=False`` with the
   adapter's HTTP status code — again without an ERROR-level log;
3. an adapter 5xx is a runtime-side true positive: it keeps the ERROR log
   and the historical ``error_code=500`` semantics instead of being
   downgraded to a WARNING with the raw adapter status (patrol P2 — the
   noise reduction must not mask real positive alarms).
"""

from __future__ import annotations

import logging

import pytest
from starlette.requests import Request

from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.core.cron.errors import CronRelayError  # noqa: F401
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterHTTPStatusError,
)


def _user() -> AuthenticatedUser:
    return AuthenticatedUser(
        id="u001",
        staffId="u001",
        nickName="Test User",
        operatorName="Test User",
    )


def _json_request(body: bytes) -> Request:
    """A real Starlette ``Request`` carrying ``body`` — ``request.json()``
    parses for real, so the handler runs against the actual body bytes.

    ``scope["app"]`` carries a minimal app-state (no DI injector): the
    collaborator interceptor runs its owner-self fast path without
    resolving services through the composition root."""
    from types import SimpleNamespace

    scope = {
        "type": "http",
        "method": "PUT",
        "path": "/api/cron/task_001",
        "headers": [(b"content-type", b"application/json")],
        "query_string": b"",
        "app": SimpleNamespace(state=SimpleNamespace()),
    }

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


class _NoopCronService:
    """update_cron seam answering the rework loop's idempotent no-op result
    (success + current record + adapter message)."""

    def __init__(self, record: dict):
        self._record = record
        self.last_call_kwargs: dict = {}

    async def update_cron(self, **kwargs):
        self.last_call_kwargs = dict(kwargs)
        return {
            "success": True,
            "data": dict(self._record),
            "message": "No fields to update",
            "error_code": 200,
            "failed_targets": [],
        }


class _RejectingCronService:
    """update_cron seam that re-raises the adapter's no-fields rejection —
    what the service does when the body carries unrecognized/typo'd keys."""

    def __init__(self, exc: DeviceAdapterHTTPStatusError):
        self._exc = exc
        self.last_call_kwargs: dict = {}

    async def update_cron(self, **kwargs):
        self.last_call_kwargs = dict(kwargs)
        raise self._exc


class _PassBotService:
    """The slice of ``BotServiceProtocol`` ``_resolve_user_identity`` needs
    when no owner_id is supplied (owner-self view: no bot lookup happens)."""

    def get_bot(self, bot_id, user_id):
        raise AssertionError("bot lookup must not run in the owner-self view")


def _invoke(service, body_bytes: bytes):
    from agentclaw.community.adapters.http.cron.router import update_cron

    return update_cron(
        task_id="task_001",
        request=_json_request(body_bytes),
        bot_id="bot_test",
        owner_id=None,
        runtime_stage="draft",
        device_uuid=None,
        operator_id=None,
        user=_user(),
        service=service,
        bot_service=_PassBotService(),
    )


@pytest.mark.asyncio
async def test_legacy_put_noop_update_returns_success_without_error_log(caplog):
    """An empty-body PUT is answered as an idempotent success carrying the
    current record, and never logged at ERROR level."""
    record = {"task_id": "task_001", "name": "Daily", "enabled": True}
    service = _NoopCronService(record)

    with caplog.at_level(logging.WARNING, logger="start"):
        response = await _invoke(service, b"{}")

    assert response.success is True
    assert response.error_code == 200
    assert response.message == "No fields to update"
    assert response.data == record
    assert service.last_call_kwargs["body"] == {}
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.asyncio
async def test_legacy_put_unrecognized_keys_rejection_keeps_status_without_error_log(caplog):
    """A body whose keys are all unrecognized/typo'd is a client-side key
    error: the adapter 400 must surface (success=False, adapter status
    preserved) — without an ERROR-level log reintroducing online noise."""
    exc = DeviceAdapterHTTPStatusError(400, '{"detail":"No fields to update"}')
    service = _RejectingCronService(exc)

    with caplog.at_level(logging.WARNING, logger="start"):
        response = await _invoke(service, b'{"modle": "typo-key"}')

    assert response.success is False
    assert response.error_code == 400
    assert "No fields to update" in response.message
    assert service.last_call_kwargs["body"] == {"modle": "typo-key"}
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.asyncio
async def test_legacy_put_adapter_5xx_keeps_error_log_and_500_code(caplog):
    """An adapter 500/502 on update is a runtime-side true positive, not a
    client-visible deterministic rejection: it must keep the ERROR log and
    the historical ``error_code=500`` (not be rewritten to the raw adapter
    status at WARNING level) so noise reduction does not mask real alarms."""
    exc = DeviceAdapterHTTPStatusError(502, '{"detail":"adapter boom"}')
    service = _RejectingCronService(exc)

    with caplog.at_level(logging.WARNING, logger="start"):
        response = await _invoke(service, b'{"name": "Daily"}')

    assert response.success is False
    assert response.error_code == 500
    assert "adapter boom" in response.message
    error_records = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert error_records, "adapter 5xx must stay an ERROR-level log"
    assert any("[update_cron]" in r.getMessage() for r in error_records)
