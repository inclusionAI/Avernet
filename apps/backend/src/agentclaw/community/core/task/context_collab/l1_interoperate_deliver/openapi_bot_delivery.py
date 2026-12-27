"""L1 BaaS Open-API Bot delivery contract and direct implementation.

This module owns the Product Runtime's outbound Bot delivery seam.  It is
deliberately independent from the older task-runner client stack: the Product
Profile lifecycle dispatches through this L1 port, while configuration remains
outside the layer and is supplied by the composition root.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable
from urllib.parse import quote
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentclaw.community.log import get_logger

from ..runtime_logging import runtime_error_site, runtime_logged

logger = get_logger()

_SEND_RETRIES = 3
_SEND_RETRY_DELAY = 1.0


def _wrapped_http_error(exc: BaseException) -> httpx.HTTPError | None:
    """Locate the transport failure an intermediate layer re-raised.

    Deployments may patch the HTTP client and re-raise transport failures as
    wrapper types that do not subclass ``httpx.HTTPError``; the real failure
    survives on the explicit cause chain. Walk that chain with a cycle guard
    so a ``from``-linked ``httpx`` failure is still recognized, while wrapper
    types without an ``httpx`` cause are left to the caller.
    """
    cause = exc.__cause__
    seen: set[int] = set()
    while isinstance(cause, BaseException) and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, httpx.HTTPError):
            return cause
        cause = cause.__cause__
    return None


@dataclass(frozen=True)
class BotSendResult:
    """The real BaaS run and session handles returned by a message dispatch."""

    run_id: str
    session_id: str | None = None


class BotSessionRuntimeStatus(BaseModel):
    """One run-scoped live runtime observation returned by BaaS."""

    model_config = ConfigDict(extra="forbid", strict=True)

    session_id: str
    found: bool
    run_id: str | None = None
    state: Literal["starting", "running", "final", "error", "aborted"] | None = None
    started_at: int | None = Field(default=None, ge=0)
    last_event_seq: int | None = Field(default=None, ge=0)
    reason: str | None = None

    @model_validator(mode="after")
    def validate_observation(self) -> "BotSessionRuntimeStatus":
        if self.found and (
            not self.run_id
            or self.state is None
            or self.started_at is None
            or self.last_event_seq is None
        ):
            raise ValueError(
                "A found runtime requires run identity, state and sequence"
            )
        if not self.found and not self.reason:
            raise ValueError("A missing observation requires a reason")
        return self


class OpenApiBotError(RuntimeError):
    """A BaaS Open-API delivery operation failed at its external boundary.

    Messages are stable, code-composed diagnostics — status codes and
    enumerated operation names only, never provider response or input text —
    so they are published as ``collab_reason`` for the collaboration failure
    logs. Raise sites holding extra structured detail may supply their own
    ``collab_reason``; it must follow the same composition rules.
    """

    def __init__(
        self,
        message: str,
        *,
        collab_reason: str | None = None,
        timed_out: bool = False,
    ) -> None:
        super().__init__(message)
        self.collab_reason = collab_reason if collab_reason is not None else message
        # Explicit transport-timeout fact for callers that must distinguish a
        # bounded provider timeout from an arbitrary delivery failure.
        self.timed_out = bool(timed_out)


@runtime_checkable
class OpenApiBotDeliveryPort(Protocol):
    """The L1 runtime delivery contract used by the Product Rollout path."""

    async def send_message(
        self,
        *,
        bot_id: str,
        message: str,
        metadata: dict[str, Any],
        message_id: str | None = None,
    ) -> BotSendResult:
        """Send a new keyed message; metadata.session_id targets an existing session.

        Omitting session_id requests a fresh session. A continuation still uses a
        new message/run identity; provider idempotency retains the reserved key.
        When the caller omits message_id, delivery reserves a fresh key for this
        call. All in-call send retries must reuse that key and the same payload.
        """
        ...

    async def get_run(self, run_id: str) -> dict[str, Any]: ...

    async def get_session_runtime_status(
        self,
        session_id: str,
        *,
        bot_id: str | None = None,
        lifecycle_stage: str | None = None,
    ) -> BotSessionRuntimeStatus: ...

    async def get_session_messages(
        self,
        session_id: str,
        *,
        limit: int = 50,
        bot_id: str | None = None,
        lifecycle_stage: str | None = None,
    ) -> list[Any]: ...

    async def cancel_run(self, run_id: str) -> None: ...

    async def send_and_wait_async(
        self,
        *,
        bot_id: str,
        message: str,
        metadata: dict[str, Any] | None = None,
        timeout: float = 180.0,
        poll_interval: float = 2.0,
    ) -> dict[str, Any]: ...


class L1OpenApiBotDelivery(OpenApiBotDeliveryPort):
    """Direct BaaS Open-API implementation of the L1 Bot delivery port.

    The deployment pre-authorizes the configured API key for its Product Bot
    candidates.  This implementation therefore does not use browser-only
    allowed-bot grant endpoints, and it exposes only the runtime operations
    required by Product rollout recovery.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | Callable[[], str],
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if (
            not base_url.strip()
            or not (isinstance(api_key, str) or callable(api_key))
            or (isinstance(api_key, str) and not api_key.strip())
        ):
            raise OpenApiBotError(
                "BaaS Open-API delivery requires base_url and api_key"
            )
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._transport = transport

    @property
    def base_url(self) -> str:
        return self._base_url

    def _headers(self) -> dict[str, str]:
        if callable(self._api_key):
            api_key = self._api_key()
        else:
            api_key = self._api_key
        if (
            not isinstance(api_key, str)
            or not api_key
            or any(not 33 <= ord(c) <= 126 for c in api_key)
        ):
            raise OpenApiBotError(
                "BaaS Open-API credential must be a non-empty bare token"
            )
        return {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> httpx.Response:
        # Credential backends may block; resolve off-loop and only at I/O time.
        # A failed lookup is not cached, so the next request can recover.
        headers = (
            await asyncio.to_thread(self._headers)
            if callable(self._api_key)
            else self._headers()
        )
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                headers=headers,
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                return await client.request(method, path, params=params, json=json)
        except httpx.HTTPError as exc:
            raise OpenApiBotError(
                "BaaS Open-API transport failed",
                collab_reason=f"BaaS Open-API transport failed: {type(exc).__name__}",
                timed_out=isinstance(exc, httpx.TimeoutException),
            ) from exc
        except Exception as exc:
            # A patched client re-raises transport failures as its own wrapper
            # type with the real ``httpx`` failure on the cause chain. Restore
            # the port contract so callers and retry policies keep seeing
            # OpenApiBotError; non-transport failures propagate unchanged.
            transport = _wrapped_http_error(exc)
            if transport is not None:
                raise OpenApiBotError(
                    "BaaS Open-API transport failed",
                    collab_reason=(
                        f"BaaS Open-API transport failed: {type(transport).__name__}"
                    ),
                    timed_out=isinstance(transport, httpx.TimeoutException),
                ) from transport
            raise

    @staticmethod
    def _map_status(response: httpx.Response) -> None:
        status = response.status_code
        if status in (401, 403):
            raise OpenApiBotError(f"BaaS Open-API authorization failed: {status}")
        if status == 429:
            raise OpenApiBotError("BaaS Open-API rate limit")
        if 400 <= status < 500:
            raise OpenApiBotError(f"BaaS Open-API bad request: {status}")
        if status >= 500:
            raise OpenApiBotError(f"BaaS Open-API server error: {status}")

    @staticmethod
    def _json_object(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise OpenApiBotError("BaaS Open-API response is not valid JSON") from exc
        if not isinstance(payload, dict):
            raise OpenApiBotError("BaaS Open-API response must be a JSON object")
        return payload

    @staticmethod
    def _data_object(payload: dict[str, Any], operation: str) -> dict[str, Any]:
        code = payload.get("code")
        if code is not None and code != 0:
            # Only the structured rejection code joins the message; the BaaS
            # reply text stays out of diagnostics.
            rejection = f"{operation} was rejected by BaaS"
            if isinstance(code, (int, float)):
                rejection = f"{rejection} (code={code})"
            raise OpenApiBotError(rejection)
        data = payload.get("data")
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise OpenApiBotError(f"{operation} response data must be a JSON object")
        return data

    @runtime_logged
    async def send_message(
        self,
        *,
        bot_id: str,
        message: str,
        metadata: dict[str, Any],
        message_id: str | None = None,
    ) -> BotSendResult:
        """Submit one keyed message, with at most three retries on send errors."""

        if not bot_id.strip() or not message.strip():
            raise OpenApiBotError("Bot delivery requires bot_id and message")
        body: dict[str, Any] = {
            "bot_id": bot_id,
            "message": message,
            "metadata": deepcopy(metadata),
        }
        if message_id is not None and not message_id.strip():
            raise OpenApiBotError("Bot delivery message_id must be non-empty")
        # Reserve once, before IO: a lost response must not create a second run.
        message_id = message_id if message_id is not None else str(uuid4())
        body["message_id"] = message_id
        logger.info(
            "l1.openapi_bot.delivery.start bot_id=%s base_url=%s message_id=%s",
            bot_id,
            self._base_url,
            message_id,
        )
        attempt = 0
        while True:
            attempt += 1
            started = time.monotonic()
            try:
                return await self._send_message_once(body)
            except OpenApiBotError as error:
                retrying = attempt <= _SEND_RETRIES
                logger.error(
                    "CONTEXT_COLLAB_ERROR, l1.openapi_bot.delivery.failed "
                    "bot_id=%s message_id=%s attempt=%d max_attempts=%d "
                    "retrying=%s elapsed_ms=%d error_type=%s error_site=%s "
                    "error_reason=%s",
                    bot_id,
                    message_id,
                    attempt,
                    _SEND_RETRIES + 1,
                    retrying,
                    int((time.monotonic() - started) * 1000),
                    type(error).__name__,
                    runtime_error_site(error),
                    error.collab_reason,
                )
                if not retrying:
                    raise
                await asyncio.sleep(_SEND_RETRY_DELAY)

    async def _send_message_once(self, body: dict[str, Any]) -> BotSendResult:
        response = await self._request(
            "POST",
            "/openapi/v1/messages",
            json=body,
        )
        self._map_status(response)
        payload = self._json_object(response)
        data = self._data_object(payload, "send_message")
        returned_message_id = data.get("message_id")
        if not isinstance(returned_message_id, str) or not returned_message_id.strip():
            raise OpenApiBotError("Bot delivery returned no run/message id")
        session_id = data.get("session_id")
        if session_id is not None and (
            not isinstance(session_id, str) or not session_id.strip()
        ):
            raise OpenApiBotError("Bot delivery returned an invalid session id")
        logger.info(
            "l1.openapi_bot.delivery.delivered run_id=%s session_set=%s",
            returned_message_id,
            bool(session_id),
        )
        return BotSendResult(
            run_id=returned_message_id,
            session_id=session_id,
        )

    @runtime_logged
    async def get_run(self, run_id: str) -> dict[str, Any]:
        """Read one BaaS run through ``GET /openapi/v1/messages/{run_id}```."""

        if not run_id.strip():
            raise OpenApiBotError("BaaS run id must be non-empty")
        response = await self._request(
            "GET", f"/openapi/v1/messages/{quote(run_id, safe='')}"
        )
        self._map_status(response)
        payload = self._json_object(response)
        return self._data_object(payload, "get_run")

    @runtime_logged
    async def get_session_runtime_status(
        self,
        session_id: str,
        *,
        bot_id: str | None = None,
        lifecycle_stage: str | None = None,
    ) -> BotSessionRuntimeStatus:
        """Observe a run-scoped Bot session through the BaaS runtime status API."""

        if not session_id.strip():
            raise OpenApiBotError("BaaS session id must be non-empty")
        params: dict[str, str] = {"session_id": session_id}
        if bot_id:
            params["bot_id"] = bot_id
        if lifecycle_stage:
            params["lifecycle_stage"] = lifecycle_stage
        response = await self._request(
            "GET", "/openapi/v1/sessions/runtime/status", params=params
        )
        self._map_status(response)
        payload = self._json_object(response)
        data = self._data_object(payload, "runtime_status")
        try:
            observation = BotSessionRuntimeStatus.model_validate(data)
        except ValueError as exc:
            raise OpenApiBotError(
                "BaaS returned an invalid runtime observation"
            ) from exc
        if observation.session_id != session_id:
            raise OpenApiBotError("BaaS runtime observation session mismatch")
        logger.info(
            "l1.openapi_bot.delivery.observed session_id=%s found=%s state=%s",
            session_id,
            observation.found,
            observation.state,
        )
        return observation

    @runtime_logged
    async def get_session_messages(
        self,
        session_id: str,
        *,
        limit: int = 50,
        bot_id: str | None = None,
        lifecycle_stage: str | None = None,
    ) -> list[Any]:
        """Read a dispatched session through ``GET /openapi/v1/sessions/{id}/messages``."""

        if not session_id.strip():
            raise OpenApiBotError("BaaS session id must be non-empty")
        try:
            clamped = max(1, min(1000, int(limit)))
        except (TypeError, ValueError):
            clamped = 50
        params: dict[str, Any] = {"limit": clamped}
        if bot_id:
            params["bot_id"] = bot_id
        if lifecycle_stage:
            params["lifecycle_stage"] = lifecycle_stage
        path = f"/openapi/v1/sessions/{quote(session_id, safe='')}/messages"
        response = await self._request("GET", path, params=params)
        self._map_status(response)
        payload = self._json_object(response)
        data = self._data_object(payload, "get_session_messages")
        messages = data.get("messages") or []
        if not isinstance(messages, list):
            raise OpenApiBotError("BaaS session messages must be a JSON array")
        return messages

    @runtime_logged
    async def cancel_run(self, run_id: str) -> None:
        """Request termination through ``POST /openapi/v1/runs/{run_id}/abort``."""

        if not run_id.strip():
            raise OpenApiBotError("BaaS run id must be non-empty")
        path = f"/openapi/v1/runs/{quote(run_id, safe='')}/abort"
        response = await self._request("POST", path)
        self._map_status(response)
        payload = self._json_object(response)
        data = self._data_object(payload, "cancel_run")
        if data.get("ok") is not True:
            raise OpenApiBotError("BaaS did not accept the run cancellation")

    async def send_and_wait_async(
        self,
        *,
        bot_id: str,
        message: str,
        metadata: dict[str, Any] | None = None,
        timeout: float = 180.0,
        poll_interval: float = 2.0,
    ) -> dict[str, Any]:
        """Send one message and poll its BaaS run until a terminal state."""

        sent = await self.send_message(
            bot_id=bot_id,
            message=message,
            metadata=metadata or {},
        )
        deadline = time.monotonic() + timeout
        while True:
            run = await self.get_run(sent.run_id)
            status = str(run.get("status") or "").upper()
            if status in ("COMPLETED", "FAILED"):
                return run
            if time.monotonic() >= deadline:
                raise OpenApiBotError(
                    f"BaaS run {sent.run_id} did not finish within {timeout}s"
                )
            await asyncio.sleep(poll_interval)
