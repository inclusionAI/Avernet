"""BaasDeviceFileSystem / DesktopBaasDeviceFileSystem — transport-based.

8 个 file 方法 (read / write / delete / delete_tree / list_dir / exists) 走
注入的 transport。write_file 走 transport.post_multipart(对应 multipart upload),
其他 6 个走 transport.post(json body)。

transport 替换支持 desktop bot 走 secbaas transparent proxy(自拼 URL),其他
baas bot 走 BaaSService.invoke_http(get_http_info → http_url)。

设计:docs/superpowers/specs/2026-06-17-baas-transport-bot-type-strategy-design.md
"""
from __future__ import annotations

import asyncio
import random
from typing import Any, Callable

import httpx

from agentclaw.community.log import get_logger
from agentclaw.community.core.devices.errors import DeviceFileSystemReadOnlyError
from agentclaw.community.core.devices.services.device_filesystem import (
    DeviceFileSystem,
    DevicePathIsNotDirectoryError,
    FileTooLargeError,
)
from agentclaw.community.core.devices.services.device_read_errors import raise_if_unavailable
from agentclaw.community.core.devices.services.device_context import DeviceOfflineError
from agentclaw.community.core.service_bot.baas_service_errors import BaasTransientServiceError
from agentclaw.community.core.devices.services.baas_invoke_transport import (
    BaasTransport,
    DesktopBaasInvokeTransport,
    is_not_directory_error,
)

logger = get_logger()


# The transparent-proxy router answers 404 for its OWN routing failures, using these
# markers in the error body. They mean "this bot/device is gone" — unavailability —
# never "that file does not exist". ``NO_ACTIVE_DEVICES`` and ``MACHINE_NOT_FOUND``
# belong here too: secbaas' ``invoke-http`` router raises
# ``HTTPException(404, detail={"error": "NO_ACTIVE_DEVICES" | "MACHINE_NOT_FOUND", ...})``
# when the bot has no active device instance / the machine record is missing
# (``bot_service/http_router.py`` NoActiveDevicesError and the
# ``DEVICE_CREATION_ERROR_TO_HTTP_STATUS`` offline table), *before* the request
# reaches the device.
_PROXY_ROUTING_ERRORS = frozenset(
    {"BOT_NOT_FOUND", "NO_DEVICES_FOUND", "NO_ACTIVE_DEVICES", "MACHINE_NOT_FOUND"}
)

# Subset of ``_PROXY_ROUTING_ERRORS`` the checked seams upgrade to
# :class:`DeviceOfflineError`. ``BOT_NOT_FOUND`` is deliberately excluded: it
# means the *bot* itself does not exist (a binding/authorization-level 404 from
# secbaas' ``invoke-http`` router), not a device that is down — a missing bot
# and an offline device answer different things (404 "no such bot" vs. 502/503
# "device offline"), so the checked seam keeps raising ``BOT_NOT_FOUND`` bare
# instead of papering it over as unavailability (see
# ``test_desktop_proxy_classifies_only_explicit_missing_device``). The other
# three are genuine device-unavailability: the bot is known but its device is
# gone/inactive (``NO_DEVICES_FOUND`` / ``NO_ACTIVE_DEVICES``) or its backing
# machine record is missing (``MACHINE_NOT_FOUND``) — those earn the envelope's
# offline semantics.
#
# The unchecked ``read_file``/``list_dir`` still use the full
# ``_PROXY_ROUTING_ERRORS`` set: every one of these markers means the request
# never reached the device, so none of them may be misread as "file absent".
_DEVICE_UNAVAILABLE_PROXY_ERRORS = frozenset(
    {"NO_DEVICES_FOUND", "NO_ACTIVE_DEVICES", "MACHINE_NOT_FOUND"}
)

# The device answers a read with the whole file as one HTTP payload and refuses
# payloads above its own limit with 413 — so a baas read is a whole-file-into-
# memory read exactly like Arca's and Teclaw's, and a download must be size-
# capped before the bytes are pulled (the same 100 MB cap ``ArcaDeviceFileSystem``
# and ``TeclawDeviceFileSystem`` enforce for ``enforce_download_limit=True``).
_BAAS_DOWNLOAD_SIZE_LIMIT = 100 * 1024 * 1024  # 100 MB

# Device-plane reads cross backend → agentclawproxy proxypass → sandbox pod, a
# shared path that observably stalls for windows of tens of seconds (clustered
# across unrelated bots in the same second), after which it answers normally
# again. Those stalls surface as httpx read timeouts; ONE retry absorbs every
# stall shorter than the caller's bounded latency budget and keeps an isolated
# blip from failing a user's listing, while longer bursts still fail with the
# original exception. Reads only — see the separate delete-retry block below
# for the idempotent ``rmtree``/``remove`` exception.
#
# The whole retry must stay SOUTH of the ~60 s cut of the gateway in front of
# these routes (see ``directory_download_guards``): with two attempts the
# default 30 s read timeout made the worst case 30 + backoff + 30 = 60.5 s,
# letting the gateway sever the connection before the caller ever saw the
# classified 502/503. Each attempt therefore gets its own tighter budget:
# 2 × 25 s + ≤0.75 s jittered backoff + transport overhead ≈ 51 s worst case,
# which leaves real margin below the cut.
_TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS = 25.0
_TRANSIENT_READ_RETRY_BACKOFF_SECONDS = 0.5
_TRANSIENT_READ_ATTEMPTS = 2
# The backoff is jittered (×U[0.5, 1.5)) rather than fixed so requests that
# timed out in the same burst — the observed clustering — do not realign on a
# single retry instant and hammer an already-stalled proxy in lockstep. It is
# awaited, not ``time.sleep``: these methods run on the event loop.

