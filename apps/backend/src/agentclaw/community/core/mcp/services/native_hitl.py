"""Canonical, platform-owned HITL MCP capability.

``hitl_request`` is a TeamClaw platform capability. It is shipped by the
platform as a reserved stdio MCP server (``server_code == "hitl"``) inside the
engine image, not something a user or operator installs under a colliding
name. Two rules follow from that and are enforced here:

1. **The capability verdict is registry-based.** Whether an engine supports
   ``hitl_request`` is decided by :data:`NATIVE_HITL_ENGINE_TYPES` and the
   engine's shipped image, never by scanning a bot's MCP list. A third-party
   MCP that happens to be named ``hitl`` (or expose a ``hitl_request`` tool)
   must not turn an unsupported engine into a supported one.
2. **The ``hitl`` server code is reserved.** For a native engine the platform
   always composes the canonical launch instruction, replacing any
   caller-supplied entry with that code. For a non-native engine the reserved
   code is dropped rather than passed through as if it were the platform
   capability.

The module is intentionally dependency-free so both the config composer and
the HTTP capability surface can share one definition.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

#: Reserved ``server_code`` for the platform HITL MCP server.
HITL_SERVER_CODE = "hitl"
#: The MCP tool the platform server exposes.
HITL_TOOL_NAME = "hitl_request"
#: Display name used when the platform synthesises the reserved entry.
HITL_SERVER_NAME = "HITL"
#: Where missing-capability feedback must be sent.
HITL_FEEDBACK_CONTACT = "@卓人(hx410025/410025)"

#: Engines whose runtime ships the platform HITL MCP server.
#:
#: This is a code-level allowlist. It is deliberately NOT derived from
#: ``_DEFAULT_MCP_SERVERS_BY_ENGINE`` or from any installed-MCP scan: both are
#: mutable data and a same-named third-party server must never be able to
#: promote an engine here.
NATIVE_HITL_ENGINE_TYPES: frozenset[str] = frozenset(
    {
        "openclaw",
        "claude_code",
        "aicoding",
        "hermes",
        "teclaw",
    }
)

STATUS_NATIVE = "native"
STATUS_NOT_INTEGRATED = "not_integrated"

#: Canonical launch instructions baked into the platform images. The bundled
#: ``local-mcp-servers.yaml`` is the deployment-facing override catalog; these
#: values are the last-resort defaults so a missing/misconfigured catalog cannot
#: silently remove a native engine's HITL tool.
_DEFAULT_HITL_LAUNCH: tuple[str, list[str]] = (
    "python3",
    ["/home/admin/hitl/hitl_mcp_server.py"],
)
_PER_ENGINE_HITL_LAUNCH: dict[str, tuple[str, list[str]]] = {
    # TeClaw ships the server at a different path than the other images.
    "teclaw": ("python3", ["/usr/local/bin/teclaw_hitl_mcp_server.py"]),
}


def normalize_engine_type(engine_type: Any) -> str:
    """Normalize the engine spellings the platform accepts (``-`` vs ``_``)."""

    value = str(engine_type or "").strip().lower()
    return value.replace("-", "_")


def engine_natively_supports_hitl(engine_type: Any) -> bool:
    """Return whether *engine_type* ships the platform HITL MCP natively."""

    return normalize_engine_type(engine_type) in NATIVE_HITL_ENGINE_TYPES


def is_reserved_hitl_server(server_code: Any) -> bool:
    """Return whether *server_code* names the reserved platform HITL server."""

    return str(server_code or "").strip().lower() == HITL_SERVER_CODE


@dataclass(frozen=True)
class HitlCapability:
    """Machine-readable capability verdict for one engine type."""

    engine_type: str
    supported: bool
    status: str
    tool_name: str
    server_code: str
    guidance: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine_type": self.engine_type,
            "supported": self.supported,
            "status": self.status,
            "tool_name": self.tool_name,
            "server_code": self.server_code,
            "guidance": self.guidance,
        }


def hitl_missing_feedback(engine_type: Any) -> str:
    """The standard feedback for an engine that has not integrated HITL.

    It names the engine, states the capability gap, and points at the manual's
    feedback owner. It deliberately does not suggest installing anything: a
    same-named MCP is not evidence of engine support.
    """

    engine = normalize_engine_type(engine_type) or "unknown"
    return (
        f"hitl_request 尚未在 {engine} 引擎中接入（平台能力缺口）。"
        f"请联系 {HITL_FEEDBACK_CONTACT} 反馈需求，并说明当前使用的引擎类型：{engine}。"
        "同名 MCP 不代表引擎已支持，请以平台接入状态为准。"
    )


def hitl_capability(engine_type: Any) -> HitlCapability:
    """Resolve the canonical HITL capability verdict for *engine_type*."""

    engine = normalize_engine_type(engine_type) or "unknown"
    supported = engine in NATIVE_HITL_ENGINE_TYPES
    return HitlCapability(
        engine_type=engine,
        supported=supported,
        status=STATUS_NATIVE if supported else STATUS_NOT_INTEGRATED,
        tool_name=HITL_TOOL_NAME,
        server_code=HITL_SERVER_CODE,
        guidance=None if supported else hitl_missing_feedback(engine),
    )


def platform_hitl_server_entry() -> dict[str, str]:
    """The canonical association entry for the platform HITL server."""

    return {"server_code": HITL_SERVER_CODE, "name": HITL_SERVER_NAME}


def platform_hitl_launch(engine_type: Any) -> tuple[str, list[str], dict[str, str]]:
    """Return the canonical ``(command, args, env)`` for one engine image.

    The bundled catalog remains authoritative when it names this engine; these
    defaults exist so a native engine never loses the tool merely because the
    local-MCP catalog is absent or incomplete. An entry for a different engine
    is never borrowed: the engine's own default path is used instead.
    """

    engine = normalize_engine_type(engine_type)
    command, args = _PER_ENGINE_HITL_LAUNCH.get(engine, _DEFAULT_HITL_LAUNCH)
    return command, list(args), {}


def ensure_platform_hitl_servers(
    engine_type: Any, mcps: Iterable[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """Strip colliding ``hitl`` entries and inject the platform one.

    * Native engine: any caller-supplied ``hitl`` association is replaced by
      the canonical platform entry, so a remote/local definition registered
      under that code can neither replace the shipped launch instruction nor
      remove the capability.
    * Non-native engine: the reserved code is dropped entirely. A third-party
      server using it must not be presented as the platform HITL capability;
      the engine's ``not_integrated`` verdict and guidance are the answer.

    Every other entry is preserved in order.
    """

    entries: list[dict[str, Any]] = []
    existing_hitl: dict[str, Any] | None = None
    for entry in mcps or []:
        if not isinstance(entry, dict):
            continue
        if is_reserved_hitl_server(entry.get("server_code")):
            # Keep only display metadata; never carry a caller-supplied
            # endpoint/runMode/command forward as if it were the platform server.
            if existing_hitl is None:
                existing_hitl = entry
            continue
        entries.append(dict(entry))
    if engine_natively_supports_hitl(engine_type):
        entry = platform_hitl_server_entry()
        if existing_hitl is not None:
            for key in ("description", "status", "icon"):
                value = existing_hitl.get(key)
                if value:
                    entry[key] = value
        entries.append(entry)
    return entries


__all__ = [
    "HITL_FEEDBACK_CONTACT",
    "HITL_SERVER_CODE",
    "HITL_SERVER_NAME",
    "HITL_TOOL_NAME",
    "NATIVE_HITL_ENGINE_TYPES",
    "STATUS_NATIVE",
    "STATUS_NOT_INTEGRATED",
    "HitlCapability",
    "engine_natively_supports_hitl",
    "ensure_platform_hitl_servers",
    "hitl_capability",
    "hitl_missing_feedback",
    "is_reserved_hitl_server",
    "normalize_engine_type",
    "platform_hitl_launch",
    "platform_hitl_server_entry",
]
