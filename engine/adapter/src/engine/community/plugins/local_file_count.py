"""Shared file-count implementation for colocated Engine runtime filesystems."""
from pathlib import Path

from engine.community.core.file.models import CountFilesResult
from engine.community.plugins.file_count import count_files
from engine.community.kernel.file_count import FileCountPolicy


class LocalFileCountService:
    def __init__(self, root: Path, allowed_roots: tuple[Path, ...], local_skill_roots: tuple[Path, ...]) -> None:
        self._root = root
        self._allowed_roots = allowed_roots
        self._local_skill_roots = local_skill_roots

    async def count_files(
        self, path: str, policy: FileCountPolicy | None = None, *, timeout_seconds: float = 2.0,
    ) -> CountFilesResult:
        result = await count_files(
            self._root, path, allowed_roots=self._allowed_roots, policy=policy,
            local_roots=self._local_skill_roots, timeout_seconds=timeout_seconds,
        )
        return CountFilesResult(**result)