# ``/api/file/rmtree`` and ``/api/file/remove`` are idempotent deletes, and a
# transient failure says nothing definitive about the target: a live incident
# (observed in production, 2026-12-24 21:22:02) showed one ``POST /api/file/rmtree``
# answering HTTP 500 and the same rmtree answering 200 ~11s later on the
# user's own retry — a single-attempt delete turned that recoverable hiccup
# into a user-visible 502. Exactly one bounded retry covers the transient
# class; a server that cannot answer twice in a row still fails with the
# historical ``False``.
#
# The retryable 5xx class is bounded to ``_REMOVE_RETRYABLE_STATUS_CODES``
# (500/502/503/504): the live incident WAS an HTTP 500, so 500 stays in;
# 502/503/504 are the rest of the transient gateway/service class. A steady
# structured-offline 502/503 (``MACHINE_OFFLINE`` / ``MACHINE_NOT_CONNECTED`` /
# ``DEVICE_OFFLINE`` — see ``_DEVICE_OFFLINE_REMOVE_RESPONSE_CODES``) is not a
# blip, so it short-circuits to ``False`` before the retry fires instead of
# replaying a device known to be down, and permanent 5xx (``501``, ``505+``)
# likewise get no wasted replay.
#
# Deviation from the teclaw precedent (#5442, ``_remove_idempotent``), which
# retries only ``httpx.RequestError`` and replays no status answer: the teclaw
# incident class was a read *timeout*, while this BaaS incident WAS an HTTP 500
# status — a retry that ignores server-error statuses would leave it unfixed.
# The repo's write-retry rule permits replaying an already-sent request only
# under idempotency protection, and a delete has exactly that: the fixed
# caller-supplied ``target_path`` and the ``DeviceFileSystem`` contract ("True
# if deleted **or already absent**") make the worst replay semantics a re-run
# against an already-deleted target, a state the contract itself accepts. 4xx
# verdicts (400 validation, 401/403 authorization, 404 absence) are still
# NEVER replayed: a verdict is the device's answer about the request, and
# replaying it would either re-run a refused mutation or mask its verdict.
_REMOVE_MAX_ATTEMPTS = 2
_REMOVE_RETRY_BACKOFF_SECONDS = 1.0

# The server-error statuses a delete MAY retry once. The live incident the
# retry exists to absorb was an HTTP 500 (a transient proxy 500 during a
# sandbox restart), so 500 stays in; 502/503/504 are the rest of the transient
# 5xx class (gateway/bad-gateway/service-unavailable/gateway-timeout). The
# permanent 5xx codes do not: ``501 Not Implemented`` is the engine declining
# the operation for capability reasons (a steady ``CapabilityNotSupported``
# answer), and the rare 505+ codes are likewise deterministic — replaying a
# refused mutation cannot change its verdict, so they fail closed at once
# like the 4xx verdicts. See ``_DEVICE_OFFLINE_REMOVE_RESPONSE_CODES`` for the
# 502/503 subset that is steady, not transient, and short-circuits before the
# retry even fires.
_REMOVE_RETRYABLE_STATUS_CODES = frozenset({500, 502, 503, 504})

# The structured-offline responses secbaas' transparent-proxy ``invoke-http``
# router raises *before* the request reaches the device — a steady provider
# state, not a transient blip, so retrying the delete cannot help and only
# burns the bounded latency budget against the ~60 s gateway cut. They carry
# a JSON ``detail`` dict whose ``error`` is one of: ``MACHINE_OFFLINE`` /
# ``MACHINE_NOT_CONNECTED`` (HTTP 502) and ``DEVICE_OFFLINE`` (HTTP 503) —
# see secbaas ``bot_service/http_router.py``'s ``_device_creation_http_exception``
# and the 503 facade handler. ``MACHINE_NOT_FOUND`` is a 404 here, not a 5xx,
# so it is excluded (it travels the fail-closed retry-404 path); a generic /
# non-structured 502 or 503 (no such body, or a different code) stays
# transient and keeps its retry — the live-incident-adjacent class.
_DEVICE_OFFLINE_REMOVE_RESPONSE_CODES = frozenset(
    {"MACHINE_OFFLINE", "MACHINE_NOT_CONNECTED", "DEVICE_OFFLINE"}
)
# The delete retry shares the read path's per-attempt timeout budget: with
# 2 attempts and a 1.0 s backoff it must likewise stay south of the ~60 s
# gateway cut in front of these routes (2 × 25 s + 1.0 s + transport overhead
# ≈ 51 s worst case). Without it the delete ``transport.post`` falls back to
# httpx's 30 s default and a slow delete on both attempts waits ~61 s before
# the caller ever sees the classified ``False`` — letting the gateway hang
# up first, the exact failure mode ``_TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS``
# closed for reads. Same value, documented separately because the delete
# path keeps its own fixed (non-jittered) backoff.
_TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS = _TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS


