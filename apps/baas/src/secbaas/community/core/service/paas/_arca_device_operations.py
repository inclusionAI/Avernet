"""Connected device operations shared by the Arca PaaS adapter."""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from datetime import datetime
from logging import Logger
from typing import TYPE_CHECKING, Any

from secbaas.community.api.bot_runtime import HttpConnectionInfo, WsConnectionInfo
from secbaas.community.api.device_manage import (
    ArcaCredentials,
    ArcaDeviceInfo,
    CommandResult,
    ErrorCode,
    OutBoundOperationRule,
    OutBoundOperationRuleUpdatedMode,
    PaasError,
)
from secbaas.community.spi.sandbox.arca import (
    ArcaSandboxConnectionError,
    ArcaSandboxNotFoundError,
    ArcaSandboxPlugin,
    ArcaSandboxTimeoutError,
)

from ._paas_service import PaasService

if TYPE_CHECKING:
    from secbaas.community.spi.sandbox.arca import ArcaSandbox


class ArcaDeviceOperations(PaasService):
    """Commands, inspection, outbound rules and transport for an Arca device."""

    _credentials: ArcaCredentials
    _arca_sandbox_plugin: ArcaSandboxPlugin
    _logger: Logger

    @abstractmethod
    def _translate_error(self, error: Exception, default_code: ErrorCode) -> PaasError:
        """Translate an operation-specific provider failure."""

    async def execute_command(
        self,
        paas_device_id: str,
        cmd: str,
        env: dict[str, str] | None = None,
        timeout_seconds: int = 30,
    ) -> CommandResult:
        """Execute command using SDK terminal.

        Args:
            paas_device_id: Arca sandbox_id.
            cmd: Command string to execute.
            env: Command execution context (environment variables), optional.
            timeout_seconds: Maximum execution time in seconds (default: 30).

        Returns:
            Unified CommandResult with execution output (includes env echo back).

        Raises:
            PaasError: With DEVICE_NOT_FOUND, PLATFORM_UNAVAILABLE or
                DEVICE_UNAVAILABLE when the sandbox cannot be connected —
                the command is never dispatched (a provider-confirmed
                connection failure stays DEVICE_CONNECTION_FAILED).
                Command-phase failures keep the command classification
                (COMMAND_TIMEOUT or COMMAND_FAILED, or the shared
                translator's specialized codes).
        """
        return await asyncio.to_thread(
            self._execute_command_sync, paas_device_id, cmd, env, timeout_seconds
        )

    def _connect_device(self, paas_device_id: str) -> ArcaSandbox:
        try:
            return self._arca_sandbox_plugin.connect_sync_sandbox(paas_device_id)
        except ArcaSandboxConnectionError as exc:
            if exc.sandbox_id != paas_device_id:
                raise
            raise PaasError(
                ErrorCode.DEVICE_CONNECTION_FAILED,
                "Physical provider confirmed this sandbox could not be connected",
                exc,
            ) from exc

    def _execute_command_sync(
        self,
        paas_device_id: str,
        cmd: str,
        env: dict[str, str] | None,
        timeout_seconds: int,
    ) -> CommandResult:
        """Synchronous implementation of execute_command for use in to_thread()."""
        # The connect phase runs before the command is dispatched, so a
        # failure here proves the command never ran: it must surface as a
        # connection/availability failure, never as a command failure
        # (COMMAND_FAILED/COMMAND_TIMEOUT describe the command itself).
        # Unconfirmed connect errors default to DEVICE_UNAVAILABLE, the
        # same non-command default the sibling operations (get_device_info,
        # update_outbound_operation_rule) use; the explicit timeout branch
        # keeps _translate_error from mislabeling them DEVICE_CREATION_FAILED.
        try:
            sandbox = self._connect_device(paas_device_id)
        except PaasError:
            raise
        except ArcaSandboxTimeoutError as e:
            raise PaasError(
                ErrorCode.DEVICE_UNAVAILABLE,
                f"Sandbox connection timed out: {e}",
                e,
            )
        except Exception as e:
            raise self._translate_error(e, ErrorCode.DEVICE_UNAVAILABLE)

        try:
            result = sandbox.exec_command(
                cmd=cmd,
                timeout_in_millis=timeout_seconds * 1000,
                envs=env,
            )
            return CommandResult(
                exit_code=result.exit_code,
                stdout=result.stdout if hasattr(result, "stdout") else "",
                stderr=result.stderr if hasattr(result, "stderr") else "",
                execution_time_ms=int(result.elapsed_time)
                if hasattr(result, "elapsed_time")
                else 0,
                command=cmd,
                env=env,
            )
        except PaasError:
            raise
        except ArcaSandboxTimeoutError as e:
            raise PaasError(ErrorCode.COMMAND_TIMEOUT, str(e), e)
        except Exception as e:
            raise self._translate_error(e, ErrorCode.COMMAND_FAILED)

    async def get_device_info(self, paas_device_id: str) -> ArcaDeviceInfo:
        """Get Arca device info by sandbox_id.

        Args:
            paas_device_id: Arca sandbox_id to query.

        Returns:
            ArcaDeviceInfo with full sandbox details from SDK.

        Raises:
            PaasError: With DEVICE_NOT_FOUND if sandbox doesn't exist.
                        With DEVICE_UNAVAILABLE on unexpected errors
                        (e.g. local OS or transport failures).
        """
        return await asyncio.to_thread(self._get_device_info_sync, paas_device_id)

    def _get_device_info_sync(self, paas_device_id: str) -> ArcaDeviceInfo:
        """Synchronous implementation of get_device_info for use in to_thread()."""
        try:
            self._logger.info(f"Getting device info: {paas_device_id}")
            sandbox = self._connect_device(paas_device_id)
            info = sandbox.get_info()

            # Convert SDK status enum to string if needed
            status = (
                info.status.value if hasattr(info.status, "value") else str(info.status)
            )

            return ArcaDeviceInfo(
                platform="arca",
                status=status,
                sandbox_id=info.sandbox_id,
                template_id=info.template_id,
                ip_address=getattr(info, "ip_address", None),
                ttl_seconds=getattr(info, "ttl_seconds", 0),
                ttl_timestamp=getattr(info, "ttl_timestamp", None),
                created_at=getattr(info, "created_at", datetime.now()),
                name=getattr(info, "name", None),
                description=getattr(info, "description", None),
                resource_spec=getattr(info, "resource_spec", None),
                mount_points=getattr(info, "mount_points", None),
                envs=getattr(info, "envs", None),
                storage=getattr(info, "storage", None),
            )
        except PaasError:
            raise
        except ArcaSandboxNotFoundError:
            raise PaasError(
                ErrorCode.DEVICE_NOT_FOUND,
                f"Device {paas_device_id} not found",
            )
        except Exception as e:
            # Unrecognized failures (e.g. local OSError from fd exhaustion)
            # say nothing about device existence — not-found must come from
            # ArcaSandboxNotFoundError only.
            raise self._translate_error(e, ErrorCode.DEVICE_UNAVAILABLE)

    async def update_outbound_operation_rule(
        self,
        paas_device_id: str,
        outbound_operation_rule: OutBoundOperationRule,
        mode: OutBoundOperationRuleUpdatedMode | None = None,
        session_key: str | None = None,
    ) -> bool:
        """Update outbound operation rule for Arca sandbox.

        Args:
            paas_device_id: Arca sandbox_id to update.
            outbound_operation_rule: New outbound operation rule to apply.
            mode: Update mode (REPLACE or APPEND). Defaults to REPLACE if not provided.

        Returns:
            True if successful.

        Raises:
            PaasError: With DEVICE_NOT_FOUND if the sandbox does not exist.
                       With DEVICE_CONNECTION_FAILED for confirmed device connection loss.
                       With DEVICE_UNAVAILABLE if the update fails.
        """
        return await asyncio.to_thread(
            self._update_outbound_operation_rule_sync,
            paas_device_id,
            outbound_operation_rule,
            mode,
        )

    def _update_outbound_operation_rule_sync(
        self,
        paas_device_id: str,
        outbound_operation_rule: OutBoundOperationRule,
        mode: OutBoundOperationRuleUpdatedMode | None = None,
    ) -> bool:
        """Synchronous implementation of update_outbound_operation_rule for use in to_thread()."""
        try:
            self._logger.info(
                f"Updating outbound operation rule for sandbox: {paas_device_id}"
            )
            sandbox = self._connect_device(paas_device_id)
            update_mode = OutBoundOperationRuleUpdatedMode.REPLACE
            if mode and mode == OutBoundOperationRuleUpdatedMode.APPEND:
                update_mode = OutBoundOperationRuleUpdatedMode.APPEND

            result = sandbox.update_outbound_rule(
                rule=outbound_operation_rule,
                updated_mode=update_mode,
            )
            self._logger.info(
                f"Outbound operation rule updated successfully: {paas_device_id}, result={result}"
            )
            return bool(result)
        except PaasError:
            raise
        except ArcaSandboxNotFoundError:
            raise PaasError(
                ErrorCode.DEVICE_NOT_FOUND,
                f"Device {paas_device_id} not found",
            )
        except Exception as e:
            self._logger.error(
                f"Failed to update outbound operation rule for {paas_device_id}: {e}"
            )
            raise self._translate_error(e, ErrorCode.DEVICE_UNAVAILABLE)

    async def resolve_ws_conn_info(
        self,
        paas_device_id: str,
        port: int,
        path: str,
        ws_conn_mode: str | None = None,
    ) -> WsConnectionInfo:
        """Resolve WebSocket connection info for an Arca device.

        Delegates to the underlying ArcaSandboxPlugin for constructing
        the proxypass URL, JWT token, and expiry.

        Args:
            paas_device_id: Arca sandbox_id (raw platform device ID).
            port: Target port on the device.
            path: WebSocket path (e.g., /api/openclaw/ws).

        Returns:
            WsConnectionInfo with wss:// URL, JWT token, target, and expiry.
        """
        # review P2：plugin 的 a2a_base_url 发现会同步实查 kube API（read_
        # namespaced_service），曾被同步跑在本协程线程阻塞整个事件循环——
        # WS 签发的关键路径绝不能被 A2A 可选字段的探索拖住（慢/挂/不可用
        # 均不豁免）。to_thread 挪出控制线程（plugin 内部纯计算 + 实查均在
        # 工作线程执行）。
        return await asyncio.to_thread(
            self._arca_sandbox_plugin.resolve_ws_conn_info,
            paas_device_id=paas_device_id,
            port=port,
            path=path,
            template_id=self._credentials.template_id,
        )

    async def resolve_invoke_http_info(
        self, paas_device_id: str, port: int, path: str | None = None
    ) -> HttpConnectionInfo:
        """Resolve HTTP connection info for an Arca device via proxypass proxy.

        Delegates to the underlying ArcaSandboxPlugin for constructing
        the proxypass URL and JWT token.

        Args:
            paas_device_id: Arca sandbox_id (raw platform device ID).
            port: Target port on the device.
            path: HTTP path (defaults to "/" when None).

        Returns:
            HttpConnectionInfo with https:// URL and JWT auth token.
        """
        return self._arca_sandbox_plugin.resolve_http_connection_info(
            paas_device_id=paas_device_id,
            port=port,
            path=path if path is not None else "/",
            template_id=self._credentials.template_id,
        )

    async def invoke_http_in_device(
        self,
        paas_device_id: str,
        method: str,
        port: int,
        path: str,
        query_string: str | None,
        headers: dict[str, str],
        body: bytes,
    ) -> dict[str, Any]:
        """STUB: Invoke HTTP request on an Arca device.

        Args:
            paas_device_id: Arca sandbox_id.
            method: HTTP method (GET, POST, PUT, DELETE, etc.).
            port: Target port on the device.
            path: Request path.
            query_string: Query string or None.
            headers: HTTP headers dict.
            body: Raw request body bytes.

        Raises:
            NotImplementedError: Arca platform does not support HTTP invocation.
                Only Local platform supports direct HTTP proxy to containers.
        """
        raise NotImplementedError(
            f"{self.__class__.__name__} does not support HTTP invocation. "
            "Only Local platform supports direct HTTP proxy to containers."
        )
