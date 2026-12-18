"""Run-relative storage. The mount, not a plugin, selects the backing bucket and prefix."""

from __future__ import annotations

from pathlib import Path

from .errors import CapabilityNotGranted


class RunStorage:
    """Read input/ and read/write output/. Without mounts use a private in-memory store."""

    def __init__(
        self, *, input_dir: Path | None = None, output_dir: Path | None = None, granted: bool = True
    ) -> None:
        self._roots = {"input": input_dir, "output": output_dir}
        self._memory: dict[str, bytes] = {}
        self._granted = granted
        self.written: set[str] = set()

    def _path(self, key: str, *, writing: bool = False) -> Path | None:
        if not self._granted:
            raise CapabilityNotGranted("storage@1")
        area, *parts = key.split("/")
        if (
            area not in self._roots
            or not parts
            or "\\" in key
            or "\x00" in key
            or any(p in {"", ".", ".."} for p in parts)
        ):
            raise ValueError("invalid run storage key")
        if writing and area != "output":
            raise ValueError("input storage is read-only")
        root = self._roots[area]
        if root is None:
            return None
        path = root.joinpath(*parts)
        if root.is_symlink() or path.resolve() != root.resolve().joinpath(*parts):
            raise ValueError("symlink in run storage key")
        return path

    async def read(self, key: str, *, offset: int = 0, limit: int | None = None) -> bytes:
        path = self._path(key)
        if offset < 0 or (limit is not None and limit < 0):
            raise ValueError("invalid storage range")
        if path is None:
            if key not in self._memory:
                raise FileNotFoundError(key)
            return self._memory[key][offset : None if limit is None else offset + limit]
        with path.open("rb") as stream:
            stream.seek(offset)
            return stream.read(limit)

    async def write(self, key: str, data: bytes) -> str:
        path = self._path(key, writing=True)
        if path is None:
            self._memory[key] = data
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.written.add(key)
        return key
