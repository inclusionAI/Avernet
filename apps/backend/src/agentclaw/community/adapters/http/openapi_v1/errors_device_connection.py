"""Error→(status, fixed message) rows for the device-connection surface.

Merged into ``responses.ENVELOPE_ERRORS`` via
``**DEVICE_CONNECTION_ENVELOPE_ERRORS``. The community envelope table sits at
the architecture line cap, so a row that would push it over is split into a
side module — the same shape as ``errors_service_publish`` /
``errors_source_credentials``.

These leaves are the read-path failure modes a device binding / BaaS device
verdict can reach a handler without a translator running first (the
``GET .../sessions/{id}/messages`` regression): the provider-confirmed
"device still coming up" state degrades to a retryable 409, and the
connection builders' own offline / unknown / generic failures keep their
502s. Fixed messages, never raw exception text.

Order matters: the ``ConnInfoBuildError`` catch-all stays *after* its
concrete subclasses so the first ``isinstance`` match in ``ENVELOPE_ERRORS``
still wins the specific answer — the dict literal below preserves that
order, and the merge re-inserts it at the same relative position in
``responses.py``.
"""
from __future__ import annotations

from agentclaw.community.core.devices.services.device_context import (
    ConnInfoBuildError,
    DeviceConnectionUnavailableError,
    DeviceNotBoundError,
    DeviceOfflineError,
    UnknownProviderError,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasNoActiveDevicesError,
)

DEVICE_CONNECTION_ENVELOPE_ERRORS: dict[type[Exception], tuple[int, str]] = {
    # Engine-config failures. None of these is a BotServiceError, so the base
    # mapping in ``responses.py`` does not cover them and they would otherwise
    # escape the envelope. They are also plain RuntimeError *siblings*, not a
    # hierarchy, so each documented propagation path out of EngineConfigService
    # needs its own entry — mapping one does not cover the others.
    DeviceNotBoundError: (409, "Bot has no active device"),
    # The binding row names a device provider the resolver does not know: bad
    # data on our side, never something the caller can correct.
    UnknownProviderError: (500, "Device binding is misconfigured"),
    # The provider confirms the downstream device is offline. Keep the
    # upstream-dependency 502 while distinguishing this lifecycle state.
    DeviceOfflineError: (502, "Bot device is offline"),
    # A transient provider connection failure where the device state is
    # unknown. Still 502 (upstream dependency), but with a distinct message
    # so callers can tell it apart from a permanent configuration error.
    DeviceConnectionUnavailableError: (502, "Device connection temporarily unavailable"),
    # Catch-all for other ConnInfoBuildError subclasses — upstream dependency
    # problem, hence 502 like the other downstream-service mappings. Stays
    # LAST in this sub-table so its concrete subclasses above win on the
    # first-isinstance order ``responses.ENVELOPE_ERRORS`` resolves with.
    ConnInfoBuildError: (502, "Device service error"),
    # BaaS confirmed the bot has no active device — device still coming up, a
    # self-healing business state (see ``baas_service.get_ws_info_by_bot_uuid``:
    # NO_ACTIVE_DEVICES is logged at INFO, not ERROR). The BaaS builders and the
    # connection service already translate this leaf to ``DeviceOfflineError`` /
    # ``EngineDeviceNotReadyError`` on the routes they own, but it can reach a
    # handler un-decoded — a read path whose resolver/transport leg raises it
    # before a translator runs (e.g. ``GET .../sessions/{id}/messages``), which
    # otherwise escapes ``@envelope_errors`` and lands as a noisy, contract-less
    # ``[Unhandled exception]`` 500. Registering it here lets the app-level
    # backstop in ``app.py`` answer the same retryable 409 the connection service
    # returns for the identical error, instead of crashing — defence in depth,
    # one table two entry points. 502 ("offline") is wrong: the provider itself
    # is up, only the device is not active yet, so 409 ("not ready", retryable)
    # is the honest answer and matches ``EngineDeviceNotReadyError``.
    BaasNoActiveDevicesError: (409, "Bot device is not ready"),
}

__all__ = ["DEVICE_CONNECTION_ENVELOPE_ERRORS"]
