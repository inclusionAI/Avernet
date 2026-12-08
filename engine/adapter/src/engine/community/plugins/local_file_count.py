"""Shared file-count implementation for colocated Engine runtime filesystems."""
from pathlib import Path

from engine.community.core.file.models import CountFilesResult
from engine.community.kernel.file_count import normalize_ignore_paths
from engine.community.plugins.file_count import count_files


class LocalFileCountService:
    def __init__(
        self,
        root: Path,
        allowed_roots: tuple[Path, ...],
        *,
        rule_roots: tuple[tuple[Path, str], ...] | None = None,
    ) -> None:
        self._root = root
        self._allowed_roots = allowed_roots
        self._rule_roots = ((root, ""),) if rule_roots is None else rule_roots

    async def count_files(
        self,
        path: str,
        *,
        ignore_paths: tuple[str, ...] = (),
        exclude_skills_local: bool = False,
    ) -> CountFilesResult:
        normalized = normalize_ignore_paths(ignore_paths)
        result = await count_files(
            self._root,
            path,
            allowed_roots=self._allowed_roots,
            ignore_paths=normalized,
            exclude_skills_local=exclude_skills_local,
            rule_roots=self._rule_roots,
        )
        return CountFilesResult(
            path=result["path"],
            file_count=result["file_count"],
            elapsed_ms=result["elapsed_ms"],
            filters_applied=bool(normalized) or exclude_skills_local,
            ignore_rule_count=len(normalized),
            exclude_skills_local=exclude_skills_local,
        )
