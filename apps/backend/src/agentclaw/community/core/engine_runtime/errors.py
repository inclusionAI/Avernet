"""Engine-runtime domain errors.

Semantic state only — **no HTTP status** (Rule 7, ``docs/arch/arch.rules.md``).
The public adapter owns the mapping to a status + fixed message; see
``adapters/http/openapi_v1/responses.py::ENVELOPE_ERRORS``.

These sit alongside, not instead of, the errors the relay re-raises from its
dependencies: ``BotNotFoundError`` / ``BotPermissionError`` (a bot that is not
the caller's — already a masked 404) and ``DeviceAdapterTimeoutError`` (the
transport's own deadline).
"""

from __future__ import annotations


class EngineRuntimeError(RuntimeError):
    """Base for every engine-runtime relay failure."""


class EngineDeviceNotReadyError(EngineRuntimeError):
    """The bot's device is not currently reachable.

    Cold, dormant, restarting, or without an active binding. Distinct from "not
    found" (the bot is the caller's) and from an internal error (nothing is
    broken) — the caller should retry rather than treat it as terminal.
    """


class EngineCallerRuntimePreparingError(EngineDeviceNotReadyError):
    """A first Caller session request started its runtime successfully.

    The allocation is durable but not ready for a session yet.  Clients may
    retry the same create request after the advertised delay; the provisioning
    path is idempotent and no session was created by the pending response.
    """


class EngineCapabilityUnsupportedError(EngineRuntimeError):
    """The bot's engine does not declare the capability this call needs.

    Raised when the device answers 501. The supported set differs per engine, so
    the same public path can succeed on one of a caller's bots and raise this on
    another; the capabilities endpoint is how a caller finds out in advance.
    """


class EngineBotTypeNotSupportedError(EngineRuntimeError):
    """This endpoint group is not offered for the bot's type.

    Not an engine capability question — a product rule: the operator surfaces
    serve an allowlist of bot types (``gate.SUPPORTED_BOT_TYPES``), and a type
    this build has never heard of is refused rather than assumed personal.
    """


class EngineStageNotLiveError(EngineRuntimeError):
    """The requested stage has no live runtime for this bot.

    A verify stage with nothing validating, an online stage with nothing
    released — or any stage but the draft on a ``personal`` bot, which has no
    published stages at all. Distinct from the masked 404 on purpose: an
    operator may fix a stage (publish, promote), while a stranger must never
    learn a bot exists — and the adjudication has already run by the time this
    can be raised.
    """


class EngineStageReadOnlyError(EngineRuntimeError):
    """The requested stage is a published runtime, and writes do not reach it.

    A ``verify`` or ``online`` runtime is the artefact a release produced. It is
    replaced by publishing again, never edited in place, so a write addressed to
    one has no correct effect: applying it would fork the runtime from the record
    that describes it, and quietly writing the draft instead would report success
    for an edit the addressed runtime never received.

    Distinct from :class:`EngineStageNotLiveError`, which the same operation
    raises for a stage that *could* accept the request but has no runtime up.
    This one does not depend on liveness — publishing a runtime at the named
    stage would not make the write land — so the two must not be merged.
    """


class EngineHistoryDepthExceededError(EngineRuntimeError):
    """The requested message page reaches past the history depth served.

    A product rule like :class:`EngineBotTypeNotSupportedError`, not an engine
    condition — the engine is never asked. Message history is tail-limited, so
    the cost of a page is its whole window and the depth has a ceiling; a page
    beyond it cannot be served short, because a short page is how this surface
    signals the end of history and would report the ceiling as an exact total.
    """


class EngineSessionCursorError(EngineRuntimeError):
    """A source cursor is malformed or belongs to a different query scope."""


class EngineSessionScanDepthError(EngineRuntimeError):
    """Continuing would exceed the bounded session candidate scan depth."""


class EngineResourceNotFoundError(EngineRuntimeError):
    """The engine answered 404 — the addressed resource does not exist.

    Distinct from :class:`EngineCapabilityUnsupportedError`. The transport
    raises its not-found error for *any* adapter 404, and the engine returns 404
    for ordinary missing resources — an unknown session
    (``api/session/router.py``), an unknown model id (``api/models/router.py``),
    an unknown engine name. Folding those into "capability unsupported" would
    tell a caller polling a deleted session that its bot lost the sessions
    capability. A capability the engine does not declare comes back as **501**
    from ``check_capability``, which is a different status and a different
    error.
    """


class EngineRestartConflictError(EngineRuntimeError):
    """The engine refused a restart because connections are still in use."""


class EngineUpstreamError(EngineRuntimeError):
    """The device answered, but not with a usable success.

    Covers other non-2xx failures, and a 200 whose body carries
    ``success: false`` — the engine's envelope can report failure inside a
    successful HTTP response, and that must never reach a caller as success.
    """


__all__ = [
    "EngineRuntimeError",
    "EngineCallerRuntimePreparingError",
    "EngineBotTypeNotSupportedError",
    "EngineCapabilityUnsupportedError",
    "EngineDeviceNotReadyError",
    "EngineHistoryDepthExceededError",
    "EngineSessionCursorError",
    "EngineSessionScanDepthError",
    "EngineResourceNotFoundError",
    "EngineStageNotLiveError",
    "EngineStageReadOnlyError",
    "EngineRestartConflictError",
    "EngineUpstreamError",
]
