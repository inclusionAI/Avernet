"""TeclawDeviceFileSystem — teclaw file edits forwarded per-file to the engine.

Like Baas/Arca, every read **and write** is a per-file call to the engine's HTTP
file API; the **engine** owns its NAS/ossfs mount and does the landing. So
``write_file`` → ``/api/v1/file/upload`` (multipart), ``delete_file`` →
``/api/v1/file/remove`` and ``delete_tree`` → the same recursive-capable
``/api/v1/file/remove``, ``read_file`` → ``/api/v1/file/read``, ``list_dir`` →
``/api/v1/file/list``. There is **no** OSS materialize and **no** whole-artifact
redeliver on an edit — the running container is the source of truth for a bot's
files. (Files are carried to a new version only at draft→verify / verify→publish,
by a separate promotion step that gathers from the engine into OSS + composes
refs.)

The engine path is ``path_mapper(file_path)`` — the engine-relative form under one
of two namespaces: ``/workspace/...`` (resources) or ``/identity/...`` (identity).
See ``core/config_compose/teclaw_paths.to_engine_relative``. The engine's
``_convert_path`` maps that onto its mount.

Transport: the container is reached through the **agentclawproxy** gateway
(``http_url`` is ``{base}/proxypass/{target}{path}``, same gateway ARCA uses),
authenticated with ``x-proxypass-token`` — NOT the secbaas invoke-http tunnel's
``openclawToken``. Calls go through the injected ``BaasInvokeTransport`` (the
same cloud transport :class:`BaasDeviceFileSystem` uses), which resolves the
proxypass ``http_url`` + proxy token via ``get_http_info`` (from the teclaw
``conn_info``'s ``bind_id`` + ``engine_port`` + ``tenant``) and caches that
resolution per engine path for the life of this instance. Every ``read_file``
hits the same ``/api/v1/file/read`` path, so a promotion sweep over N files costs
one binding lookup + one BaaS ``/http-info`` round trip, not N. The transport is
synchronous, so calls run on a thread.
"""
from __future__ import annotations

import asyncio
from pathlib import PurePosixPath
from typing import Any, Callable

import httpx

from agentclaw.community.log import get_logger
from agentclaw.community.core.devices.services.baas_invoke_transport import (
    BaasTransport,
)
from agentclaw.community.core.devices.services.device_filesystem import (
    DeviceFileSystem,
    FileTooLargeError,
)
from agentclaw.community.core.devices.services.device_read_errors import raise_if_unavailable

logger = get_logger()

# The engine answers a read with the whole file as one HTTP payload, and refuses
# payloads above its own limit with 413 — so a teclaw read is a whole-file-into-
# memory read exactly like Arca's, and a download must be size-capped BEFORE the
# bytes are pulled (the same 100 MB cap ``ArcaDeviceFileSystem`` enforces for
# ``enforce_download_limit=True``).
_TECLAW_DOWNLOAD_SIZE_LIMIT = 100 * 1024 * 1024  # 100 MB

# ``/api/v1/file/remove`` is idempotent, and a transport-level failure (a read
# timeout, a reset connection) says nothing about whether the engine landed the
# request: a live incident showed one remove waiting out its full 30s timeout and
# the same remove answering in ~8s when retried a fraction of a second later.
# Exactly one bounded retry covers that transient class instead of failing a
# user-visible delete; a genuinely unreachable device still fails after two
# attempts.
#
# The engine's own 5xx answer joins the same retry budget: a second live
# incident (2026-12-29, a manifest resources clear whose one-shot
# ``/api/v1/file/remove`` answered 500) recovered when the very same remove was
# re-issued minutes later — a 5xx is the engine reporting that its own attempt
# failed, not a refusal of the (idempotent) delete, so re-issuing it cannot
# mask a verdict the engine actually intends to keep. Refusal answers —
# 401/403/400/404 — are still never replayed; see
# ``TeclawDeviceFileSystem._remove_idempotent``.
_REMOVE_MAX_ATTEMPTS = 2
_REMOVE_RETRY_BACKOFF_SECONDS = 1.0

# FastAPI's default body for an unrouted 404 — ``{"detail": "Not Found"}`` —
# is NOT the engine file router's not-found verdict (an ``HTTPException`` whose
# detail is the ``FileNotFoundError`` text naming the path). Only the latter
# proves a delete's goal met on a retry; the generic text is route-level
# ambiguity and fails closed. The proxy gateway never injects a 404 of its
# own (it answers 400/401/502 and forwards the engine's status unchanged).
_ROUTE_MISS_404_DETAIL = "Not Found"


