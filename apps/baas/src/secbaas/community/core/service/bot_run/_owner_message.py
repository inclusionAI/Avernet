"""Owner message admission and ACK on one device; never enters ordinary dispatch."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from secbaas.community.api.bot_runtime import (
    BotBindingNotFoundError,
    BotChatContext,
    BotNotAvailableError,
    BotWssDispatcher,
    NoActiveDevicesError,
    NoDevicesFoundError,
    OwnerMessageService,
    OwnerMessageUnconfirmedError,
    WsConnectionInfo,
)
from secbaas.community.core.repository.bot_run import BotRunRepository
from secbaas.community.logger import get_logger
from secbaas.community.spi.bot.engine_adapter import BotEngineAdapter

from ._async_chat_client import AsyncChatClient
from ._async_chat_client_transport import ChatTransport
from ._async_session_client import AsyncSessionClient
from ._baas_service import BaasBotServiceConfig
from ._binding_resolver import BotBindingResolver
from ._bot_run_utils import BAAS_DEVICE_PROVIDERS, parse_bot_id, plan_session_id
from ._chat_errors import NotConnectedError, RequestNotSentError
from ._engine_adapter_registry import BotEngineAdapterRegistry

logger = get_logger("core-bot-run")


@dataclass(frozen=True, slots=True)
class _Route:
    bot_uuid: str
    binding_id: int | None
    device_provider: str
    engine_type: str
    conn: WsConnectionInfo
    adapter: BotEngineAdapter
    session_base_url: str

    @property
    def identity(self) -> tuple[object, ...]:
        # Refreshes may mint a new token; the selected binding and endpoint must not change.
        return (
            self.bot_uuid,
            self.binding_id,
            self.device_provider,
            self.engine_type,
            self.conn.device_uuid,
            self.conn.device_id,
            self.conn.target,
            self.conn.ws_url,
        )


@dataclass(slots=True)
class _SendAttempt:
    started: bool = False


class DevicePinnedOwnerMessageService(OwnerMessageService):
    def __init__(
        self,
        *,
        binding_resolver: BotBindingResolver,
        run_repository: BotRunRepository,
        wss_dispatcher: BotWssDispatcher,
        adapters: BotEngineAdapterRegistry,
        config: BaasBotServiceConfig,
        transport_factory: Callable[[str, dict[str, str]], ChatTransport],
        result_timeout: float,
    ) -> None:
        self._binding_resolver = binding_resolver
        self._run_repository = run_repository
        self._wss_dispatcher = wss_dispatcher
        self._adapters = adapters
        self._config = config
        self._transport_factory = transport_factory
        self._result_timeout = result_timeout
        self._in_flight: set[asyncio.Task[None]] = set()

    async def deliver(
        self,
        *,
        bot_id: str,
        expected_device_id: str,
        lifecycle_stage: str,
        session_id: str | None,
        message_id: str | None,
        message: str,
        context: BotChatContext,
    ) -> tuple[str, str]:
        bare_bot, owner = parse_bot_id(bot_id)
        if not all((bare_bot, owner, context.tenant, expected_device_id)):
            raise BotNotAvailableError(
                bot_id, "Exact bot, owner, tenant and device required"
            )
        if lifecycle_stage not in ("online", "verify", "draft"):
            raise BotNotAvailableError(bot_id, "One supported lifecycle stage required")
        if session_id is not None and not session_id.strip():
            raise BotNotAvailableError(bot_id, "Invalid explicit session ID")

        run_id = message_id or str(uuid.uuid4())

        async def resolve_route() -> _Route:
            return await self._resolve_route(
                bot_id=bot_id,
                bare_bot=bare_bot,
                owner=owner,
                tenant=context.tenant,
                lifecycle_stage=lifecycle_stage,
                expected_device_id=expected_device_id,
            )

        async with asyncio.timeout(self._config.request_timeout) as deadline:
            if await asyncio.to_thread(self._run_repository.get_by_run_id, run_id):
                # A prior run may have been sent; do not return idempotent success.
                raise BotNotAvailableError(bot_id, "Message ID already used")
            route = await resolve_route()
            # The repository's unique run ID also rejects concurrent duplicates.
            await asyncio.to_thread(
                self._run_repository.insert_run,
                run_id=run_id,
                bot_id=bot_id,
                api_key_prefix=context.api_key_prefix,
                message_long=message,
                metadata={
                    "expected_device_id": expected_device_id,
                    "bot_options": {"lifecycle_stage": lifecycle_stage},
                    "sender_options": {"from": "owner"},
                    "session_id": session_id,
                    "tenant": context.tenant,
                    "app_id": context.app_id,
                    "app_type": context.app_type,
                },
            )
            try:
                session_id = await self._prepare_session(
                    route, bare_bot, owner, run_id, existing_id=session_id
                )
                await asyncio.to_thread(
                    self._run_repository.update_session_id, run_id, session_id
                )
            except (Exception, asyncio.CancelledError):
                await self._record_failure(run_id)
                raise

            attempt = _SendAttempt()
            ack = asyncio.get_running_loop().create_future()
            task = asyncio.create_task(
                self._send_on_route(
                    route=route,
                    resolve_route=resolve_route,
                    bot_id=bot_id,
                    run_id=run_id,
                    session_id=session_id,
                    message=message,
                    context=context,
                    ack=ack,
                    attempt=attempt,
                )
            )
            self._in_flight.add(task)
            task.add_done_callback(self._in_flight.discard)
            try:
                await ack
            except asyncio.CancelledError as exc:
                if ack.done() and not ack.cancelled() and ack.exception() is None:
                    # A deadline racing an already-observed ACK cannot undo it.
                    # Keep the connection open for the acknowledged run.
                    if deadline.expired():
                        return run_id, session_id
                    raise
                # Do not let a timed-out HTTP call enter chat.send later.
                task.cancel()
                if deadline.expired() and attempt.started:
                    raise OwnerMessageUnconfirmedError(timed_out=True) from exc
                raise

        return run_id, session_id

    async def _send_on_route(
        self,
        *,
        route: _Route,
        resolve_route: Callable[[], Awaitable[_Route]],
        bot_id: str,
        run_id: str,
        session_id: str,
        message: str,
        context: BotChatContext,
        ack: asyncio.Future[None],
        attempt: _SendAttempt,
    ) -> None:
        client: AsyncChatClient | None = None
        try:
            expected_route_identity = route.identity
            client = AsyncChatClient(
                transport=self._transport_factory(
                    route.conn.ws_url, {"x-proxypass-token": route.conn.token}
                ),
                max_retries=0,
            )
            await client.connect()
            await asyncio.to_thread(
                self._run_repository.update_status, run_id, "RUNNING"
            )
            final_route = await resolve_route()
            if final_route.identity != expected_route_identity:
                raise BotNotAvailableError(bot_id, "Pinned device route changed")
            if ack.cancelled():
                raise asyncio.CancelledError
            chat_metadata: dict[str, Any] = {
                "biz_task_id": run_id,
                "biz_scene": "default",
                "sender_options": {"from": "owner"},
            }
            # The HTTP response waits only for ACK; retain this same connection
            # until terminal events arrive. Some engines cancel on disconnect.
            attempt.started = True
            content, _ = await client.send_message(
                message=message,
                session_key=session_id,
                timeout=self._result_timeout,
                auth_token=context.build_auth_token(),
                app_id=context.app_id,
                chat_metadata=chat_metadata,
                on_accepted=lambda: _acknowledge(ack),
            )
            await asyncio.to_thread(
                self._run_repository.update_result,
                run_id=run_id,
                content_long=content,
                extra={"session_id": session_id},
            )
        except asyncio.CancelledError:
            ack.cancel()
            await self._record_failure(run_id)
            raise
        except Exception as exc:
            if not ack.done():
                if attempt.started and not isinstance(
                    exc, (RequestNotSentError, NotConnectedError)
                ):
                    error = OwnerMessageUnconfirmedError(
                        timed_out=isinstance(exc, TimeoutError)
                    )
                    error.__cause__ = exc
                    ack.set_exception(error)
                else:
                    attempt.started = False
                    ack.set_exception(exc)
            elif not ack.cancelled():
                # HTTP 200 is an ACK, not proof that the background run or its DB update succeeded.
                logger.exception("Pinned owner run failed after ACK: run_id=%s", run_id)
            await self._record_failure(run_id)
        finally:
            if client is not None:
                try:
                    await client.close()
                except Exception:
                    logger.exception("Failed to close pinned WS: run_id=%s", run_id)

    async def _record_failure(self, run_id: str) -> None:
        try:
            await asyncio.to_thread(
                self._run_repository.update_error,
                run_id,
                "Owner delivery/run did not complete",
            )
        except Exception:
            logger.exception(
                "Failed to record owner delivery failure: run_id=%s", run_id
            )

    async def _resolve_route(
        self,
        *,
        bot_id: str,
        bare_bot: str,
        owner: str,
        tenant: str,
        lifecycle_stage: str,
        expected_device_id: str,
    ) -> _Route:
        binding = await self._binding_resolver.resolve_binding(
            bot_id=bot_id, metadata={}, lifecycle_stage=lifecycle_stage
        )
        if binding is None:
            raise BotBindingNotFoundError(bot_id)
        if (binding.bot_id, binding.entity_id) != (bare_bot, owner):
            raise BotNotAvailableError(bot_id, "Unexpected bot binding identity")
        if binding.bot_type != "service" and lifecycle_stage != "online":
            # Backend returns the personal binding regardless of stage.
            raise BotNotAvailableError(bot_id, "Personal Bots use the online stage")
        if binding.engine_type != "openclaw":
            raise BotNotAvailableError(
                bot_id, "Owner delivery requires an OpenClaw binding"
            )
        if (
            binding.device_provider not in BAAS_DEVICE_PROVIDERS
            or not binding.device_id
        ):
            raise BotNotAvailableError(
                bot_id, "Binding does not support exact-device routing"
            )
        if not self._adapters.has(binding.engine_type):
            raise BotNotAvailableError(bot_id, "Unsupported engine for owner delivery")
        adapter = self._adapters.get(binding.engine_type)
        path = adapter.ws_path()
        try:
            conn = await self._wss_dispatcher.dispatch_bot_ws_conn_info(
                bot_uuid=binding.device_id,
                tenant=tenant,
                port=self._config.adapter_port,
                path=path,
                device_uuid=expected_device_id,
            )
        except (NoDevicesFoundError, NoActiveDevicesError) as exc:
            raise BotNotAvailableError(
                bot_id, "Expected device is not an active bot member"
            ) from exc
        if (
            conn.device_uuid != expected_device_id
            or not conn.device_id
            or not conn.target
        ):
            raise BotNotAvailableError(bot_id, "Expected device was not resolved")
        ws_url = urlsplit(conn.ws_url)
        target_path = f"/proxypass/{conn.target}"
        # Selecting a row is not enough: some providers return a shared direct
        # endpoint (e.g. a fixed localhost port) regardless of provider device ID.
        if (
            ws_url.scheme != "wss"
            or not ws_url.hostname
            or ws_url.username is not None
            or ws_url.query
            or ws_url.fragment
            or not conn.token.strip()
            or not re.fullmatch(r"[A-Za-z0-9._@-]+:[0-9]+", conn.target)
            or not path.startswith("/")
            or ws_url.path != f"{target_path}{path}"
        ):
            raise BotNotAvailableError(bot_id, "No device-addressed WSS proxy route")
        session_base = urlunsplit(("https", ws_url.netloc, target_path, "", ""))
        return _Route(
            bot_uuid=binding.device_id,
            binding_id=binding.binding_id,
            device_provider=binding.device_provider,
            engine_type=binding.engine_type,
            conn=conn,
            adapter=adapter,
            session_base_url=session_base,
        )

    async def _prepare_session(
        self,
        route: _Route,
        bare_bot: str,
        owner: str,
        run_id: str,
        *,
        existing_id: str | None,
    ) -> str:
        async with AsyncSessionClient(
            base_url=route.session_base_url,
            headers={"x-proxypass-token": route.conn.token},
            timeout=self._config.request_timeout,
            follow_redirects=False,
        ) as session_client:
            if existing_id is not None:
                session = await session_client.get_session(
                    existing_id, route.engine_type
                )
                if session.id != existing_id:
                    raise BotNotAvailableError(
                        bare_bot, "Pinned session ID did not match"
                    )
                return existing_id

            planned = plan_session_id(
                tc_bot_id=bare_bot, user_id=owner, run_id=run_id, adapter=route.adapter
            )
            session_id, _ = await route.adapter.create_adapter_session(
                session_client=session_client,
                planned_id=planned,
                user_id=owner,
                metadata={"sender_options": {"from": "owner"}},
                bot_id=bare_bot,
                session_pending=True,
            )
        if not session_id or not session_id.strip():
            raise BotNotAvailableError(
                bare_bot, "Pinned device did not establish a session"
            )
        return session_id


def _acknowledge(ack: asyncio.Future[None]) -> None:
    if not ack.done():
        ack.set_result(None)