def _is_proxy_routing_failure(
    response: httpx.Response,
    *,
    markers: frozenset[str] = _PROXY_ROUTING_ERRORS,
) -> bool:
    """True when a 404 came from the transparent proxy rather than from the device.

    ``DesktopBaasInvokeTransport`` reaches the device through secbaas'
    ``/api/v1/bots/{tenant}/{bot_uuid}/invoke-http/{port}{path}`` router, which raises
    ``HTTPException(404, detail={"error": "BOT_NOT_FOUND" | "NO_DEVICES_FOUND", ...})``
    when it cannot route to a device — *before* the request reaches the device at all
    (``invoke_http_in_bot``). A device that simply lacks the file also answers 404, and
    the proxy passes that status straight through, so the status code alone cannot tell
    "no such file" from "no such bot"; only the body can.

    Anything that is not one of the proxy's own markers is read as the device's own
    answer, because the proxy emits only these 404s itself — every other 404
    travelled through it from the device. Its "no active devices" and
    "machine record missing" cases answer 404 too (see
    ``_PROXY_ROUTING_ERRORS``), so they are routing failures here as well.

    ``markers`` selects which proxy markers count. The default is the full
    ``_PROXY_ROUTING_ERRORS`` set, used by the unchecked reads to keep *every*
    routing 404 observable (a missing bot/device must never be misread as a
    missing file). The checked seams pass ``_DEVICE_UNAVAILABLE_PROXY_ERRORS``
    instead — there only the device-unavailability markers upgrade to
    :class:`DeviceOfflineError`; ``BOT_NOT_FOUND`` (the bot itself is gone, an
    authorization-level 404) is *not* device-offline and stays a bare 404 (see
    ``test_desktop_proxy_classifies_only_explicit_missing_device``).

    The cloud ``BaasInvokeTransport`` does not use this router — it resolves the device
    via ``get_http_info`` first and raises ``BaasServiceError`` when there is none — so
    this only ever fires on the desktop path. Checking it unconditionally is still safe:
    a device would not answer in the proxy's error shape.
    """
    try:
        payload = response.json()
    except ValueError:
        return False
    if not isinstance(payload, dict):
        return False
    # FastAPI nests ``HTTPException(detail=...)`` under "detail"; tolerate a bare body.
    detail = payload.get("detail")
    candidates = (detail, payload) if isinstance(detail, dict) else (payload,)
    return any(c.get("error") in markers for c in candidates)


# FastAPI's default body for an unrouted 404 — ``{"detail": "Not Found"}`` — is NOT
# the device file router's not-found verdict (an ``HTTPException`` whose detail is
# the ``FileNotFoundError`` text naming the path — see
# ``engine/community/api/file/router.py`` ``_map_fs_error``). Only the latter proves
# a delete's goal met on a retry; the generic text is route-level ambiguity and
# fails closed. Mirrors ``teclaw_device_filesystem._ROUTE_MISS_404_DETAIL``.
_ROUTE_MISS_404_DETAIL = "Not Found"


def _detail_names_target_path(detail: str, target_path: str) -> bool:
    """Whether *detail* names *target_path* as a path-suffix of the missing path.

    The device file router raises ``HTTPException(404, detail=str(FileNotFoundError))``
    — an ``[Errno 2] No such file or directory: '<path>'`` text — and the engine
    runs ``shutil.rmtree``/``remove`` on its *mounted* view of ``target_path``
    (the openclaw engine rewrites the address through ``_convert_path`` onto its
    ``/home/admin/.openclaw/...`` mount): the mount prefix ends in a regular path
    component (e.g. ``...openclaw``) and ``target_path`` — which itself starts with
    ``/`` — is appended directly, so ``target_path`` legitimately sits as a *suffix*
    of the named path with the mount prefix's last component char immediately before
    it (e.g. ``.../.openclaw/workspace/skills/bot1`` for ``target_path ==
    /workspace/skills/bot1``). A whole-token match that required a leading path
    separator before ``target_path`` would reject exactly this legitimate form and
    turn a real already-absent into ``False`` — regressing the bot-lifecycle
    acceptance-coverage gate (the earlier whole-token tightening did precisely this),
    so the leading side is *lenient*: the match recognises ``target_path`` as the
    trailing portion of the named path regardless of the mount prefix that precedes
    it.

    The trailing boundary is strict and is where the ambiguity is actually guarded:
    ``/`` deliberately does NOT count, so a 404 that names a descendant
    (``target_path + "/child"`` — a recursive ``rmtree`` that hit a vanishing
    child) or a longer name (``target_path + ".bak"`` / ``target_path + "bar"``)
    is NOT read as proof the requested tree is gone — a false ``True`` here would
    let the upstream clear its DB records for files that remain on disk, the
    fail-open the ``DeviceFileSystem.delete_tree`` contract forbids. Because
    ``target_path`` begins with ``/``, it cannot embed mid-segment in a longer
    prefix name either, so the leading leniency does not open a longer-prefix-name
    hole. A different path that merely *ends* in ``target_path``'s segments would
    also match — but the engine returns the converted form of *this* delete's
    target (not a different one), so that shape is not a realistic verdict for this
    request; the realistic ambiguity it can produce is a descendant, which the
    strict trailing boundary rejects.
    """
    if not target_path:
        return False
    start = 0
    length = len(target_path)
    while True:
        idx = detail.find(target_path, start)
        if idx == -1:
            return False
        after = detail[idx + length] if idx + length < len(detail) else ""
        # Trailing ``/`` => a descendant (``target_path + "/child"``); a trailing
        # component char => a longer name (``target_path + ".bak"``). Neither is
        # proof the target is gone, so neither counts — only end-of-string, a
        # quote, or whitespace after ``target_path`` does.
        after_ok = after == "" or after in "\"'" or after.isspace()
        if after_ok:
            return True
        start = idx + 1


