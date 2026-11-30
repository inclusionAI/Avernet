"""Probe a fixed runtime endpoint on an exact sandbox; never resolve a Bot."""

from dataclasses import replace
from typing import Any, Literal
from uuid import uuid4

from agentclaw.community.core.devices.sandbox_instance_probe_protocol import (
    SandboxEngineObservation,
    SandboxInstanceProbe,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.http_client import (
    HttpClient,
    HttpClientRequestError,
    HttpClientTimeoutError,
)
from agentclaw.community.plugin_api.sandbox_runtime import (
    BOLT_PORT,
    RELAY_PORT,
    SandboxRuntimeClient,
    SandboxRuntimeUnavailableError,
)
from agentclaw.community.plugin_api.tracer import TracerPlugin

_STATUS_PATH = "/api/engine/status"
_CLAUDE_CODE_HEALTH_PATH = "/health"
_TIMEOUT_SECONDS = 5.0
logger = get_logger()


class _ProbeFailure(Exception):
    def __init__(self, reason: str, http_status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.http_status = http_status


class RuntimeSandboxInstanceProbe(SandboxInstanceProbe):
    def __init__(
        self, runtime: SandboxRuntimeClient, http: HttpClient, tracer: TracerPlugin
    ) -> None:
        self._runtime = runtime
        self._http = http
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
            observation = self._observe(sandbox_id)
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

    def _observe(self, sandbox_id: str) -> SandboxEngineObservation:
        try:
            status = self._read(sandbox_id, _STATUS_PATH)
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
                    "unknown", "claude_code_running_unconfirmed", engine, "adapter_engine_status"
                )
            return self._probe_claude_code_gateway(sandbox_id)
        except _ProbeFailure as exc:
            if exc.reason == "runtime_not_supported":
                return SandboxEngineObservation("unsupported", exc.reason)
            return SandboxEngineObservation(
                "unknown", exc.reason, upstream_http_status=exc.http_status
            )

    def _probe_claude_code_gateway(self, sandbox_id: str) -> SandboxEngineObservation:
        try:
            health = self._read(sandbox_id, _CLAUDE_CODE_HEALTH_PATH, port=RELAY_PORT)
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
        self, sandbox_id: str, path: str, *, port: int = BOLT_PORT
    ) -> dict[str, Any]:
        try:
            request = self._runtime.build_proxy_request(
                sandbox_id=sandbox_id, api_path=path, port=port
            )
        except SandboxRuntimeUnavailableError as exc:
            raise _ProbeFailure("runtime_not_supported") from exc
        except Exception as exc:
            # Signing/configuration errors can include sensitive material.
            logger.warning(
                "sandbox_probe.proxy_setup_failed sandbox_id=%s port=%s path=%s exception_type=%s",
                sandbox_id,
                port,
                path,
                type(exc).__name__,
            )
            raise _ProbeFailure("proxy_setup_failed") from exc

        try:
            response = self._http.get(
                request.url, headers=request.headers, timeout=_TIMEOUT_SECONDS
            )
        except HttpClientTimeoutError as exc:
            raise _ProbeFailure("timeout") from exc
        except HttpClientRequestError as exc:
            raise _ProbeFailure("request_failed") from exc
        except RuntimeError as exc:
            # The HTTP seam is unavailable (for example, a closed pool).
            raise _ProbeFailure("transport_unavailable") from exc
        if response.status_code != 200:
            raise _ProbeFailure("http_error", response.status_code)
        try:
            payload = response.json()
        except ValueError as exc:
            raise _ProbeFailure("invalid_response", response.status_code) from exc
        if not isinstance(payload, dict):
            raise _ProbeFailure("invalid_response", response.status_code)
        return payload


def _observe_aicoding(status: dict[str, Any]) -> SandboxEngineObservation:
    process = status.get("process")
    if (
        status.get("ready") is True
        and status.get("status") == "ready"
        and isinstance(process, dict)
        and process.get("engine") == "aicoding"
        and process.get("running") is True
    ):
        return SandboxEngineObservation(
            "ready", "relay_reports_ready", "aicoding", "aicoding_relay"
        )
    # The deployed non-ready Relay response has not been verified. Never
    # promote absence of readiness to a confirmed engine failure.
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
