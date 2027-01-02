"""DeviceFileSystem -- file system access on a device (local or remote).

Abstracts the difference between local pathlib operations and remote
container-runtime HTTP file APIs. A plain ``core`` seam (not a plugin): the
per-provider implementations live alongside it under ``core/devices/services``
and are selected by the ``DeviceFileSystemResolver``.

Current implementations:
- ``core.devices.services.local_device_filesystem.LocalDeviceFileSystem``
- ``core.devices.services.baas_device_filesystem.BaasDeviceFileSystem``
- ``core.devices.services.teclaw_device_filesystem.TeclawDeviceFileSystem``
- ``core.devices.services.arca_device_filesystem.ArcaDeviceFileSystem``
"""

from typing import Any, ClassVar, Protocol, runtime_checkable


class FileTooLargeError(Exception):
    """Raised by ``read_file`` when ``enforce_download_limit`` is set and the impl
    has a size cap the file exceeds (the HTTP adapter maps it to 413).

    Only impls that load the whole file into memory (e.g. Arca) cap downloads; the
    rest ignore the flag.
    """


class DevicePathIsNotDirectoryError(NotADirectoryError):
    """Raised by ``list_dir`` when the path exists but is a file.

    The remote engines answer that verdict as HTTP 400 (their file API maps
    ``NotADirectoryError`` to 400), so a transport-backed impl that has committed
    to classifying it re-raises this instead of leaking the raw status.
    Subclasses the builtin so generic ``OSError``-family handling still sees a
    familiar shape; the HTTP adapter maps it to 400, the same
    domain-error-then-endpoint-translation pattern as
    :class:`FileTooLargeError` (device 413).
    """


class DevicePathForbiddenError(PermissionError):
    """Raised by ``list_dir`` when the engine refuses to list the path.

    The engines answer that verdict as HTTP 403 — their file API maps a
    ``PermissionError`` (for instance an OS-unreadable directory) to 403 — and
    the proxy forwards it through unchanged, so a transport-backed impl that
    has committed to classifying it re-raises this instead of leaking the raw
    status (a leaked 403 maps to the 502 "upstream outage" family, which
    mislabels an authorization verdict the caller can act on). Subclasses the
    builtin so generic ``OSError``-family handling still sees a familiar shape;
    the HTTP adapter maps it to 403, mirroring
    :class:`DevicePathIsNotDirectoryError` (device 400).
    """


@runtime_checkable
class CheckedDeviceFileSystem(Protocol):
    """Opt-in read capability separating absence from runtime failure."""

    async def read_file_checked(self, file_path: str, *, enforce_download_limit: bool = False) -> bytes | None:
        """Return bytes or confirmed absence; propagate other errors."""
        ...


async def checked_read_file(filesystem: object, path: str, *, enforce_download_limit: bool = False) -> bytes | None:
    """Read through an explicitly supported error-preserving capability.

    Legacy providers remain usable by existing callers, but cannot satisfy a
    checked read by silently reporting transport errors as missing files.
    """
    if not isinstance(filesystem, CheckedDeviceFileSystem):
        if enforce_download_limit:
            raise RuntimeError("Device filesystem does not support checked downloads")
        legacy_read = getattr(filesystem, "read_file", None)
        if not callable(legacy_read):
            raise RuntimeError("Device filesystem does not support checked reads")
        content = await legacy_read(path, enforce_download_limit=enforce_download_limit)
        if content is None:
            raise RuntimeError("Legacy device filesystem cannot distinguish absence from failure")
        return content
    return await filesystem.read_file_checked(path, enforce_download_limit=enforce_download_limit)


@runtime_checkable
class CheckedDirectoryExistence(Protocol):
    async def directory_exists_checked(self, dir_path: str) -> bool: ...