def _engine_names_the_missing_path(
    response: httpx.Response, target_path: str
) -> bool:
    """Whether a 404 body is the device file router's not-found verdict for *target_path*.

    The device file router maps a missing target to
    ``HTTPException(404, detail=str(FileNotFoundError))`` — an error text that
    names the path (in the engine's mounted view — see
    :func:`_detail_names_target_path`) — while an unrouted path answers FastAPI's
    default ``{"detail": "Not Found"}`` and a transparent-proxy routing failure
    answers a structured dict (``{"error": "BOT_NOT_FOUND" | "NO_DEVICES_FOUND" |
    "NO_ACTIVE_DEVICES" | "MACHINE_NOT_FOUND", ...}``). Only a detail that names
    the very address this delete sent the device — as it appears in the
    engine's mounted 404 text, with a strict trailing boundary
    (:func:`_detail_names_target_path`) — is proof the target is absent; a 404
    naming a child (``target_path + "/descendant"`` — a recursive ``rmtree`` that
    hit a vanishing child) or a longer name (``target_path + ".bak"``) is
    ambiguity, as is anything unparseable, empty, dict-shaped, generic, or naming
    some other path. All such cases fail closed and must not be read as "already
    deleted" — the ``DeviceFileSystem.delete_tree`` contract requires ambiguous
    404s to fail closed. Mirrors ``teclaw_device_filesystem._engine_names_the_missing_path``;
    the leading leniency differs from teclaw's whole-token match because the
    ``_convert_path`` mount rewrite means ``target_path`` legitimately follows a
    mount-prefix component, not a path separator (see :func:`_detail_names_target_path`).

    Scope — where this verdict actually fires. The match is *literal*: it
    looks for the bytes of ``target_path`` (the address this delete sent the
    device, i.e. ``self._path_mapper(...)` in ``delete_tree``/``delete_file``)
    inside the 404 ``detail`` string. It therefore fires only when that sent
    address is what the engine names in the 404 — true for the passthrough /
    desktop / locally-translated transports, where ``target_path`` is the
    logical ``/workspace/<rel>`` namespace (or a host path the engine mounts
    and names by a simple prefix rewrite, so ``target_path`` survives as a
    path-suffix of the mounted text). It does *not* fire for production
    baas/OSS-view callers, whose ``build_workspace_mapper`` produced
    ``_path_mapper`` host address (``/aidesktop/.../openclaw/workspace/<rel>``)
    the engine then folds through ``_convert_path`` onto
    ``/home/admin/.openclaw/workspace/<rel>``: that mounted text does NOT
    contain the sent OSS-prefix ``target_path`` as a suffix, so
    :func:`_detail_names_target_path` returns ``False`` and the retry-404
    stays fail closed. That is the intended, fail-safe posture: the contract
    forbids reading an ambiguous/rewritten 404 as "already deleted", so a
    retry that finds the target gone reports the bounded-retry final
    ``False`` rather than a speculative ``True``; the upstream may then see a
    "delete failed" (DB record residue) instead of a 502 — no data loss, and
    the bounded retry still absorbs the original transient root cause. Do
    NOT treat the passthrough-form ``True`` tests as evidence that production
    host-path callers get the positive verdict; folding OSS host paths to the
    engine's mounted view would be a separate, deliberately-scoped change.
    """
    try:
        detail = response.json().get("detail")
    except Exception:
        return False
    if not isinstance(detail, str) or not detail.strip():
        return False
    if detail == _ROUTE_MISS_404_DETAIL:
        return False
    return _detail_names_target_path(detail, target_path)


def _is_structured_offline_failure(response: httpx.Response) -> bool:
    """True when a 5xx body is secbaas' steady structured-offline answer.

    The transparent-proxy ``invoke-http`` router answers a device that is
    known to be offline/unreachable with a JSON ``HTTPException`` whose
    ``detail`` dict's ``error`` is one of the provider-offline codes —
    ``MACHINE_OFFLINE`` / ``MACHINE_NOT_CONNECTED`` (HTTP 502) or
    ``DEVICE_OFFLINE`` (HTTP 503), per secbaas ``bot_service/http_router.py``
    — *before* the request reaches the device. That is a steady provider
    state, not a transient blip: replaying the delete cannot change it, so the
    delete retry short-circuits to ``False`` instead of burning its bounded
    latency budget. Anything unparseable, non-JSON, dict-less, or a different
    code (a generic 502/503, a ``BAD_GATEWAY`` 502 that may be transient)
    stays out and keeps its one retry — matching the live-incident-adjacent
    class the retry exists to absorb.
    """
    try:
        payload = response.json()
    except ValueError:
        return False
    if not isinstance(payload, dict):
        return False
    detail = payload.get("detail")
    candidates = (detail, payload) if isinstance(detail, dict) else (payload,)
    return any(
        c.get("error") in _DEVICE_OFFLINE_REMOVE_RESPONSE_CODES for c in candidates
    )