def _engine_names_the_missing_path(response: httpx.Response) -> bool:
    """Whether a 404 body is the engine's not-found verdict, not a route miss.

    The engine file router maps a missing target to
    ``HTTPException(404, detail=str(FileNotFoundError))`` — an error text that
    names the path — while an unrouted path answers FastAPI's default
    ``{"detail": "Not Found"}``. Anything unparseable, empty, or the generic
    route-miss text is ambiguity and must not be read as "already deleted".
    """
    try:
        detail = response.json().get("detail")
    except Exception:
        return False
    return (
        isinstance(detail, str)
        and bool(detail.strip())
        and detail != _ROUTE_MISS_404_DETAIL
    )


class TeclawDeviceFileSystem(DeviceFileSystem):
    """Forward teclaw file reads/writes per-file to the engine (no OSS/redeliver)."""

    def __init__(
        self,
        *,
        transport: BaasTransport,
        conn_info: dict[str, Any],
        path_mapper: Callable[[str], str],
    ) -> None:
        """
        Args:
            transport: Issues the per-file engine-API calls over the agentclawproxy
                gateway — a ``BaasInvokeTransport`` the resolver builds from this
                ``conn_info``'s ``bind_id`` (``ac_entity_device_binding.id``),
                ``engine_port`` and ``tenant``, exactly like
                :class:`BaasDeviceFileSystem`. It caches the resolved ``http_info``
                per path and refreshes it once on a 401.
            conn_info: Teclaw connection info (``build_baas_conn_info_for_http``
                output); only ``paas_device_id`` is read here, for log lines.
            path_mapper: Maps a device host path (or namespace-relative logical
                path) to the **engine-relative** form under ``/workspace`` or
                ``/identity`` — the path the engine knows the file by. Injected
                (``teclaw_paths.to_engine_relative``) so this plugin stays a
                ``core``-free leaf.
        """
        self._transport = transport
        self._path_mapper = path_mapper
        # for log lines only
        self._bot_uuid: str = conn_info.get("paas_device_id", "")

    async def write_file(self, file_path: str, content: bytes) -> None:
        """Forward the write to the engine's per-file upload API.

        The engine path is ``path_mapper(file_path)`` — the engine-relative
        ``/workspace/...`` or ``/identity/...`` form. Uploaded as multipart
        (``file`` part + authoritative ``target_path`` field), matching the
        ARCA Bolt upload contract. Raises on non-2xx — callers rely on
        ``write_file`` raising as the write-failed signal.
        """
        engine_path = self._path_mapper(file_path)
        logger.info(
            "[TeclawDeviceFileSystem.write_file] bot_uuid=%s file=%s size=%d",
            self._bot_uuid, engine_path, len(content),
        )
        response = await asyncio.to_thread(
            self._transport.post_multipart,
            "/api/v1/file/upload",
            files={"file": (engine_path, content)},
            data={"target_path": engine_path},
        )
        response.raise_for_status()

    async def delete_file(self, file_path: str) -> bool:
        """Forward a single-file delete to the engine (``/api/v1/file/remove``).

        A delete is idempotent, so one transport-level failure — or one engine
        5xx, its report that its own attempt failed — gets a single bounded
        retry (:meth:`_remove_idempotent`); every other failure keeps the
        historical single-shot ``False``.
        """
        engine_path = self._path_mapper(file_path)
        return await self._remove_idempotent(
            engine_path,
            op="delete_file",
            removed_log="[TeclawDeviceFileSystem.delete_file] removed %s",
        )

    async def delete_tree(self, dir_path: str) -> bool:
        """Ask teclaw to remove the complete directory tree in one operation.

        On the first attempt only a 2xx response counts as success — the
        engine's refusal answers are never replayed. A transport-level
        failure is different: it says nothing about whether the engine landed
        the request, so it gets exactly one bounded retry; the engine's own
        5xx — its report that its recursive attempt failed, not a refusal —
        shares that single retry (the 2026-12-29 incident class recovered on
        the identical re-issuance). When the retry answers the engine's
        not-found 404 (proven by body, not by status alone — see
        :meth:`_remove_idempotent`), the first attempt is taken to have
        landed and the tree is gone.
        """
        engine_dir = self._path_mapper(dir_path)
        return await self._remove_idempotent(
            engine_dir,
            op="delete_tree",
            removed_log="[TeclawDeviceFileSystem.delete_tree] removed tree %s",
        )

    async def _remove_idempotent(
        self, engine_path: str, *, op: str, removed_log: str
    ) -> bool:
        """One engine remove for ``engine_path``, with a single bounded retry.

        ``delete_file`` and ``delete_tree`` land here: both go through the same
        recursive-capable ``/api/v1/file/remove``, and both surface a failed
        delete to the caller as ``False`` (the HTTP adapters turn that into
        their failure status).

        A transport-level failure (:class:`httpx.RequestError` — timeout,
        connection reset, unreachable) is retried exactly once after a short
        backoff, because the fate of the first request is unknown and the live
        incident class recovers on a retry. The engine's own 5xx answer shares
        that same single retry: a 5xx is the engine reporting that its own
        attempt failed — not a refusal of an idempotent delete — and the
        2026-12-29 incident class recovered when the identical remove was
        re-issued minutes later. Retrying stops there: a device that cannot
        answer twice in a row is surfaced as ``False`` like before, and
        the retry re-resolves ``http_info`` naturally (its 30s TTL has expired
        by the time a 30s timeout fires).

        The engine's refusal answers are final on the attempt that produced
        them: 2xx success stands, and 401/403 authorization, 400 validation
        and 404 are never replayed — replaying would re-run a mutating call
        against the engine's refusal or mask its verdict. The one nuance
        is the retry's 404: the engine file router answers a missing target
        with ``HTTPException(404, detail=str(FileNotFoundError))`` while an
        unrouted path answers FastAPI's ``{"detail": "Not Found"}``, and the
        proxy never injects a 404 of its own — so a retry-404 whose body
        detail is a non-empty string other than the generic route-miss text
        proves the first attempt landed (the target is gone: the delete's goal
        is met). Any other 404 body is ambiguity and stays ``False``.
        """
        for attempt in range(_REMOVE_MAX_ATTEMPTS):
            try:
                response = await asyncio.to_thread(
                    self._transport.post, "/api/v1/file/remove",
                    json={"target_path": engine_path},
                )
                response.raise_for_status()
                logger.info(removed_log, engine_path)
                return True
            except httpx.HTTPStatusError as e:
                if (
                    attempt > 0
                    and e.response.status_code == 404
                    and _engine_names_the_missing_path(e.response)
                ):
                    logger.info(
                        "[TeclawDeviceFileSystem.%s] %s already removed on retry",
                        op, engine_path,
                    )
                    return True
                if (
                    e.response.status_code >= 500
                    and attempt + 1 < _REMOVE_MAX_ATTEMPTS
                ):
                    logger.warning(
                        "[TeclawDeviceFileSystem.%s] server error on attempt "
                        "%d/%d, retrying: %s: %s",
                        op, attempt + 1, _REMOVE_MAX_ATTEMPTS, engine_path, e,
                    )
                    await asyncio.sleep(_REMOVE_RETRY_BACKOFF_SECONDS)
                    continue
                logger.error(
                    "[TeclawDeviceFileSystem.%s] error: %s: %s", op, engine_path, e
                )
                return False
            except httpx.RequestError as e:
                if attempt + 1 >= _REMOVE_MAX_ATTEMPTS:
                    logger.error(
                        "[TeclawDeviceFileSystem.%s] error: %s: %s", op, engine_path, e
                    )
                    return False
                logger.warning(
                    "[TeclawDeviceFileSystem.%s] transport failure on attempt "
                    "%d/%d, retrying once: %s: %s",
                    op, attempt + 1, _REMOVE_MAX_ATTEMPTS, engine_path, e,
                )
                await asyncio.sleep(_REMOVE_RETRY_BACKOFF_SECONDS)
            except Exception as e:
                logger.error(
                    "[TeclawDeviceFileSystem.%s] error: %s: %s", op, engine_path, e
                )
                return False
        return False

    async def read_file_checked(self, file_path: str, *, enforce_download_limit: bool = False) -> bytes | None:
        try:
            return await self.read_file(file_path, enforce_download_limit=enforce_download_limit, preserve_read_errors=True)
        except Exception as error:
            raise_if_unavailable(error)
            raise

    async def _listed_entry_size(self, engine_path: str) -> int | None:
        """Size of ``engine_path``'s own entry from the engine's own listing.

        Best-effort: any failure (transport error, failed listing, missing
        entry, entry without a usable size) returns ``None`` so the caller's
        pre-check is simply skipped — the read itself, and the 413 it can hit,
        remains the source of truth.
        """
        parent, _, fname = engine_path.rpartition("/")
        try:
            response = await asyncio.to_thread(
                self._transport.post, "/api/v1/file/list",
                json={"dir_path": parent or engine_path, "recursive": False},
            )
            response.raise_for_status()
            entries = response.json().get("data", {}).get("files", [])
            for entry in entries or []:
                if entry.get("name") == fname and not entry.get("is_dir"):
                    size = entry.get("size")
                    return size if isinstance(size, int) and size >= 0 else None
        except Exception as e:
            logger.debug(
                "[TeclawDeviceFileSystem.read_file] size pre-check skipped: %s", e
            )
        return None

    async def read_file(
        self,
        file_path: str,
        *,
        enforce_download_limit: bool = False,
        preserve_read_errors: bool = False,
    ) -> bytes | None:
        # Address the engine by the canonical key (same as the artifact ref / OSS
        # key), not the raw host path — that's the path the engine knows the file by.
        engine_path = self._path_mapper(file_path)
        logger.info(
            "[TeclawDeviceFileSystem.read_file] bot_uuid=%s file=%s",
            self._bot_uuid, engine_path,
        )
        if enforce_download_limit:
            # The read loads the whole file into memory, so an oversized
            # download is rejected before any byte is pulled, mirroring the
            # Arca guard. The listing is advisory only — no size known means
            # the read goes ahead and its own 413 is mapped below.
            size = await self._listed_entry_size(engine_path)
            if size and size > _TECLAW_DOWNLOAD_SIZE_LIMIT:
                logger.warning(
                    "[TeclawDeviceFileSystem.read_file] too large for download: %s "
                    "(%d bytes, max %d)",
                    file_path, size, _TECLAW_DOWNLOAD_SIZE_LIMIT,
                )
                raise FileTooLargeError(
                    f"File too large for download on Teclaw ({size} bytes, "
                    f"max {_TECLAW_DOWNLOAD_SIZE_LIMIT} bytes). "
                    "Contact admin for assistance."
                )
        try:
            response = await asyncio.to_thread(
                self._transport.post, "/api/v1/file/read",
                json={"file_path": engine_path},
            )
            response.raise_for_status()
            return response.content
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                logger.debug(
                    "[TeclawDeviceFileSystem.read_file] not found: %s", file_path
                )
                return None
            if e.response.status_code == 413:
                # The device refuses whole-file payloads above its own limit:
                # the file is there and is too large to be read through this
                # channel. One answer for "too large" regardless of who
                # noticed — the download endpoints map FileTooLargeError to
                # HTTP 413, the directory walk to DirectoryTooLargeError, and
                # ``exists`` takes it as proof the file exists.
                logger.warning(
                    "[TeclawDeviceFileSystem.read_file] too large for an engine "
                    "read (HTTP 413): %s",
                    file_path,
                )
                raise FileTooLargeError(
                    f"File too large for an engine read (HTTP 413): {file_path}"
                ) from e
            logger.error(
                "[TeclawDeviceFileSystem.read_file] HTTP %d: %s",
                e.response.status_code, file_path,
            )
            if preserve_read_errors:
                raise
            return None
        except Exception as e:
            logger.error("[TeclawDeviceFileSystem.read_file] error: %s", e)
            if preserve_read_errors:
                raise
            return None

    async def list_dir(
        self, dir_path: str, *, recursive: bool = False
    ) -> list[dict[str, Any]] | None:
        # Address the engine by the canonical key (same as the artifact ref / OSS
        # key), not the raw host path.
        engine_path = self._path_mapper(dir_path)
        logger.info(
            "[TeclawDeviceFileSystem.list_dir] bot_uuid=%s dir=%s recursive=%s",
            self._bot_uuid, engine_path, recursive,
        )
        try:
            response = await asyncio.to_thread(
                self._transport.post,
                "/api/v1/file/list",
                json={"dir_path": engine_path, "recursive": recursive},
            )
            response.raise_for_status()
            result = response.json()
            return result.get("data", {}).get("files", [])
        except Exception as e:
            logger.error("[TeclawDeviceFileSystem.list_dir] error: %s", e)
            return None

    async def directory_exists_checked(self, dir_path: str) -> bool:
        """Prove a 404 means absence by listing a reachable ancestor."""
        path = PurePosixPath(self._path_mapper(dir_path))
        child = None
        while len(path.parts) > 1:
            response = await asyncio.to_thread(
                self._transport.post,
                "/api/v1/file/list",
                json={"dir_path": str(path), "recursive": False},
            )
            if response.status_code == 404 and len(path.parts) > 2:
                child, path = path.name, path.parent
                continue
            response.raise_for_status()
            body = response.json()
            files = body["data"]["files"]
            if body.get("code", 0) != 0 or not isinstance(files, list):
                raise ValueError("Invalid Teclaw directory listing")
            if child is None:
                return True
            names = set()
            for entry in files:
                name = entry.get("name")
                if not isinstance(name, str) or not name or "/" in name or name in {".", ".."}:
                    raise ValueError("Invalid Teclaw directory entry")
                names.add(name)
            if child in names:
                raise OSError("Teclaw reported a listed directory as unavailable")
            return False
        raise ValueError("Invalid Teclaw directory path")

    async def exists(self, path: str) -> bool:
        try:
            content = await self.read_file(path)
        except FileTooLargeError:
            # An oversized file was refused by the read — it still exists.
            return True
        if content is not None:
            return True
        files = await self.list_dir(path)
        return files is not None


__all__ = ["TeclawDeviceFileSystem"]
