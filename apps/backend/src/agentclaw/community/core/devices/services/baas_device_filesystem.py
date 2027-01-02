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
# never "that file does not exist".
_PROXY_ROUTING_ERRORS = frozenset({"BOT_NOT_FOUND", "NO_DEVICES_FOUND"})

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
# original exception. Reads only — write/delete/rmtree are not idempotent and
# must never be replayed.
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


def _is_proxy_routing_failure(response: httpx.Response) -> bool:
    """True when a 404 came from the transparent proxy rather than from the device.

    ``DesktopBaasInvokeTransport`` reaches the device through secbaas'
    ``/api/v1/bots/{tenant}/{bot_uuid}/invoke-http/{port}{path}`` router, which raises
    ``HTTPException(404, detail={"error": "BOT_NOT_FOUND" | "NO_DEVICES_FOUND", ...})``
    when it cannot route to a device — *before* the request reaches the device at all
    (``invoke_http_in_bot``). A device that simply lacks the file also answers 404, and
    the proxy passes that status straight through, so the status code alone cannot tell
    "no such file" from "no such bot"; only the body can.

    Anything that is not one of the proxy's own markers is read as the device's own
    answer, because the proxy emits only these two 404s itself — every other 404
    travelled through it from the device. (Its "no active devices" case is a 503, so it
    never reaches this branch.)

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
    return any(c.get("error") in _PROXY_ROUTING_ERRORS for c in candidates)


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
            if (
                isinstance(self._transport, DesktopBaasInvokeTransport)
                and error.response.status_code == 404
            ):
                try:
                    payload = error.response.json()
                except ValueError:
                    payload = None
                detail = payload.get("detail") if isinstance(payload, dict) else None
                if isinstance(detail, dict) and detail.get("error") == "NO_DEVICES_FOUND":
                    raise DeviceOfflineError("Device is offline") from error
            raise
        except Exception as error:
            raise_if_unavailable(error)
            raise

    async def read_file_checked(self, file_path: str, *, enforce_download_limit: bool = False) -> bytes | None:
        try:
            return await self.read_file(file_path, enforce_download_limit=enforce_download_limit)
        except httpx.HTTPStatusError as error:
            if isinstance(self._transport, DesktopBaasInvokeTransport) and error.response.status_code == 404:
                try:
                    payload = error.response.json()
                except ValueError:
                    payload = None
                detail = payload.get("detail") if isinstance(payload, dict) else None
                if isinstance(detail, dict) and detail.get("error") == "NO_DEVICES_FOUND":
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
        dir_path = self._path_mapper(dir_path)
        logger.info(
            "[%s.delete_tree] bot_uuid=%s dir=%s",
            type(self).__name__, self._bot_uuid, dir_path,
        )
        try:
            resp = await asyncio.to_thread(
                self._transport.post,
                "/api/file/rmtree",
                json={"target_path": dir_path},
            )
            resp.raise_for_status()
            return True
        except httpx.HTTPStatusError as e:
            if e.response.status_code >= 500:
                # The upstream (transparent proxy or device file API) answered
                # with a server error — observed live the same way as ``list_dir``:
                # a 5xx on this endpoint while the sandbox pod is in a restart
                # transitional state, its sibling endpoints still answering 200
                # in the same trace. The device cannot serve the delete right
                # now, which is a temporary connection unavailability, NOT a
                # definitive "the device refused to delete" verdict. A *positive*
                # 5xx response (raise_if_unavailable →
                # DeviceConnectionUnavailableError) lets the public routes answer
                # a bounded 502/503 "temporarily unavailable" instead of flooding
                # the online-error pipeline as ``[Public 502] ... Delete storage
                # failed`` defect samples — the same classification ``list_dir``/
                # ``read_file`` already apply (PR #5791). 4xx stays a
                # device-semantic refusal (False). One-shot: a 5xx is not retried,
                # the raise is a terminal classification that surfaces a
                # retry-eligible 503 to the caller.
                logger.warning(
                    "[%s.delete_tree] upstream HTTP %d, classified connection unavailable: %s",
                    type(self).__name__, e.response.status_code, dir_path,
                )
                raise_if_unavailable(e)
            logger.error(
                "[%s.delete_tree] HTTP %d: %s",
                type(self).__name__, e.response.status_code, dir_path,
            )
            return False
        except Exception as e:
            # Transport faults (connect error / read timeout — httpx.RequestError)
            # and any non-HTTP exception mean the upstream never returned a
            # positive verdict: the post-delete state is unknown, and a mutation
            # on unknown state is fail-closed — return False rather than claim
            # success or raise. This preserves the existing bool contract for
            # delete_tree/delete_file (``DeviceFileSystem``: a device error
            # returns False) that every bool-shaped caller — including the
            # fire-and-forget legacy DELETE path — depends on, and keeps the
            # one-shot no-retry guarantee for mutated state. A positive 5xx
            # *response* is still classified above; a silent transport fault is
            # not a classification signal here.
            logger.error("[%s.delete_tree] error: %s", type(self).__name__, e)
            return False

    async def delete_file(self, file_path: str) -> bool:
        file_path = self._path_mapper(file_path)
        logger.info(
            "[%s.delete_file] bot_uuid=%s file=%s",
            type(self).__name__, self._bot_uuid, file_path,
        )
        try:
            resp = await asyncio.to_thread(
                self._transport.post,
                "/api/file/remove",
                json={"target_path": file_path},
            )
            resp.raise_for_status()
            return True
        except httpx.HTTPStatusError as e:
            if e.response.status_code >= 500:
                # Same transitional-upstream 5xx classification as
                # ``delete_tree`` and ``list_dir``: a server error on the
                # remove endpoint is temporary unavailability, not a refusal —
                # a *positive* 5xx response is classified (raise_if_unavailable
                # → DeviceConnectionUnavailableError) so the public delete keeps
                # a bounded "temporarily unavailable" answer instead of a "Delete
                # storage failed" defect sample. 4xx stays the device-semantic
                # refusal (False). One-shot: a 5xx is not retried, the raise is a
                # terminal classification that surfaces a retry-eligible 503.
                logger.warning(
                    "[%s.delete_file] upstream HTTP %d, classified connection unavailable: %s",
                    type(self).__name__, e.response.status_code, file_path,
                )
                raise_if_unavailable(e)
            logger.error(
                "[%s.delete_file] HTTP %d: %s",
                type(self).__name__, e.response.status_code, file_path,
            )
            return False
        except Exception as e:
            # Same fail-closed bool contract as ``delete_tree``: a transport fault
            # (httpx.RequestError) or any non-HTTP exception means the upstream
            # never returned a positive verdict, so the post-delete state is
            # unknown — return False rather than claim success or raise. A
            # positive 5xx *response* is still classified above.
            logger.error("[%s.delete_file] error: %s", type(self).__name__, e)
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
