"""ResourceFileService — provider-agnostic resource-file operations.

Addresses every file by the logical ``workspace/<rel>`` namespace and delegates byte
movement to the ``DeviceFileSystem`` the dispatcher mints for the bot. The
per-provider composition of ``workspace/<rel>`` into the real container/host address
lives in the plugin's injected ``path_mapper`` (built by
:meth:`DeviceFilesystemDispatcher.dispatch_addressed`), so this service carries no
provider/path branching — mirroring :class:`IdentityService`.

What the service owns (moved out of ``adapters/http/resources/file_router.py``):

- resolve the device context (draft via ``resolve_for_bot``; publish-stage via
  ``resolve_for_binding`` — added in a follow-up task) and dispatch by the
  ``workspace`` namespace;
- directory-listing projection and read-only path classification; listings preserve
  the provider's real entries, while search/archive keep their own curated policies;
- the ``absolute_path`` field: prefer the provider's explicit ``absolute_path``,
  then its legacy ``path`` field, then the workspace-relative logical fallback.
  Physical container/host path ownership remains with the provider.

Each engine entry also carries ``relative_path`` (relative to the *listed* dir), used
to build the workspace-relative ``path`` so a future recursive listing stays correct;
teclaw lacks it, so we fall back to ``<request_path>/<name>`` (valid non-recursively).

The HTTP adapter maps the returned plain dicts / bytes to its response schemas.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, AsyncIterator, Mapping

from injector import inject

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.bot_config_surface.coords import BotConfigCoords
from agentclaw.community.core.ports.resource_file_port import ListingFailed, ResourceFilePort, WorkspaceEntry
from agentclaw.community.core.bot_management.services.engine_resolver import resolve_runtime_engine_for_bot
from agentclaw.community.core.config_compose.teclaw_paths import WORKSPACE_NS
from agentclaw.community.core.service_bot.baas_service_errors import BaasNoDevicesFoundError
from agentclaw.community.core.devices.services.device_context import (
    ConnInfoBuildError, DeviceConnectionUnavailableError, DeviceContext,
    DeviceNotBoundError, DeviceOfflineError, UnknownProviderError,
)
from agentclaw.community.core.devices.services.device_context_resolver import DeviceContextResolver
from agentclaw.community.core.devices.services.device_filesystem import (
    DeviceFileSystem, DevicePathForbiddenError,
    FileTooLargeError as DeviceFileTooLargeError, checked_list_dir, checked_read_file,
)
from agentclaw.community.core.resources.service import (
    DirectoryDeleteFailed, DirectoryTooLargeError, InvalidResourcePathError, ResourceNotFoundError,
)
from agentclaw.community.core.services.directory_download_guards import (
    DIRECTORY_DOWNLOAD_TIME_BUDGET_SECONDS, make_walk_guards,
)
from agentclaw.community.core.resources.search_policy import SEARCH_MAX_ENTRIES, search_should_descend
from agentclaw.community.core.resources.services.file_service import FileNode, admission_refusal
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.core.workspace.protected_entries import PROTECTED_ROOT_DIRS, PROTECTED_ROOT_FILES
from agentclaw.community.di.modules.skill_center_module import DeviceFilesystemDispatcher
from agentclaw.community.log import get_logger

logger = get_logger()

# Search/archive retain their curated view of local skills; listings expose real workspace hierarchy.
_SKILLS_LOCAL_RELPATH = "skills/skills-local"
_POOL_SKILLS_LOCAL_RELPATH = "skills-pool/skills-local"
# Single source of truth in core/workspace/protected_entries.py; kept for router imports.
_HIDDEN_BASENAMES = PROTECTED_ROOT_FILES
_HIDDEN_DIRNAMES = PROTECTED_ROOT_DIRS
# Archive/download only: skip regenerable __pycache__ (device returns HTTP 403 reading *.pyc).
PYCACHE_DIRNAME = "__pycache__"


def is_readonly(path: str) -> bool:
    """Whether a file/dir is read-only (cannot delete): dotfiles, or an OpenClaw
    identity ``.md`` file in the workspace root."""
    basename = path.rsplit("/", 1)[-1] if "/" in path else path
    if basename.startswith("."):
        return True
    if "/" not in path and basename in _HIDDEN_BASENAMES:
        return True
    return False


# ── Directory-download caps (the openapi download-dir endpoint) ──────────────
#: Enforced from the listing's sizes *before* a single byte is read, then
#: re-counted against the bytes actually streamed — a stale or lying listing
#: cannot widen them. The per-file number matches the guard
#: ``ArcaDeviceFileSystem`` enforces under ``enforce_download_limit=True``.
DIRECTORY_DOWNLOAD_MAX_FILES = 5000
DIRECTORY_DOWNLOAD_MAX_TOTAL_BYTES = 500 * 1024 * 1024
DIRECTORY_DOWNLOAD_MAX_FILE_BYTES = 100 * 1024 * 1024


def safe_workspace_path(path: str) -> str:
    """Normalize a caller-supplied workspace-relative path, or reject it.

    Rejects any ``..`` segment outright instead of filtering it out. The console's
    ``ResourceFileService.upload_file`` drops such segments silently
    (``core/services/resource_file_service.py:409``) because it has to accept
    whatever a browser sends for a whole-folder drag-upload; an explicit API has
    no such caller, and quietly rewriting an address to a *different* valid one is
    worse than refusing it — the caller is told nothing, and the file lands
    somewhere they did not name.

    This is the only barrier: neither ``build_workspace_mapper`` (which composes
    with ``Path.__truediv__``, leaving ``..`` intact) nor the engine's
    ``_convert_path`` normalizes or asserts containment. Engine-side bounding is
    tracked in #1002.

    Leading slashes and empty / ``.`` segments are normalized away rather than
    rejected: they are noise, not an attempt to leave the workspace.

    Lives here rather than in the router that used to own it (as ``_safe_path``)
    because it is a statement about the workspace, not about HTTP — and because
    manifest apply enforces the same rule without a request to hang it on.
    """
    segments = [s for s in path.split("/") if s and s != "."]
    if any(s == ".." for s in segments):
        raise InvalidResourcePathError(f"path escapes the workspace: {path!r}")
    return "/".join(segments)


def require_workspace_path(path: str) -> str:
    """``safe_workspace_path``, refusing the empty result.

    Every endpoint but the listing addresses one entry, and the workspace root
    is not one: there is nothing to download, delete or stat about it.
    """
    safe = safe_workspace_path(path)
    if not safe:
        raise InvalidResourcePathError("path is required")
    return safe


def is_write_forbidden(safe: str) -> bool:
    """Whether the read-only policy protects this path against creation.

    Applied to **creation** as well as deletion, so that the surface cannot be
    talked into making something it then refuses to manage: a listing hides
    dotfiles and the root identity files, and delete refuses them, so an upload
    or mkdir that accepted one would leave an entry this API can neither show
    nor remove. Uploading a workspace-root identity file would also overwrite
    the bot's own configuration through a resource endpoint, which is not what
    that surface is for.

    Every ancestor is checked, not just the whole path. :func:`is_readonly` looks
    at the final segment only, so ``.private/file.md`` passes it — the leaf is an
    ordinary name — while creating it brings a hidden ``.private`` directory into
    existence along the way. Removing the visible descendant afterwards would
    then leave a directory this API created and can neither list nor delete.

    Returns a verdict and raises nothing, deliberately. The refusal the public
    API answers is an ``HTTPException`` with a specific body, and mapping a
    domain error back onto that body byte-for-byte is harder to be sure of than
    leaving the ``raise`` where it already is. Core decides; the adapter phrases.
    """
    segments = safe.split("/")
    return any(
        is_readonly("/".join(segments[: depth + 1]))
        for depth in range(len(segments))
    )


def resource_coords_from_record(
    bot_id: str, owner_id: str, bot_repo: BotRepository
) -> BotConfigCoords:
    """Where the ``resources`` category writes, for a bot that exists.

    ``ResourceFileService`` addresses a bot's workspace by these three
    coordinates, and ``DeviceContext`` carries none of them — it holds
    provider / conn_info / binding only. Mirrors the console router's
    ``_resolve_params`` (``adapters/http/resources/file_router.py:71``): the
    entity is the bot owner, and ``engine_type`` defaults to the bot's
    ``active_engine``. ``entity_type`` is ``"staff"``, matching
    ``ResourceFileService``'s own default.

    **This performs no ownership guard**, which is a preserved fact rather than
    an oversight of the move: the router's ``_file_coords`` performed none
    either, and adding one here would change who the resources endpoints admit.
    That it differs from ``engine_config``'s equivalent — which does guard — is
    exactly what putting the five side by side was meant to make visible.
    """
    engine_type = resolve_runtime_engine_for_bot(
        bot_id=bot_id, owner_id=owner_id, override=None, bot_repo=bot_repo
    )
    return BotConfigCoords(
        bot_id=bot_id,
        owner_id=owner_id,
        entity_type="staff",
        entity_id=owner_id,
        engine_type=engine_type,
    )


def resource_coords_from_spec(
    bot_id: str, owner_id: str, engine_type: str
) -> BotConfigCoords:
    """The same address, for a bot that does not exist yet.

    The engine comes from the create request instead of the bot's
    ``active_engine``, because in the first phase of the create flow there is no
    record to read one off. No repository is touched and no ownership is
    checked: there is nothing yet to own, and whether the caller may create a
    bot at all is what ``check_create_bot_preflight`` already decides
    (``core/bot_management/create_flow.py:494``), beside which the manifest is
    validated.

    No caller until W13 (#1696).
    """
    return BotConfigCoords(
        bot_id=bot_id,
        owner_id=owner_id,
        entity_type="staff",
        entity_id=owner_id,
        engine_type=engine_type,
    )


class ResourceFileService(ResourceFilePort):
    """Provider-agnostic resource-file operations over the ``workspace`` namespace.

    Inherits :class:`~agentclaw.community.core.ports.resource_file_port.ResourceFilePort`
    — the narrow outbound port the ``resources`` materialiser reaches it
    through. The port declares apply's own call surface and this class is a
    deliberate keyword superset of it; inheriting makes the three method names
    and their declared parameters fail at construction rather than mid-apply.
    It used to be satisfied structurally, and the composition root carried a
    hand-rolled ``isinstance`` check to catch that; the base class is the
    check now.
    """

    @inject
    def __init__(
        self,
        publish_repo: BotPublishRepositoryProtocol,
        bot_repo: BotRepository,
        resolver: DeviceContextResolver,
        device_fs_dispatcher: DeviceFilesystemDispatcher,
    ):
        self._publish_repo = publish_repo
        self._bot_repo = bot_repo
        self._resolver = resolver
        self._device_fs_dispatcher = device_fs_dispatcher

    # ── internal: context + addressing ───────────────────────────────────────

    def _resolve_ctx(
        self, *, bot_id: str, entity_id: str, publish_id: str | None = None,
        device_uuid: str | None = None,
        checked: bool = False,
    ) -> DeviceContext:
        """Resolve the device context.

        Draft → ``resolve_for_bot``. Publish-stage (``publish_id``) → resolve the
        stage ``bind_id`` (``ext.binding`` online→verify) and ``resolve_for_binding``
        — covering arca / baas / teclaw uniformly (replaces the old arca sandbox-id
        bypass + teclaw special case). A missing/unresolvable stage binding raises
        ``ValueError`` (mapped to HTTP 400 by the adapter), matching today.

        ``device_uuid`` (optional) locks a specific instance for multi-instance
        service bots; omitted → provider auto-selects an active instance.
        """
        if publish_id:
            bind_id = self._stage_bind_id(publish_id)
            if not bind_id:
                raise ValueError(
                    f"Failed to get device info for publish_id={publish_id}"
                )
            try:
                return self._resolver.resolve_for_binding(
                    int(bind_id), entity_id, bot_id=bot_id, device_uuid=device_uuid,
                )
            except (DeviceOfflineError, DeviceConnectionUnavailableError):
                if checked:
                    raise
                raise ValueError(f"Failed to get device info for publish_id={publish_id}") from None
            except ConnInfoBuildError as error:
                if checked and isinstance(error.__cause__, BaasNoDevicesFoundError):
                    raise DeviceOfflineError("Device is offline") from error
                raise ValueError(f"Failed to get device info for publish_id={publish_id}") from error
            except (
                ValueError,  # non-numeric bind_id — was shielded by the old broad except
                DeviceNotBoundError,
                UnknownProviderError,
            ) as e:
                logger.warning(
                    "[ResourceFileService] publish_id=%s bind_id=%s resolve failed: %s",
                    publish_id, bind_id, e,
                )
                raise ValueError(
                    f"Failed to get device info for publish_id={publish_id}"
                ) from e
        try:
            return self._resolver.resolve_for_bot(bot_id, entity_id, device_uuid=device_uuid)
        except ConnInfoBuildError as error:
            if checked and isinstance(error.__cause__, BaasNoDevicesFoundError):
                raise DeviceOfflineError("Device is offline") from error
            raise

    def _stage_bind_id(self, publish_id: str) -> int | None:
        """Stage ``bind_id`` from the publish record, selected by ``record.status``.

        ``bind_id`` may be 0; the caller's ``if not bind_id`` treats a missing/0
        bind_id as "no stage binding" (binding PKs are ≥1, so 0 is never a real
        binding).
        """
        from agentclaw.community.core.service_bot.repository.models import select_stage_bind_id

        try:
            record = self._publish_repo.get_by_id(int(publish_id))
        except (TypeError, ValueError):
            return None
        if not record:
            return None
        binding = (record.ext or {}).get("binding", {})
        return select_stage_bind_id(binding, record.status)

    def _device_fs(
        self,
        ctx: DeviceContext,
        *,
        entity_type: str,
        entity_id: str,
        bot_id: str,
        engine_type: str,
    ):
        return self._device_fs_dispatcher.dispatch_addressed(
            ctx, namespace=WORKSPACE_NS, entity_type=entity_type,
            entity_id=entity_id, bot_id=bot_id, engine_type=engine_type,
        )

    def resolve_workspace_io(
        self, *, entity_type: str = "staff", entity_id: str, bot_id: str, engine_type: str,
    ) -> tuple[DeviceContext, DeviceFileSystem]:
        ctx = self._resolve_ctx(bot_id=bot_id, entity_id=entity_id)
        return ctx, self._device_fs(
            ctx, entity_type=entity_type, entity_id=entity_id, bot_id=bot_id,
            engine_type=engine_type,
        )

    @staticmethod
    def _logical(path: str) -> str:
        """``rel`` → ``workspace/<rel>`` (or bare ``workspace`` for the root)."""
        return f"{WORKSPACE_NS}/{path}" if path else WORKSPACE_NS

    @staticmethod
    def _rel_path(request_path: str, entry: dict[str, Any]) -> str:
        """Workspace-relative path for a listing entry.

        Engines return ``relative_path`` (relative to the *listed* dir), which keeps
        a recursive listing correct; teclaw doesn't, so fall back to the entry name
        (valid for the non-recursive listings we do today).
        """
        leaf = ResourceFileService._entry_relative_path(entry)
        return f"{request_path}/{leaf}" if request_path else leaf

    @staticmethod
    def _entry_relative_path(entry: Mapping[str, Any]) -> str:
        """A listing entry's path relative to the directory that was listed.

        The engines do not agree on the key: arca / baas / local give
        ``relative_path`` (the entry's path relative to the listed directory,
        ``a.txt`` for a child, ``sub/a.txt`` deeper down a recursive listing),
        teclaw gives ``name`` only. This reads whichever is there, so the
        console listing, the archive walk and ``_named_in`` ask one question;
        ``""`` means the entry names nothing. ``_listed_path`` is the same
        question for the apply engine's listing, which also reads teclaw's
        ``path``.
        """
        for key in ("relative_path", "name"):
            value = entry.get(key)
            if isinstance(value, str) and value:
                return value
        return ""

    # ── operations ───────────────────────────────────────────────────────────

    async def list_dir(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        path: str,
        publish_id: str | None = None, device_uuid: str | None = None,
        runtime_context: DeviceContext | None = None, checked: bool = False,
    ) -> list[dict[str, Any]]:
        """List a directory under the workspace, provider-blind.

        Returns plain dicts shaped for the ``FileItem`` schema. Entries preserve
        the provider's real directory contents, including dotfiles and system
        paths; no synthetic shortcut nodes are added. ``readonly`` remains an
        operation policy rather than a visibility policy.

        ``device_uuid`` (optional) locks a specific instance for multi-instance
        service bots; omitted → provider auto-selects an active instance.
        """
        ctx = runtime_context or self._resolve_ctx(
            bot_id=bot_id, entity_id=entity_id, publish_id=publish_id,
            device_uuid=device_uuid, checked=checked,
        )
        device_fs = self._device_fs(
            ctx, entity_type=entity_type, entity_id=entity_id,
            bot_id=bot_id, engine_type=engine_type,
        )

        entries = await (checked_list_dir(device_fs, self._logical(path)) if checked
                         else device_fs.list_dir(self._logical(path)))
        if entries is None:
            return []

        items: list[dict[str, Any]] = []
        for e in entries:
            name = e.get("name", "")
            is_dir = e.get("is_dir", False)
            rel = self._rel_path(path, e)
            items.append({
                "name": name,
                "path": rel,
                # Prefer the explicit device path, preserving legacy fallbacks.
                "absolute_path": (
                    e.get("absolute_path") or e.get("path") or self._logical(rel)
                ),
                "is_dir": is_dir,
                "readonly": is_readonly(rel),
                "size": e.get("size") if not is_dir else None,
                "size_human": e.get("size_human") if not is_dir else None,
                "modified_at": e.get("modified_at"),
            })

        logger.debug(
            "[ResourceFileService.list_dir] bot_id=%s path=%s item_count=%d",
            bot_id, path, len(items),
        )
        return items

    async def search_files(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        keyword: str,
        path: str = "",
        limit: int = 500,
        publish_id: str | None = None,
        device_uuid: str | None = None,
        runtime_context: DeviceContext | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Recursively find regular files whose names contain ``keyword``."""
        ctx = runtime_context or self._resolve_ctx(
            bot_id=bot_id, entity_id=entity_id, publish_id=publish_id, device_uuid=device_uuid,
        )
        device_fs = self._device_fs(
            ctx, entity_type=entity_type, entity_id=entity_id, bot_id=bot_id, engine_type=engine_type,
        )
        needle = keyword.casefold()
        # The queue carries ``(rel, addressed)``: only the caller-supplied
        # ``path`` is *addressed*; directories discovered by the walk itself
        # are incidental. The walk is a curated view over the workspace (it
        # already prunes dot/system trees), so an incidental directory the
        # engine refuses to list is skipped, not fatal — one OS-unreadable
        # directory used to abort the whole search as a 502. The addressed
        # path keeps its verdict and still raises (fail-closed).
        queue: list[tuple[str, bool]] = [(path, True)]
        visited: set[str] = set()
        matches: list[dict[str, Any]] = []
        scanned_entries = 0
        while queue:
            current, addressed = queue.pop(0)
            if current in visited:
                continue
            visited.add(current)
            try:
                entries = await device_fs.list_dir(self._logical(current)) or []
            except DevicePathForbiddenError:
                if addressed:
                    raise
                logger.warning(
                    "[ResourceFileService.search_files] skipping unlistable "
                    "dir bot_id=%s path=%s",
                    bot_id, current,
                )
                continue
            for entry in sorted(entries, key=lambda item: str(item.get("name", ""))):
                rel = self._rel_path(current, entry)
                name = str(entry.get("name", ""))
                if not rel or not name or name.startswith("."):
                    continue
                scanned_entries += 1
                if bool(entry.get("is_dir", False)):
                    if search_should_descend(rel):
                        queue.append((rel, False))
                elif needle in name.casefold():
                    if len(matches) >= limit:
                        return matches, True
                    matches.append({
                        "name": name,
                        "path": rel,
                        "absolute_path": entry.get("absolute_path") or entry.get("path") or self._logical(rel),
                        "is_dir": False,
                        "readonly": is_readonly(rel),
                        "size": entry.get("size"),
                        "size_human": entry.get("size_human"),
                        "modified_at": entry.get("modified_at"),
                    })
                if scanned_entries >= SEARCH_MAX_ENTRIES:
                    return matches, True
        return matches, False

    async def read_file(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        path: str,
        publish_id: str | None = None,
        device_uuid: str | None = None,
        enforce_download_limit: bool = False,
        runtime_context: DeviceContext | None = None,
        checked: bool = False,
    ) -> bytes | None:
        """Read a file's bytes via the device, provider-blind.

        ``enforce_download_limit`` is forwarded to the plugin: an impl that loads the
        whole file into memory (Arca) rejects an oversized download with
        :class:`FileTooLargeError` before reading; others ignore it.

        ``device_uuid`` (optional) locks a specific instance for multi-instance
        service bots; omitted → provider auto-selects an active instance.
        """
        ctx = runtime_context or self._resolve_ctx(
            bot_id=bot_id, entity_id=entity_id, publish_id=publish_id,
            device_uuid=device_uuid, checked=checked,
        )
        device_fs = self._device_fs(
            ctx, entity_type=entity_type, entity_id=entity_id,
            bot_id=bot_id, engine_type=engine_type,
        )
        if checked:
            return await checked_read_file(device_fs, self._logical(path), enforce_download_limit=enforce_download_limit)
        return await device_fs.read_file(
            self._logical(path), enforce_download_limit=enforce_download_limit
        )

    async def iter_directory_files(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        path: str,
        runtime_context: DeviceContext | None = None,
        time_budget: float | None = DIRECTORY_DOWNLOAD_TIME_BUDGET_SECONDS,
        should_abort: Callable[[], Awaitable[bool]] | None = None,
    ) -> AsyncIterator[tuple[str, bytes]]:
        """Walk a directory, yielding ``(name, content)`` for every regular file.

        ``name`` is relative to the *requested* directory — downloading
        ``docs`` yields ``a.txt``, not ``docs/a.txt`` — so the caller prefixes
        it with whatever archive root it likes. One device-context resolution
        serves the whole walk (unlike ``read_file`` per entry); listing is
        level-by-level because no engine's ``recursive`` flag is trusted
        anywhere in the repo.

        Directory downloads intentionally retain their curated archive policy:
        dotfiles are skipped at every level, system names at the workspace
        root, and the regenerable ``__pycache__`` bytecode-cache directory
        (``PYCACHE_DIRNAME``) at any depth — the device lists its ``*.pyc``
        entries but refuses to serve their bytes, which would otherwise abort
        the whole download per the error rule below. Pruning assumes the
        provider reports the cache as a directory entry (``is_dir``), as every
        provider does for real CPython caches. Interactive listings are
        independent and expose the real entries.

        Caps are enforced twice — from the listing's sizes before any byte is
        read, then against the bytes actually streamed — and both raise
        ``DirectoryTooLargeError``; a stale or lying listing cannot widen them.
        A missing root raises ``ResourceNotFoundError``; an *empty* directory
        yields nothing and is not an error — the two answers are different and
        this walk can tell them apart.

        Race rule: an entry that *vanishes* mid-walk (a listing or a read
        answering ``None``) is skipped — a live workspace is allowed to change
        under the walk. An entry that *errors* aborts the whole download: the
        alternative is a 200 archive silently missing files, which a public
        API may not serve.

        The walk is also time-bounded and disconnect-aware (``directory_download_guards``):
        before every device round-trip the guard raises ``DirectoryDownloadTimeoutError``
        once ``time_budget`` is spent and ``ClientDisconnectedError`` once
        ``should_abort`` reports the caller gone — a severed walk must not
        keep loading a device for minutes behind a gateway cut.
        """
        ctx = runtime_context or self._resolve_ctx(bot_id=bot_id, entity_id=entity_id)
        device_fs = self._device_fs(
            ctx, entity_type=entity_type, entity_id=entity_id,
            bot_id=bot_id, engine_type=engine_type,
        )

        guard = make_walk_guards(time_budget=time_budget, should_abort=should_abort)
        await guard(path)
        root = await device_fs.list_dir(self._logical(path))
        if root is None:
            raise ResourceNotFoundError(f"no such directory: {path!r}")

        count = 0
        listed_total = 0
        streamed_total = 0
        queue: list[tuple[str, list[dict[str, Any]]]] = [(path, root)]
        while queue:
            current, entries = queue.pop(0)
            for entry in sorted(entries, key=lambda e: e.get("name", "")):
                name = entry.get("name", "")
                if name.startswith("."):
                    continue
                is_dir = bool(entry.get("is_dir", False))
                # Hidden system names are excluded only from a workspace-root
                # archive; deeper levels and sub-directory archives keep them.
                if not current and not path:
                    if is_dir and name in _HIDDEN_DIRNAMES:
                        continue
                    if name in _HIDDEN_BASENAMES:
                        continue
                rel = self._rel_path(current, entry)
                if is_dir:
                    if name == PYCACHE_DIRNAME:
                        # The device lists the bytecode cache but refuses to
                        # read it back — descending hits that read and the
                        # error rule aborts the whole archive (see
                        # ``PYCACHE_DIRNAME``).
                        continue
                    await guard(rel)
                    sub = await device_fs.list_dir(self._logical(rel))
                    if sub is None:
                        continue  # vanished mid-walk — the race rule
                    queue.append((rel, sub))
                    continue

                count += 1
                listed_size = entry.get("size") or 0
                listed_total += listed_size
                if (
                    count > DIRECTORY_DOWNLOAD_MAX_FILES
                    or listed_size > DIRECTORY_DOWNLOAD_MAX_FILE_BYTES
                    or listed_total > DIRECTORY_DOWNLOAD_MAX_TOTAL_BYTES
                ):
                    raise DirectoryTooLargeError(
                        f"listing exceeds the directory-download caps at {rel!r}"
                    )
                # No download-limit pre-check on this read: the walk itself just
                # capped on the listing's size above and re-caps on the bytes
                # actually streamed below, so the read's own pre-check — a second
                # device listing round-trip per file for the same sizes — only
                # adds device load. The grow-between-listing-and-read race stays
                # covered by the streamed-bytes cap below.
                await guard(rel)
                try:
                    content = await device_fs.read_file(self._logical(rel))
                except DeviceFileTooLargeError as exc:
                    raise DirectoryTooLargeError(
                        f"file exceeds the per-file cap: {rel!r}"
                    ) from exc
                if content is None:
                    continue  # vanished mid-walk — the race rule
                streamed_total += len(content)
                if (
                    len(content) > DIRECTORY_DOWNLOAD_MAX_FILE_BYTES
                    or streamed_total > DIRECTORY_DOWNLOAD_MAX_TOTAL_BYTES
                ):
                    raise DirectoryTooLargeError(
                        f"streamed bytes exceed the directory-download caps at {rel!r}"
                    )
                # Relative to the requested directory, so the archive root is
                # the caller's choice (console: ``_download_arcname``).
                yield (rel[len(path) + 1:] if path else rel), content

    async def exists(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        path: str,
        publish_id: str | None = None,
        device_uuid: str | None = None,
        runtime_context: DeviceContext | None = None,
    ) -> bool:
        """Whether ``path`` is present in the bot's workspace, provider-blind.

        Same addressing as every other method here — the caller passes a
        workspace-relative path and never learns the container's layout.
        """
        ctx = runtime_context or self._resolve_ctx(
            bot_id=bot_id, entity_id=entity_id, publish_id=publish_id,
            device_uuid=device_uuid,
        )
        device_fs = self._device_fs(
            ctx, entity_type=entity_type, entity_id=entity_id,
            bot_id=bot_id, engine_type=engine_type,
        )
        return await device_fs.exists(self._logical(path))

    async def lookup_path_is_dir(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        path: str,
        runtime_context: DeviceContext | None = None,
    ) -> bool | None:
        """Return the listed type, or None when the path is absent."""
        ctx = runtime_context or self._resolve_ctx(bot_id=bot_id, entity_id=entity_id)
        device_fs = self._device_fs(
            ctx, entity_type=entity_type, entity_id=entity_id,
            bot_id=bot_id, engine_type=engine_type,
        )
        entry = await self._find_child_entry(device_fs, path, require_known_result=True)
        if entry is None:
            return None
        is_dir = entry.get("is_dir")
        if not isinstance(is_dir, (bool, int)) or is_dir not in (0, 1):
            raise ListingFailed("Workspace entry has no valid file type")
        return bool(is_dir)

    async def create_directory(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        path: str,
        runtime_context: DeviceContext | None = None,
    ) -> None:
        """Create a directory by writing a ``.keep`` placeholder (mirrors the arca/
        teclaw strategy — the engine APIs auto-create parents on upload)."""
        ctx = runtime_context or self._resolve_ctx(bot_id=bot_id, entity_id=entity_id)
        device_fs = self._device_fs(
            ctx, entity_type=entity_type, entity_id=entity_id,
            bot_id=bot_id, engine_type=engine_type,
        )
        keep = f"{self._logical(path)}/.keep" if path else f"{WORKSPACE_NS}/.keep"
        await device_fs.write_file(keep, b"")

    async def delete(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        path: str,
        runtime_context: DeviceContext | None = None,
        device_fs: DeviceFileSystem | None = None,
        report_directory_failure: bool = False,
        is_directory: bool | None = None,
    ) -> bool:
        """Delete a file or directory; returns False when nothing was deleted.

        ``report_directory_failure`` is a concrete-service opt-in for the legacy
        HTTP adapter: after a listing identifies a directory, a failed tree delete
        raises ``DirectoryDeleteFailed``. The default ResourceFilePort contract
        remains boolean for existing callers; a failed listing is not proof of
        absence and retains the existing file-branch behavior.

        Pass ``is_directory`` when the target type was already verified by
        ``lookup_path_is_dir``. Omit it to apply the legacy listing behavior.

        A directory needs ``delete_tree``: the engines route the two through
        separate operations (``/api/file/remove`` vs ``/api/file/rmtree``), and
        the single-file one does not recurse — so sending every path to
        ``delete_file`` made the documented "or directory" half of this method
        silently unable to delete one.
        """
        if device_fs is None:
            ctx = runtime_context or self._resolve_ctx(bot_id=bot_id, entity_id=entity_id)
            device_fs = self._device_fs(
                ctx, entity_type=entity_type, entity_id=entity_id,
                bot_id=bot_id, engine_type=engine_type,
            )
        logical = self._logical(path)
        if is_directory is None:
            is_directory = await self._is_dir(device_fs, path)
        if is_directory:
            deleted = await device_fs.delete_tree(logical)
            if not deleted and report_directory_failure:
                raise DirectoryDeleteFailed()
            return deleted
        return await device_fs.delete_file(logical)

    async def list_entries(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        prefix: str = "",
        recursive: bool = False,
        publish_id: str | None = None,
        device_uuid: str | None = None,
        runtime_context: DeviceContext | None = None,
        device_fs: DeviceFileSystem | None = None,
    ) -> tuple[WorkspaceEntry, ...]:
        """The entries under ``prefix`` of the workspace (``""`` is the root), workspace-relative, sorted by path.

        One query: ``recursive`` is handed to the engine, which lists every
        descendant itself. Complete or raising: the apply engine clears and
        rewrites a workspace on the strength of this listing, so a directory
        that does not list raises ``ListingFailed`` rather than answering
        empty (teclaw's ``list_dir`` gives ``None`` for an absent directory
        and a failed call alike), and so does an entry that names nothing. An
        entry that does not say ``is_dir`` is read as a file, with a warning.
        ``publish_id`` / ``device_uuid`` address a service bot's verify or
        online stage instance, as ``list_dir`` does. No policy: which entries
        a resources apply leaves alone is the apply engine's rule.
        """
        if device_fs is None:
            ctx = runtime_context or self._resolve_ctx(
                bot_id=bot_id, entity_id=entity_id, publish_id=publish_id, device_uuid=device_uuid,
            )
            device_fs = self._device_fs(
                ctx, entity_type=entity_type, entity_id=entity_id,
                bot_id=bot_id, engine_type=engine_type,
            )
        prefix = prefix.strip("/")
        entries = await device_fs.list_dir(self._logical(prefix), recursive=recursive)
        if entries is None:
            raise ListingFailed(f"{prefix or 'the workspace'} of bot {bot_id} could not be listed")
        listed: list[WorkspaceEntry] = []
        for entry in entries:
            path = self._listed_path(prefix, entry)
            if path is None:
                raise ListingFailed(f"{prefix or 'the workspace'} of bot {bot_id} listed an entry without a name")
            is_dir = self._is_dir_flag(entry)
            if is_dir is None:
                logger.warning(
                    "[%s.list_entries] bot %s: entry %r does not say is_dir; treated as a file",
                    type(self).__name__, bot_id, path,
                )
            listed.append(WorkspaceEntry(path, bool(is_dir)))
        return tuple(sorted(listed, key=lambda e: e.path))

    async def delete_dir(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        path: str,
        publish_id: str | None = None,
        device_uuid: str | None = None,
        runtime_context: DeviceContext | None = None,
        device_fs: DeviceFileSystem | None = None,
    ) -> bool:
        """Delete the directory at ``path`` with everything under it; ``False`` when the transport did not.

        The engine's tree delete, with no probe: the caller says it is a
        directory (a listing just did). ``delete`` is the probing twin for a
        path whose kind the caller does not know. ``False`` is the device
        filesystems' one failure signal (they catch their own errors and
        answer it), so on a directory a listing just showed it is a refusal.
        """
        if device_fs is None:
            ctx = runtime_context or self._resolve_ctx(
                bot_id=bot_id, entity_id=entity_id, publish_id=publish_id, device_uuid=device_uuid,
            )
            device_fs = self._device_fs(
                ctx, entity_type=entity_type, entity_id=entity_id,
                bot_id=bot_id, engine_type=engine_type,
            )
        return await device_fs.delete_tree(self._logical(path.strip("/")))

    @staticmethod
    def _listed_path(prefix: str, entry: Mapping[str, Any]) -> str | None:
        """A listing entry's workspace-relative path, or ``None`` when the entry names nothing.

        ``relative_path`` (relative to the listed directory) where the engine
        gives it, which keeps a recursive listing right; else the engine's own
        ``path`` when it is one of the workspace namespace (teclaw:
        ``/workspace/sub/x.csv``), which a recursive teclaw listing needs
        since it carries no ``relative_path``; else ``name``, right for a
        non-recursive listing.
        """
        rel = entry.get("relative_path")
        if isinstance(rel, str) and rel:
            return f"{prefix}/{rel}" if prefix else rel
        engine_path = entry.get("path")
        marker = f"/{WORKSPACE_NS}/"
        if isinstance(engine_path, str) and engine_path.startswith(marker) and len(engine_path) > len(marker):
            return engine_path[len(marker):].strip("/")
        name = entry.get("name")
        if isinstance(name, str) and name:
            return f"{prefix}/{name}" if prefix else name
        return None

    async def _is_dir(self, device_fs: Any, path: str) -> bool:
        """Whether *path* names a directory, asked of the parent's listing.

        The parent rather than the path itself: listing a *file* is not a
        defined operation on the engines — ``list_dir`` raises rather than
        answering "not a directory" — so probing directly would turn every file
        delete into an error.

        Uses the device listing directly to avoid an extra context resolution and
        projection pass. A listing failure answers "not a directory": the delete
        then takes the file branch, which is what it did unconditionally until now.
        """
        try:
            named = await self._find_child_entry(device_fs, path)
        except Exception as exc:
            logger.warning(
                "[%s._is_dir] listing %r failed, assuming file: %s",
                type(self).__name__, path.rpartition("/")[0], exc,
            )
            return False
        return bool(self._is_dir_flag(named)) if named is not None else False

    async def _find_child_entry(
        self, device_fs: DeviceFileSystem, path: str, *, require_known_result: bool = False,
    ) -> dict[str, Any] | None:
        parent, _, leaf = path.rpartition("/")
        entries = await device_fs.list_dir(self._logical(parent))
        if entries is None:
            if require_known_result and not device_fs.missing_directory_is_authoritative:
                raise ListingFailed("Could not list the workspace parent directory")
            return None
        return self._named_in(entries, leaf)

    @staticmethod
    def _named_in(entries: Any, leaf: str) -> dict[str, Any] | None:
        """The listing entry named ``leaf``, or ``None`` when the listing has no such child.

        The listings here are never recursive, so an entry's path under the
        listed directory (``_entry_relative_path``) is its name.
        """
        for entry in entries:
            if ResourceFileService._entry_relative_path(entry) == leaf:
                return entry
        return None

    @staticmethod
    def _is_dir_flag(entry: Mapping[str, Any]) -> bool | None:
        """The entry's ``is_dir`` as the engine said it (a bool, or ``0``/``1``); ``None`` when it did not say."""
        flag = entry.get("is_dir")
        return bool(flag) if isinstance(flag, (bool, int)) else None

    async def upload_file(
        self,
        *,
        entity_type: str = "staff",
        entity_id: str,
        bot_id: str,
        engine_type: str,
        target_dir: str,
        filename: str,
        data: bytes,
        preserve_structure: bool = False,
        runtime_context: DeviceContext | None = None,
    ) -> dict[str, Any]:
        """Validate and write a single uploaded file under the workspace.

        Extension allow-list + size cap applied uniformly (the same rules the local/
        arca path enforced via ``FileService``). ``preserve_structure`` keeps the
        relative path from a directory upload (filename contains ``/``).
        """
        if not filename:
            raise ValueError("Filename is required")

        basename = filename.rsplit("/", 1)[-1]
        # The admission rule is the one predicate beside the constants
        # (``core/resources/services/file_service.admission_refusal``) — the
        # same question the manifest apply flow asks in its resolve stage,
        # so the two surfaces cannot drift from each other.
        refusal = admission_refusal(basename, data)
        if refusal is not None:
            raise ValueError(refusal)

        if preserve_structure and "/" in filename:
            safe = "/".join(
                p for p in filename.lstrip("/").split("/") if p and p != ".."
            )
            rel = f"{target_dir}/{safe}" if target_dir else safe
            final_name = safe.rsplit("/", 1)[-1]
        else:
            safe = basename
            rel = f"{target_dir}/{safe}" if target_dir else safe
            final_name = safe

        ctx = runtime_context or self._resolve_ctx(bot_id=bot_id, entity_id=entity_id)
        device_fs = self._device_fs(
            ctx, entity_type=entity_type, entity_id=entity_id,
            bot_id=bot_id, engine_type=engine_type,
        )
        await device_fs.write_file(self._logical(rel), data)

        size = len(data)
        return {
            "name": final_name,
            "path": rel,
            "absolute_path": self._logical(rel),
            "is_dir": False,
            "size": size,
            "size_human": FileNode._human_readable_size(size),
            "modified_at": datetime.now().isoformat(),
        }
