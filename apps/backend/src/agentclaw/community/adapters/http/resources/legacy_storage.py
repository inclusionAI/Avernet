"""Select storage for authorized legacy resource reads and deletions."""

import asyncio

import httpx
from fastapi import HTTPException

from agentclaw.community.core.devices.services import (
    device_filesystem,
    device_info as device_info_lookup,
)
from agentclaw.community.core.devices.services.device_context import (
    DeviceConnectionUnavailableError,
    DeviceNotBoundError,
    DeviceOfflineError,
)
from agentclaw.community.core.devices.services.device_context_resolver import (
    DeviceContextResolver,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.resources.storage import uses_remote_filesystem
from agentclaw.community.di.modules.skill_center_module import (
    DeviceFilesystemDispatcher,
)


async def resolve_legacy_storage(
    bot_id: str,
    entity_id: str,
    bot_repo: BotRepository,
    resolver: DeviceContextResolver,
    dispatcher: DeviceFilesystemDispatcher,
    *,
    require_binding: bool = False,
) -> tuple[str | None, str | None, device_filesystem.DeviceFileSystem | None]:
    # Ownership can change while the workspace and device binding stay put.
    bot = bot_repo.get_by_id(bot_id) if bot_id != "default" else None
    owner_id = (bot.get("owner_id") if bot else None) or entity_id
    provider, sandbox_id = device_info_lookup.get_device_info(
        bot_id, owner_id, bot_repo
    )
    remote = uses_remote_filesystem(provider, sandbox_id)
    if provider and not remote and not require_binding:
        return provider, sandbox_id, None

    # The device_id join may miss a BaaS binding still reachable by binding_id.
    try:
        ctx = await asyncio.to_thread(resolver.resolve_for_bot, bot_id, entity_id)
    except DeviceNotBoundError:
        if require_binding or remote:
            raise
        return None, None, None

    if not provider:
        provider = ctx.provider
        sandbox_id = ctx.conn_info.get("sandbox_id")
    if not require_binding and not uses_remote_filesystem(provider, sandbox_id):
        return provider, sandbox_id, None
    return provider, sandbox_id, await asyncio.to_thread(dispatcher.dispatch, ctx)


async def read_device_file(
    device_fs: device_filesystem.DeviceFileSystem,
    path: str,
    provider: str | None,
    *,
    max_size: int | None = None,
) -> bytes:
    try:
        if max_size is not None:
            parent, _, name = path.rpartition("/")
            try:
                entries = await device_fs.list_dir(parent)
            except (
                httpx.HTTPError,
                device_filesystem.DevicePathIsNotDirectoryError,
                DeviceConnectionUnavailableError,
                device_filesystem.DevicePathForbiddenError,
            ):
                # Metadata is advisory. The checked download still enforces the
                # device cap and distinguishes transport failure from absence.
                # The classified "parent is a file", "listing denied" and
                # transient-unavailability verdicts get the same
                # treatment: they must not block the read itself (a denied
                # parent listing still allows reading a file under it when the
                # engine permits the read, and an outright refused read is
                # answered by checked_read_file). The read below is the source
                # of truth for whether the device can serve this file.
                entries = None
            for entry in entries or ():
                size = entry.get("size")
                if (
                    entry.get("name") == name
                    and isinstance(size, int)
                    and size > max_size
                ):
                    raise HTTPException(
                        status_code=413,
                        detail=f"File too large for preview (max {max_size} bytes)",
                    )
        content = await device_filesystem.checked_read_file(
            device_fs, path, enforce_download_limit=True
        )
    except device_filesystem.FileTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except (DeviceConnectionUnavailableError, DeviceOfflineError) as exc:
        raise HTTPException(
            status_code=503, detail="Device temporarily unavailable"
        ) from exc
    if content is None:
        location = "Arca" if provider == "arca" else "BaaS"
        raise HTTPException(status_code=404, detail=f"File not found on {location}")
    return content