class BaasDeviceFileSystem(DeviceFileSystem):
    """DeviceFileSystem — 业务逻辑层,transport 由 dispatcher 注入。

    ``path_mapper`` translates the caller's logical path to the address the engine
    expects, applied before transport — mirrors :class:`ArcaDeviceFileSystem` and
    :class:`TeclawDeviceFileSystem`. The **dispatcher** always supplies it (built
    where ``core`` helpers are allowed) — a passthrough for the generic flow, the
    ``identity/<file>`` composer for the identity flow — so this plugin stays a
    ``core``-free leaf and never defaults the mapper itself. The identity mapper is
    bot-class-agnostic (personal + service bots).
    """

    missing_directory_is_authoritative = True

    def __init__(
        self,
        *,
        transport: BaasTransport,
        conn_info: dict[str, Any],
        path_mapper: Callable[[str], str],
    ):
        self._transport = transport
        self._path_mapper = path_mapper
        # for logging only
        self._bot_uuid: str = conn_info.get("paas_device_id", "")

    async def _read_post_with_transient_retry(
        self, path: str, *, json: dict[str, Any]
    ) -> httpx.Response:
        """One idempotent read POST, retried once on a transport timeout.

        ``list_dir`` and ``read_file`` are read-only against the device, so
        replaying them after a transport-level ``httpx.TimeoutException``
        cannot double an effect — the same reasoning the desktop pool's
        ``build_desktop_client`` and ``BaasInvokeTransport``'s 401 token refresh
        already apply to their retry points. Only timeouts qualify: an
        ``HTTPStatusError`` is the device *answering*, and re-asking it would
        re-run a verdict the contract above deliberately keeps observable.
        Exhausted retries re-raise the original exception untouched so callers
        keep distinguishing unavailability from the classified 404/400 verdicts.
        """
        for attempt in range(1, _TRANSIENT_READ_ATTEMPTS + 1):
            try:
                return await asyncio.to_thread(
                    self._transport.post, path, json=json,
                    timeout=_TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS,
                )
            except httpx.TimeoutException:
                if attempt == _TRANSIENT_READ_ATTEMPTS:
                    raise
                logger.warning(
                    "[%s] transport timeout on %s (attempt %d/%d), retrying",
                    type(self).__name__, path, attempt, _TRANSIENT_READ_ATTEMPTS,
                )
                await asyncio.sleep(
                    _TRANSIENT_READ_RETRY_BACKOFF_SECONDS
                    * (0.5 + random.random())
                )
        raise RuntimeError("unreachable")  # pragma: no cover

    async def list_dir_checked(
        self, dir_path: str, *, recursive: bool = False
    ) -> list[dict[str, Any]] | None:
        """List through the checked seam — mirror of :meth:`read_file_checked`.

        ``list_dir`` already classified every *status* verdict (device 404 →
        ``None``, its 400 → :class:`DevicePathIsNotDirectoryError`, proxy
        routing 404 → raise); what is left unclassified is exactly the
        transport failure this bug series samples: an ``httpx`` read timeout
        escaping as an unhandled 500 at the public listing endpoint. Route the
        non-status remainder through :func:`raise_if_unavailable` so capable
        callers (the openapi resources listing, via
        :func:`checked_list_dir`) get the envelope's
        ``DeviceConnectionUnavailableError`` → 502 semantics instead.
        """
        try:
            return await self.list_dir(dir_path, recursive=recursive)
        except httpx.HTTPStatusError as error:
            # ``list_dir`` already classified a device-level 404 to ``None``
            # and re-raised every proxy-routing 404 (it cannot tell absence
            # from "device gone"). The checked seam upgrades the latter to
            # :class:`DeviceOfflineError` so capable callers get the
            # envelope's 502/503 offline semantics — but only the device-
            # unavailability markers (``NO_DEVICES_FOUND`` and the
            # ``NO_ACTIVE_DEVICES`` / ``MACHINE_NOT_FOUND`` 404s secbaas'
            # ``invoke-http`` router raises before the request reaches the
            # device). ``BOT_NOT_FOUND`` is the bot itself being gone, a
            # binding/authorization-level 404 — not the device being offline —
            # so it stays a bare 404 here (see
            # ``test_desktop_proxy_classifies_only_explicit_missing_device``).
            if (
                isinstance(self._transport, DesktopBaasInvokeTransport)
                and error.response.status_code == 404
                and _is_proxy_routing_failure(
                    error.response, markers=_DEVICE_UNAVAILABLE_PROXY_ERRORS
                )
            ):
                raise DeviceOfflineError("Device is offline") from error
            raise
        except Exception as error:
            raise_if_unavailable(error)
            raise

    async def read_file_checked(self, file_path: str, *, enforce_download_limit: bool = False) -> bytes | None:
        try:
            return await self.read_file(file_path, enforce_download_limit=enforce_download_limit)
        except httpx.HTTPStatusError as error:
            # Mirror of :meth:`list_dir_checked`: a device-unavailability
            # routing 404 reaching this seam is the device gone, not the file
            # missing — upgrade ``NO_DEVICES_FOUND`` and the
            # ``NO_ACTIVE_DEVICES`` / ``MACHINE_NOT_FOUND`` router 404s to
            # :class:`DeviceOfflineError` for the checked caller, instead of
            # passing the new markers through as a bare 404. ``BOT_NOT_FOUND``
            # is *not* device-offline (the bot is gone, not the device) and
            # keeps raising bare — see :meth:`list_dir_checked` and the
            # ``test_desktop_proxy_classifies_only_explicit_missing_device``
            # contract.
            if (
                isinstance(self._transport, DesktopBaasInvokeTransport)
                and error.response.status_code == 404
                and _is_proxy_routing_failure(
                    error.response, markers=_DEVICE_UNAVAILABLE_PROXY_ERRORS
                )
            ):
                raise DeviceOfflineError("Device is offline") from error
            raise
        except Exception as error:
            raise_if_unavailable(error)
            raise

    async def _listed_entry_size(self, mapped_path: str) -> int | None:
        """Size of ``mapped_path``'s own entry from the device's own listing.

        Best-effort: any failure (transport error, failed listing, missing
        entry, entry without a usable size) returns ``None`` so the caller's
        pre-check is simply skipped — the read itself, and the 413 it can hit,
        remains the source of truth. Mirrors ``TeclawDeviceFileSystem``.
        """
        parent, _, fname = mapped_path.rpartition("/")
        try:
            resp = await asyncio.to_thread(
                self._transport.post, "/api/file/list",
                json={"dir_path": parent or mapped_path, "recursive": False},
            )
            resp.raise_for_status()
            entries = resp.json().get("data", {}).get("files", [])
            for entry in entries or []:
                if entry.get("name") == fname and not entry.get("is_dir"):
                    size = entry.get("size")
                    return size if isinstance(size, int) and size >= 0 else None
        except Exception as e:
            logger.debug(
                "[%s.read_file] size pre-check skipped: %s", type(self).__name__, e
            )
        return None

    async def read_file(
        self,
        file_path: str,
        *,
        enforce_download_limit: bool = False,
        preserve_read_errors: bool = False,
    ) -> bytes | None:
        # ``enforce_download_limit=True`` caps a whole-file download BEFORE the
        # bytes are pulled. The old claim that the transport "streams, so it is
        # ignored" was wrong: ``resp.content`` materializes the whole payload and
        # the device refuses oversized ones with HTTP 413 (observed online
        # reading multi-hundred-MB archives), exactly like Arca/Teclaw.
        file_path = self._path_mapper(file_path)
        logger.info(
            "[%s.read_file] bot_uuid=%s file=%s",
            type(self).__name__, self._bot_uuid, file_path,
        )
        if enforce_download_limit:
            # The read loads the whole file into memory, so an oversized
            # download is rejected before any byte is pulled, mirroring the
            # Arca/Teclaw guard. The listing is advisory only — no size known
            # means the read goes ahead and its own 413 is mapped below.
            size = await self._listed_entry_size(file_path)
            if size and size > _BAAS_DOWNLOAD_SIZE_LIMIT:
                logger.warning(
                    "[%s.read_file] too large for download: %s "
                    "(%d bytes, max %d)",
                    type(self).__name__, file_path, size, _BAAS_DOWNLOAD_SIZE_LIMIT,
                )
                raise FileTooLargeError(
                    f"File too large for download ({size} bytes, "
                    f"max {_BAAS_DOWNLOAD_SIZE_LIMIT} bytes). "
                    "Contact admin for assistance."
                )
        try:
            resp = await self._read_post_with_transient_retry(
                "/api/file/read",
                json={"file_path": file_path},
            )
            resp.raise_for_status()
            return resp.content
        except httpx.HTTPStatusError as e:
            # A 404 *from the device* is it answering "no such file", which the
            # ``DeviceFileSystem.read_file`` contract represents as ``None`` — the
            # same mapping ``TeclawDeviceFileSystem.read_file`` and
            # ``LocalDeviceFileSystem._baas_read_file`` (same ``/api/file/read``
            # endpoint) already apply. Keeping it here means core callers never have
            # to know this provider speaks HTTP.
            #
            # Not every 404 is the device's, though: on the desktop path the
            # transparent proxy answers 404 for its own routing failures, which mean
            # the bot/device is gone. Those must keep raising — see
            # ``_is_proxy_routing_failure``.
            #
            # Every other status propagates too, which is the point of the guard this
            # replaces: a swallowed 401 (missing x-proxypass-token) used to return
            # empty content that callers treated as "file gone", silently dropping
            # promoted files at draft→verify. Translating *only* a verified
            # device-level 404 keeps that failure impossible while honouring the
            # contract — absence and unavailability stay distinguishable.
            # Client verdicts below 500 (401/403/…) propagate raw and loud; the
            # upstream's own server errors (>=500) surface as the typed
            # DeviceConnectionUnavailableError instead of a raw crash, so the
            # caller's documented transient contract (console 503/WARNING, public
            # envelope 502) answers them instead of a generic 500.
            if e.response.status_code == 404 and not _is_proxy_routing_failure(
                e.response
            ):
                logger.debug(
                    "[%s.read_file] not found: %s", type(self).__name__, file_path
                )
                return None
            if e.response.status_code == 413:
                # The device refuses whole-file payloads above its own limit:
                # the file is there and is too large to be read through this
                # channel. One answer for "too large" regardless of who
                # noticed — the download endpoints map FileTooLargeError to
                # HTTP 413 and ``exists`` takes it as proof the file exists.
                logger.warning(
                    "[%s.read_file] too large for a device read (HTTP 413): %s",
                    type(self).__name__, file_path,
                )
                raise FileTooLargeError(
                    f"File too large for a device read (HTTP 413): {file_path}"
                ) from e
            if e.response.status_code >= 500:
                # The upstream (transparent proxy or the device's own file API)
                # answered with a server error — observed live as a proxypass
                # 500 on /api/file/read while the sandbox instance was in a
                # restart transitional state, its /api/engine/status still
                # 200. The device state is unknown, not confirmed offline, and
                # the read is expected to succeed later, so classify the
                # failure and keep it at WARNING instead of feeding the generic
                # 500+ERROR path that flooded the alarm pipeline.
                logger.warning(
                    "[%s.read_file] upstream HTTP %d, classified connection unavailable: %s",
                    type(self).__name__, e.response.status_code, file_path,
                )
                raise_if_unavailable(e)
            logger.error(
                "[%s.read_file] HTTP %d: %s",
                type(self).__name__, e.response.status_code, file_path,
            )
            raise
        except Exception as e:
            logger.error("[%s.read_file] error: %s", type(self).__name__, e)
            raise

    async def write_file(self, file_path: str, content: bytes) -> None:
        """Must raise on failure — caller relies on it as upload-failed signal."""
        file_path = self._path_mapper(file_path)
        logger.info(
            "[%s.write_file] bot_uuid=%s file=%s size=%d",
            type(self).__name__, self._bot_uuid, file_path, len(content),
        )
        try:
            resp = await asyncio.to_thread(
                self._transport.post_multipart,
                "/api/file/upload",
                files={"file": (file_path, content)},
                data={"target_path": file_path},
            )
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 403 and len(e.response.content) <= 4096:
                try:
                    body = e.response.json()
                except ValueError:
                    body = None
                if isinstance(body, dict) and body.get("detail") == {"code": "filesystem_read_only"}:
                    raise DeviceFileSystemReadOnlyError("Target filesystem is read-only") from e
            logger.error(
                "[%s.write_file] HTTP %d for %s: %s",
                type(self).__name__, e.response.status_code, file_path, e,
            )
            raise
        except Exception as e:
            logger.error(
                "[%s.write_file] error for %s: %s",
                type(self).__name__, file_path, e,
            )
            raise

    async def delete_tree(self, dir_path: str) -> bool:
        """Remove the complete package tree through one ``/api/file/rmtree``.

        A tree delete is idempotent, so one transient failure (a transport
        error, or a server-error status — see the module comment) gets
        exactly one bounded retry (:meth:`_remove_idempotent`); every
        verdict-class failure keeps the historical single-shot ``False``.
        """
        dir_path = self._path_mapper(dir_path)
        logger.info(
            "[%s.delete_tree] bot_uuid=%s dir=%s",
            type(self).__name__, self._bot_uuid, dir_path,
        )
        return await self._remove_idempotent(
            dir_path, op="delete_tree", endpoint="/api/file/rmtree"
        )

    async def delete_file(self, file_path: str) -> bool:
        """Remove one file through ``/api/file/remove``, idempotently.

        Same bounded-retry split as :meth:`delete_tree`: transient failures
        retry exactly once, verdict failures stay single-shot ``False``.
        """
        file_path = self._path_mapper(file_path)
        logger.info(
            "[%s.delete_file] bot_uuid=%s file=%s",
            type(self).__name__, self._bot_uuid, file_path,
        )
        return await self._remove_idempotent(
            file_path, op="delete_file", endpoint="/api/file/remove"
        )

    async def _remove_idempotent(
        self, target_path: str, *, op: str, endpoint: str
    ) -> bool:
        """One idempotent device remove for ``target_path``, one bounded retry.

        ``delete_tree`` and ``delete_file`` land here: both surface a failed
        delete to the caller as ``False`` (the HTTP adapters turn that into
        their failure status). A transient failure — transport-level
        (:class:`httpx.RequestError`: timeout, reset, unreachable) or a
        server-error status in ``_REMOVE_RETRYABLE_STATUS_CODES`` (the 5xx
        class the live incident observed) — is retried exactly once after a
        short backoff. Retrying stops there: two transient failures in a row
        surface ``False`` like before.

        A steady structured-offline 502/503 never gets that retry: secbaas'
        transparent-proxy ``invoke-http`` router answers
        ``MACHINE_OFFLINE`` / ``MACHINE_NOT_CONNECTED`` / ``DEVICE_OFFLINE``
        *before* the request reaches the device, a steady provider state the
        replay cannot change, so a delete that hits it short-circuits to
        ``False`` right away instead of burning the latency budget against a
        device known to be down (``_is_structured_offline_failure``). A
        permanent 5xx outside the retryable set (``501`` capability-declined,
        ``505+``) likewise gets no replay.

        Status answers are final on the attempt that produced them, with one
        nuance: the retry's 404 is the goal met ONLY when the body is the
        device file router's own not-found verdict for the address *this*
        ``target_path`` sent the device — a JSON ``detail`` string that names
        that sent ``target_path`` (as a path-suffix of the engine's mounted
        text — ``_engine_names_the_missing_path`` /
        :func:`_detail_names_target_path`, the teclaw precedent with the
        leading leniency the engine's ``_convert_path`` mount rewrite
        requires). Because the match is literal, the positive verdict fires
        only for the passthrough / desktop / locally-translated transports
        whose ``target_path`` survives the engine's mount rewrite as a suffix
        of the 404 text; for production baas/OSS-view callers the engine
        rewrites ``target_path`` through ``_convert_path`` onto a mounted path
        that no longer contains the sent OSS-prefix ``target_path``, so the
        retry-404 correctly stays fail-closed there (see
        :func:`_engine_names_the_missing_path` for the scope and the
        fail-safe rationale). A 404 that names a descendant
        (``target_path + "/child"`` — a recursive ``rmtree`` that hit a
        vanishing child) or a longer name (``target_path + ".bak"``) is NOT
        proof the requested tree is gone and fails closed, so stale files
        cannot be left on disk with their DB records cleared. Every other
        retry-404 fails closed too: transparent-proxy routing failures
        (``BOT_NOT_FOUND`` / ``NO_DEVICES_FOUND`` / ``NO_ACTIVE_DEVICES`` /
        ``MACHINE_NOT_FOUND`` — the bot/device is gone, not the file),
        FastAPI's generic ``{"detail": "Not Found"}`` route miss, and any
        ambiguous/empty/non-JSON body all return ``False``, honouring the
        ``DeviceFileSystem.delete_tree`` contract's fail-closed requirement
        for ambiguous 404s. The final failure keeps the historical ERROR line
        byte-for-byte; the only new lines are one WARNING before the retry and
        one INFO when the retry's named-path verdict proves the goal met.
        """
        for attempt in range(_REMOVE_MAX_ATTEMPTS):
            try:
                resp = await asyncio.to_thread(
                    self._transport.post, endpoint,
                    json={"target_path": target_path},
                    timeout=_TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS,
                )
                resp.raise_for_status()
                return True
            except httpx.HTTPStatusError as e:
                if (
                    attempt > 0
                    and e.response.status_code == 404
                    and _engine_names_the_missing_path(e.response, target_path)
                ):
                    logger.info(
                        "[%s.%s] already absent after retry: %s",
                        type(self).__name__, op, target_path,
                    )
                    return True
                if (
                    e.response.status_code in (502, 503)
                    and _is_structured_offline_failure(e.response)
                ):
                    # A steady provider-offline answer (not a transient
                    # blip): the replay cannot reach a device the router
                    # already says is down, so fail closed at once instead
                    # of spending the bounded retry against it. Kept at
                    # WARNING (not ERROR) like the >= 500 retry/abstain
                    # arms: this is unavailability, not a defect — same
                    # posture as ``list_dir``'s classified 5xx.
                    logger.warning(
                        "[%s.%s] structured device-offline response "
                        "(HTTP %d) — not retrying: %s",
                        type(self).__name__, op,
                        e.response.status_code, e,
                    )
                    return False
                if (
                    e.response.status_code in _REMOVE_RETRYABLE_STATUS_CODES
                    and attempt + 1 < _REMOVE_MAX_ATTEMPTS
                ):
                    logger.warning(
                        "[%s.%s] server failure on attempt %d/%d, "
                        "retrying once: %s: %s",
                        type(self).__name__, op, attempt + 1,
                        _REMOVE_MAX_ATTEMPTS, target_path, e,
                    )
                    await asyncio.sleep(_REMOVE_RETRY_BACKOFF_SECONDS)
                    continue
                logger.error("[%s.%s] error: %s", type(self).__name__, op, e)
                return False
            except httpx.RequestError as e:
                if attempt + 1 >= _REMOVE_MAX_ATTEMPTS:
                    logger.error("[%s.%s] error: %s", type(self).__name__, op, e)
                    return False
                logger.warning(
                    "[%s.%s] transport failure on attempt %d/%d, "
                    "retrying once: %s: %s",
                    type(self).__name__, op, attempt + 1,
                    _REMOVE_MAX_ATTEMPTS, target_path, e,
                )
                await asyncio.sleep(_REMOVE_RETRY_BACKOFF_SECONDS)
            except Exception as e:
                logger.error("[%s.%s] error: %s", type(self).__name__, op, e)
                return False
        return False

    async def list_dir(
        self, dir_path: str, *, recursive: bool = False
    ) -> list[dict[str, Any]] | None:
        dir_path = self._path_mapper(dir_path)
        logger.info(
            "[%s.list_dir] bot_uuid=%s dir=%s recursive=%s",
            type(self).__name__, self._bot_uuid, dir_path, recursive,
        )
        try:
            resp = await self._read_post_with_transient_retry(
                "/api/file/list",
                json={"dir_path": dir_path, "recursive": recursive},
            )
            resp.raise_for_status()
            result = resp.json()
            return result.get("data", {}).get("files", [])
        except httpx.HTTPStatusError as e:
            # Match the ``DeviceFileSystem`` contract: a device-level 404 means
            # the directory is absent. This is common for first-use staging and
            # rollback paths, and callers already distinguish ``None`` from an
            # empty directory. Keep proxy routing 404s observable: they mean the
            # request never reached the device, so treating them as absence would
            # hide an unavailable Bot/device.
            if e.response.status_code == 404 and not _is_proxy_routing_failure(
                e.response
            ):
                logger.debug(
                    "[%s.list_dir] not found: %s", type(self).__name__, dir_path
                )
                return None
            if is_not_directory_error(e):
                # The engine's file API answers "path is a file" with HTTP 400
                # (its mapping of ``NotADirectoryError``), which is a caller
                # verdict, not a device fault — the same closed verdict
                # ``exists`` already consumes below. Re-raise it as the domain
                # error instead of an ERROR-grade alarm + raw transport
                # status: an admin clicking a file in the workspace tree used
                # to surface as an online-error sample.
                logger.debug(
                    "[%s.list_dir] path is a file: %s",
                    type(self).__name__, dir_path,
                )
                raise DevicePathIsNotDirectoryError(
                    f"Path is not a directory: {dir_path}"
                ) from e
            if e.response.status_code >= 500:
                # The upstream (transparent proxy or the device's own file API)
                # answered with a server error — observed live as a proxypass
                # 500/502 on /api/file/list while the sandbox instance was in a
                # restart transitional state, its other endpoints still
                # answering 200 in the same trace. The device state is unknown,
                # not confirmed offline, and the listing is expected to succeed
                # later, so classify it and keep it at WARNING instead of
                # feeding the generic ERROR+raw-raise path that floods the
                # online-error pipeline. Mirrors the read_file classification
                # of the same transitional window (PR #5791).
                logger.warning(
                    "[%s.list_dir] upstream HTTP %d, classified connection unavailable: %s",
                    type(self).__name__, e.response.status_code, dir_path,
                )
                # Termination invariant: for the HTTPStatusError we just
                # classified, raise_if_unavailable ALWAYS raises (the >= 500
                # arm raises DeviceConnectionUnavailableError before returning).
                # That is what keeps this branch from falling through to the
                # ERROR+raw-raise path below — if the helper ever became
                # permitted to return, this call site must gain an explicit
                # raise of its own.
                raise_if_unavailable(e)
            logger.error(
                "[%s.list_dir] HTTP %d: %s",
                type(self).__name__, e.response.status_code, dir_path,
            )
            raise
        except Exception as e:
            # Transient transport failures are what ``list_dir_checked``
            # classifies (``raise_if_unavailable``) into the envelope's
            # DeviceConnectionUnavailableError → 502/503 semantics, so once the
            # retry budget is spent they are bounded blips, not defects — log
            # them at WARNING, mirroring the 5xx-transient classification path,
            # so a prolonged stall does not keep emitting ERROR-grade alarms
            # after classification. Everything the classifier does NOT own
            # (programming errors, hard statuses, unexpected exceptions) keeps
            # the ERROR + stacktrace the fail-closed contract demands.
            if isinstance(e, (httpx.RequestError, BaasTransientServiceError)):
                logger.warning(
                    "[%s.list_dir] transient transport failure "
                    "(classified as device unavailability): %s",
                    type(self).__name__, e,
                )
            else:
                logger.error("[%s.list_dir] error: %s", type(self).__name__, e)
            raise

    async def exists(self, path: str) -> bool:
        # ``exists`` is a boolean probe, so a genuine 404 is the answer (False), not
        # an error — but auth/server failures must still surface (don't swallow).
        # ``read_file`` already maps 404 → ``None``; anything it still raises is a
        # non-404 failure that must propagate, so it is deliberately not caught here —
        # except ``FileTooLargeError``: a 413 proves the file is there, it is only
        # too large to be read whole.
        try:
            content = await self.read_file(path)
        except FileTooLargeError:
            # An oversized file was refused by the read — it still exists.
            return True
        if content is not None:
            return True
        try:
            files = await self.list_dir(path)
        except DevicePathIsNotDirectoryError:
            # ``list_dir`` classified the engine's "path is a file" verdict
            # (HTTP 400). A concurrent writer can create the file after the
            # first read returned 404 but before this directory probe lands.
            # Re-read once; only verified content turns the probe into True.
            # Otherwise the classified verdict remains observable.
            if await self.read_file(path) is not None:
                return True
            raise
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return False
            raise
        return files is not None


class DesktopBaasDeviceFileSystem(BaasDeviceFileSystem):
    """desktop 链路 — 业务逻辑 100% 继承父类,dispatcher 注入
    DesktopBaasInvokeTransport(自拼 URL)。

    存在目的:日志 / trace 一眼能识别 desktop 链路。
    """
    pass