@runtime_checkable
class CheckedDirectoryListing(Protocol):
    """Opt-in listing capability separating absence from runtime failure."""

    async def list_dir_checked(
        self, dir_path: str, *, recursive: bool = False
    ) -> list[dict[str, Any]] | None:
        """Return entries or confirmed absence; classify other errors."""
        ...


async def checked_list_dir(
    filesystem: object, path: str, *, recursive: bool = False
) -> list[dict[str, Any]] | None:
    """List through an explicitly supported error-classifying capability.

    Capable providers (``BaasDeviceFileSystem``) classify transport failure as
    device unavailability, which the HTTP adapters map to a stable 5xx; a
    ``None`` stays the contract's authoritative-absence answer. Legacy
    providers keep today's plain ``list_dir`` semantics: their transport
    errors propagate raw, exactly as before this seam existed.
    """
    if isinstance(filesystem, CheckedDirectoryListing):
        return await filesystem.list_dir_checked(path, recursive=recursive)
    legacy_list = getattr(filesystem, "list_dir", None)
    if not callable(legacy_list):
        raise RuntimeError("Device filesystem does not support directory listings")
    return await legacy_list(path, recursive=recursive)


class DeviceFileSystem(Protocol):
    """Read / write / delete files on a device filesystem."""

    # True when a None from list_dir proves absence. Some legacy adapters
    # also return None for a failed listing.
    missing_directory_is_authoritative: ClassVar[bool] = False

    async def read_file(
        self,
        file_path: str,
        *,
        enforce_download_limit: bool = False,
        preserve_read_errors: bool = False,
    ) -> bytes | None:
        """Read file content.

        Args:
            file_path: Absolute path on the device.
            enforce_download_limit: When True, an impl that loads the whole file into
                memory (Arca) checks the size **before** reading and raises
                :class:`FileTooLargeError` if it exceeds the impl's cap. Other impls
                ignore the flag.
            preserve_read_errors: When True, distinguish transport/permission
                failures from a missing file. Read-modify-write flows use this
                to prevent an unreadable file from being treated as empty.

        Returns:
            File content as bytes, or None if file does not exist.
        """
        ...

    async def write_file(self, file_path: str, content: bytes) -> None:
        """Write content to a file, creating parent directories as needed.

        Args:
            file_path: Absolute path on the device.
            content: File content as bytes.
        """
        ...

    async def delete_tree(self, dir_path: str) -> bool:
        """Recursively delete a directory.

        Args:
            dir_path: Absolute path of the directory to delete.

        Returns:
            True when the provider positively reports deletion success, False on
            error. An implementation may also treat an absent directory as success
            only when its provider reports absence unambiguously; ambiguous 404
            responses must fail closed.
        """
        ...

    async def delete_file(self, file_path: str) -> bool:
        """Delete a single file.

        Args:
            file_path: Absolute path of the file to delete.

        Returns:
            True if the file was deleted or is already absent (idempotent),
            False on error.
        """
        ...

    async def list_dir(
        self, dir_path: str, *, recursive: bool = False
    ) -> list[dict[str, Any]] | None:
        """List directory contents.

        Args:
            dir_path: Absolute path of the directory.
            recursive: If True, list all descendants recursively.

        Returns:
            List of file info dicts, or None if directory does not exist.

        Raises:
            DevicePathIsNotDirectoryError: When the path is known to exist but
                is a file. Only impls with a classified verdict raise it; legacy
                providers fold that case into ``None``.
            DevicePathForbiddenError: When the engine refuses to list the path
                (its own HTTP 403 verdict). Only classified impls raise it, and
                it is a ``PermissionError`` subclass, not an ``httpx`` error.
                Consumers treat it as advisory where the listing is incidental
                (the file search skips such directories with a WARNING while
                keeping the addressed path fail-closed), and surface it to the
                public API as a fixed-message 403.
        """
        ...

    async def exists(self, path: str) -> bool:
        """Check if a path exists on the device.

        Args:
            path: Absolute path to check.

        Returns:
            True if the path exists.
        """
        ...
