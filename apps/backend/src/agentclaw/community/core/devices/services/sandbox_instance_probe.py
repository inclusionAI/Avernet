"""Probe a fixed runtime endpoint on an exact sandbox; never resolve a Bot."""

import json
import re

from dataclasses import replace
from typing import Any, Literal
from uuid import uuid4

from agentclaw.community.core.devices.sandbox_instance_probe_protocol import (
    SandboxEngineObservation,
    SandboxInstanceProbe,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.sandbox_runtime import (
    BOLT_PORT,
    RELAY_PORT,
    SandboxRuntimeClient,
    SandboxRuntimeUnavailableError,
)
from agentclaw.community.plugin_api.tracer import TracerPlugin

_STATUS_PATH = "/api/engine/status"
_CLAUDE_CODE_HEALTH_PATH = "/health"
_TIMEOUT_SECONDS = 5
_EXEC_TIMEOUT_MS = 10_000
_SANDBOX_PATTERN = re.compile(r"^(ARCA-SANDBOX-[a-zA-Z0-9-]+)(?:@([0-9]+))?$")
logger = get_logger()


class _ProbeFailure(Exception):
    def __init__(
        self, reason: str, http_status: int | None = None, *, stage: str
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.stage = stage
        self.http_status = http_status


class RuntimeSandboxInstanceProbe(SandboxInstanceProbe):
    def __init__(self, runtime: SandboxRuntimeClient, tracer: TracerPlugin) -> None:
        self._runtime = runtime
        self._tracer = tracer

    def probe(self, *, sandbox_id: str) -> SandboxEngineObservation:
        probe_id = uuid4().hex
        try:
            trace_id = self._tracer.current_trace_id()
        except Exception as exc:
            logger.warning(
                "sandbox_probe.trace_unavailable sandbox_id=%s probe_id=%s exception_type=%s",
                sandbox_id,
                probe_id,
                type(exc).__name__,
            )
            trace_id = None
        try:
            observation = self._observe(sandbox_id, probe_id=probe_id)
        except Exception as exc:
            logger.error(
                "sandbox_probe.unexpected_error sandbox_id=%s trace_id=%s probe_id=%s exception_type=%s",
                sandbox_id,
                trace_id,
                probe_id,
                type(exc).__name__,
            )
            raise
        if observation.state != "ready":
            port, path = (
                (RELAY_PORT, _CLAUDE_CODE_HEALTH_PATH)
                if observation.source == "claude_code_gateway"
                else (BOLT_PORT, _STATUS_PATH)
            )
            logger.warning(
                "sandbox_probe.non_ready sandbox_id=%s port=%s path=%s engine=%s "
                "state=%s reason=%s http_status=%s trace_id=%s probe_id=%s",
                sandbox_id,
                port,
                path,
                observation.engine,
                observation.state,
                observation.reason,
                observation.upstream_http_status,
                trace_id,
                probe_id,
            )
        return replace(observation, trace_id=trace_id, probe_id=probe_id)

    def _observe(self, sandbox_id: str, *, probe_id: str) -> SandboxEngineObservation:
        try:
            status = self._read(sandbox_id, _STATUS_PATH, probe_id=probe_id)
            engine = status.get("engine")
            if engine == "aicoding":
                return _observe_aicoding(status)
            if engine not in ("openclaw", "hermes", "claude_code", "deepseek_harness"):
                if isinstance(engine, str) and engine:
                    return SandboxEngineObservation(
                        "unsupported", "engine_not_supported"
                    )
                return SandboxEngineObservation("unknown", "engine_identity_missing")

            if engine == "openclaw":
                return _observe_openclaw(status.get("process"))
            if engine in ("hermes", "deepseek_harness"):
                return _observe_reported_running(engine, status.get("process"))
            # The status flag gates the second hop; it does not prove liveness.
            process = status.get("process")
            if not isinstance(process, dict) or process.get("running") is not True:
                return SandboxEngineObservation(
                    "unknown",
                    "claude_code_running_unconfirmed",
                    engine,
                    "adapter_engine_status",
                )
            return self._probe_claude_code_gateway(sandbox_id, probe_id=probe_id)
        except _ProbeFailure as exc:
            if exc.reason == "runtime_not_supported":
                return SandboxEngineObservation("unsupported", exc.reason)
            return SandboxEngineObservation(
                "unknown", exc.reason, upstream_http_status=exc.http_status
            )

    def _probe_claude_code_gateway(
        self, sandbox_id: str, *, probe_id: str
    ) -> SandboxEngineObservation:
        try:
            health = self._read(
                sandbox_id, _CLAUDE_CODE_HEALTH_PATH, probe_id=probe_id, port=RELAY_PORT
            )
        except _ProbeFailure as exc:
            return SandboxEngineObservation(
                "unknown",
                exc.reason,
                "claude_code",
                "claude_code_gateway",
                exc.http_status,
            )
        if health.get("ok") is True:
            return SandboxEngineObservation(
                "ready",
                "claude_code_gateway_alive",
                "claude_code",
                "claude_code_gateway",
            )
        return SandboxEngineObservation(
            "unknown", "invalid_gateway_health", "claude_code", "claude_code_gateway"
        )

    def _read(
        self, sandbox_id: str, path: str, *, probe_id: str, port: int = BOLT_PORT
    ) -> dict[str, Any]:
        try:
            return self._read_checked(sandbox_id, path, probe_id=probe_id, port=port)
        except _ProbeFailure as exc:
            logger.warning(
                "sandbox_probe.validation_failed sandbox_id=%s probe_id=%s port=%s path=%s "
                "stage=%s outcome=failed reason=%s http_status=%s",
                sandbox_id,
                probe_id,
                port,
                path,
                exc.stage,
                exc.reason,
                exc.http_status,
            )
            raise

    def _read_checked(
        self, sandbox_id: str, path: str, *, probe_id: str, port: int = BOLT_PORT
    ) -> dict[str, Any]:
        # Validate internal callers too; no caller input is interpolated into shell.
        match = _SANDBOX_PATTERN.fullmatch(sandbox_id)
        if match is None:
            raise _ProbeFailure("invalid_sandbox_id", stage="target_validation")
        if (port, path) not in (
            (BOLT_PORT, _STATUS_PATH),
            (RELAY_PORT, _CLAUDE_CODE_HEALTH_PATH),
        ):
            raise _ProbeFailure("invalid_probe_target", stage="target_validation")
        raw_id, tenant = match.groups()
        logger.info(
            "sandbox_probe.validation sandbox_id=%s probe_id=%s raw_sandbox_id=%s tenant_idx=%s "
            "port=%s path=%s stage=target_validation outcome=passed transport=sdk",
            sandbox_id,
            probe_id,
            raw_id,
            int(tenant or 0),
            port,
            path,
        )
        # No redirects or HTTP proxy environment; preserve HTTP status separately.
        command = (
            f"curl --silent --show-error --noproxy '*' --max-time {_TIMEOUT_SECONDS} "
            f"--write-out '\\n%{{http_code}}' 'http://127.0.0.1:{port}{path}'"
        )
        try:
            result = self._runtime.exec_command(
                sandbox_id=raw_id,
                tenant_idx=int(tenant or 0),
                cmd=command,
                timeout_ms=_EXEC_TIMEOUT_MS,
            )
        except TimeoutError as exc:
            raise _ProbeFailure("timeout", stage="sdk_execute") from exc
        except SandboxRuntimeUnavailableError as exc:
            raise _ProbeFailure("runtime_not_supported", stage="sdk_execute") from exc
        except Exception as exc:
            # SDK exceptions may include credentials; log type, never raw text.
            logger.warning(
                "sandbox_probe.sdk_execution_failed sandbox_id=%s probe_id=%s port=%s path=%s exception_type=%s",
                sandbox_id,
                probe_id,
                port,
                path,
                type(exc).__name__,
            )
            raise _ProbeFailure("sdk_execution_failed", stage="sdk_execute") from exc
        logger.info(
            "sandbox_probe.execution_result sandbox_id=%s probe_id=%s port=%s path=%s "
            "exit_code=%s sdk_error_present=%s stdout_present=%s stderr_present=%s",
            sandbox_id,
            probe_id,
            port,
            path,
            result.exit_code,
            bool(result.error),
            bool(result.stdout),
            bool(result.stderr),
        )
        status = result.status.upper()
        if status in {"TIMEOUT", "TIMED_OUT"}:
            raise _ProbeFailure("timeout", stage="sdk_execute")
        if result.exit_code == 28:  # curl timeout, even when the SDK also reports FAILED
            raise _ProbeFailure("timeout", stage="command_exit")
        if result.error or status in {"FAILED", "ERROR"}:
            raise _ProbeFailure("sdk_execution_failed", stage="sdk_execute")
        if result.exit_code != 0:
            raise _ProbeFailure("request_failed", stage="command_exit")
        try:
            body, status_text = result.stdout.rsplit("\n", 1)
            if (
                len(status_text) != 3
                or not status_text.isascii()
                or not status_text.isdigit()
            ):
                raise ValueError("invalid HTTP status")
            http_status = int(status_text)
            if not 100 <= http_status <= 599:
                raise ValueError("invalid HTTP status")
        except (ValueError, AttributeError) as exc:
            raise _ProbeFailure("invalid_response", stage="http_status_parse") from exc
        if http_status != 200:
            raise _ProbeFailure("http_error", http_status, stage="http_status")
        try:
            payload = json.loads(body)
        except ValueError as exc:
            raise _ProbeFailure(
                "invalid_response", http_status, stage="json_decode"
            ) from exc
        if not isinstance(payload, dict):
            raise _ProbeFailure("invalid_response", http_status, stage="json_object")
        logger.info(
            "sandbox_probe.validation sandbox_id=%s probe_id=%s port=%s path=%s "
            "stage=response_validation outcome=passed http_status=%s json_object=true",
            sandbox_id,
            probe_id,
            port,
            path,
            http_status,
        )
        return payload


def _observe_aicoding(status: dict[str, Any]) -> SandboxEngineObservation:
    process = status.get("process")
    # The caller already identifies AICoding from the top-level engine field.
    # Deployed status responses need not repeat it or expose ready/status fields.
    if isinstance(process, dict) and process.get("running") is True:
        return SandboxEngineObservation(
            "ready", "relay_reports_ready", "aicoding", "aicoding_relay"
        )
    # Keep unconfirmed running reports conservative; this is not recovery policy.
    return SandboxEngineObservation(
        "unknown", "relay_readiness_unconfirmed", "aicoding", "aicoding_relay"
    )


def _observe_openclaw(process: object) -> SandboxEngineObservation:
    # The Adapter's running flag reflects a readiness probe, not process exit.
    running = process.get("running") if isinstance(process, dict) else None
    if running is True:
        state, reason = "ready", "openclaw_probe_passed"
    elif running is False:
        state, reason = "not_ready", "openclaw_probe_not_passed"
    else:
        state, reason = "unknown", "invalid_openclaw_process_status"
    return SandboxEngineObservation(state, reason, "openclaw", "adapter_engine_status")


def _observe_reported_running(
    engine: Literal["hermes", "deepseek_harness"], process: object
) -> SandboxEngineObservation:
    # Hermes may be reporting only Dashboard reachability; DeepSeek may use NoOp.
    # Neither report proves engine readiness.
    running = process.get("running") if isinstance(process, dict) else None
    label = "hermes" if engine == "hermes" else "deepseek"
    if running is True:
        state, reason = "ready", f"{label}_reports_running"
    elif running is False:
        state, reason = "not_ready", f"{label}_reports_not_running"
    else:
        state, reason = "unknown", f"invalid_{label}_process_status"
    return SandboxEngineObservation(state, reason, engine, "adapter_engine_status")
