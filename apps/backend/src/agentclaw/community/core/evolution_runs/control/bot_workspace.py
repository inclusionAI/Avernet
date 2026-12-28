"""Build and verify an isolated OpenClaw evaluation workspace from a frozen release."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from avernet_genome.gene_paths import split

from agentclaw.community.core.bot_genome.capture.capture import agents_md_text
from agentclaw.community.core.workspace.protected_entries import (
    IDENTITY_FILE_NAMES,
    protected_entry_refusal,
)
from agentclaw.community.core.workspace.skill_sync import FILESYSTEM_SKILL_SYNC

LEGACY_TARGET = "persona/SOUL.md"
_DOCUMENTS = {".md", ".txt", ".rst", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml"}


class EvalParentMismatch(ValueError):
    """The release and the frozen parent do not agree."""


def _manifest(root: Path) -> dict[Path, tuple[str, str]]:
    if any(p.is_symlink() for p in (root.parent, root, root / "workspace")):
        raise EvalParentMismatch("unsafe workspace path")
    entries = {}
    for item in root.rglob("*"):
        path = item.relative_to(root)
        if item.is_symlink():
            entries[path] = ("link", os.readlink(item))
        elif item.is_dir():
            entries[path] = ("directory", "")
        elif item.is_file():
            with item.open("rb") as stream:
                entries[path] = (
                    "file",
                    hashlib.file_digest(stream, "sha256").hexdigest(),
                )
        else:
            raise EvalParentMismatch("unexpected release entry")
    return entries


def asset_paths(gene: str) -> tuple[Path, ...]:
    """Map only captured document assets to fixed OpenClaw release roots."""
    kind, parts = split(gene)
    if not parts or any(
        not part
        or part.startswith(".")
        or "/" in part
        or "\\" in part
        or any(ord(c) < 32 for c in part)
        for part in parts
    ):
        raise EvalParentMismatch("invalid asset path")
    name = Path(*parts)
    if kind == "persona" and len(parts) == 1 and parts[0] in IDENTITY_FILE_NAMES:
        if parts[0] not in {"MEMORY.md", "IDENTITY.md"}:
            return (Path("workspace") / name,)
    if name.suffix.lower() in _DOCUMENTS and len(parts) >= 2:
        if (
            kind == "resources"
            and parts[0] == "data"
            and not protected_entry_refusal(name.as_posix())
        ):
            return (Path("workspace") / name,)
        if kind == "skills":
            paths = FILESYSTEM_SKILL_SYNC
            return tuple(
                Path(root) / paths.local_name / name
                for root in (paths.legacy_root, paths.pool_root)
            )
    raise EvalParentMismatch("unsupported Bot document")


def _replacement(
    path: Path, released: bytes, original: bytes, proposed: bytes
) -> bytes:
    if not proposed.strip() or original == proposed:
        raise EvalParentMismatch("empty or unchanged candidate")
    if path == Path("workspace/AGENTS.md"):
        # Capture strips the platform-managed appendix. Only preserve an unambiguous suffix.
        if (
            agents_md_text(released.decode()).encode() != original
            or agents_md_text(proposed.decode()).encode() != proposed
        ):
            raise EvalParentMismatch("AGENTS.md differs from the captured document")
        if released != original:
            base = original.rstrip()
            if not released.startswith(base):
                raise EvalParentMismatch("ambiguous AGENTS.md reference section")
            rendered = proposed.rstrip() + released[len(base) :]
            if agents_md_text(rendered.decode()).encode() != proposed:
                raise EvalParentMismatch("invalid AGENTS.md reference section")
            return rendered
    if released != original:
        raise EvalParentMismatch("release differs from frozen parent")
    return proposed


class OpenClawWorkspace:
    """Stage only approved documents. The deployment supplies both trusted roots."""

    def __init__(self, release: Path, staging_root: Path):
        if (
            staging_root.is_symlink()
            or staging_root.parent.is_symlink()
            or not staging_root.is_dir()
            or not release.is_dir()
            or staging_root.resolve().is_relative_to(release.resolve())
        ):
            raise EvalParentMismatch("unsafe evaluation roots")
        self.parent = release
        self.stage = staging_root / ("rsi-" + uuid4().hex)
        self.child = self.stage / "openclaw"
        self._owned: os.stat_result | None = None
        self.runtime_files: dict[str, tuple[bytes, bytes]] = {}

    @asynccontextmanager
    async def staged(
        self, old: dict[str, bytes], new: dict[str, bytes]
    ) -> AsyncIterator[None]:
        """Never reclaim files while the staging or verification thread is using them."""
        try:
            await _run_io(self.prepare, old, new)
            yield
            await _run_io(self.verify)
        finally:
            await _run_io(self.cleanup)

    async def verify_runtime(
        self, *, candidate: bool, read: Callable[[str], Awaitable[bytes | None]]
    ) -> None:
        """Read the exact logical paths for one bound device before scoring."""
        if self._owned is None or not self.runtime_files:
            raise EvalParentMismatch("no staged evaluation documents")
        for path, (original, changed) in self.runtime_files.items():
            if await read(path) != (changed if candidate else original):
                raise EvalParentMismatch(
                    "runtime document differs from expected revision"
                )

    def prepare(self, old: dict[str, bytes], new: dict[str, bytes]) -> None:
        if not old or old.keys() != new.keys():
            raise EvalParentMismatch("missing or unexpected candidate document")
        self.before = _manifest(self.parent)
        self.after = self.before.copy()
        self.runtime_files.clear()
        replacements = {}
        for gene, original in old.items():
            options = asset_paths(gene)
            matches = [
                path for path in options if self.before.get(path, ("",))[0] == "file"
            ]
            if len(matches) != 1 or matches[0] in replacements:
                raise EvalParentMismatch("absent or ambiguous release document")
            path = matches[0]
            # All ancestors must be real directories. Never follow a release symlink to write a member.
            if any(
                self.before.get(d) != ("directory", "")
                for d in path.parents
                if d != Path(".")
            ):
                raise EvalParentMismatch("unsafe release document")
            released = (self.parent / path).read_bytes()
            changed = _replacement(path, released, original, new[gene])
            replacements[path] = changed
            self.after[path] = ("file", hashlib.sha256(changed).hexdigest())
            logical = path.as_posix()
            if gene.startswith("persona/"):
                logical = "identity/" + path.name
            self.runtime_files[logical] = (released, changed)
            if len(options) == 2 and path == options[1]:
                # The active link is built on the device. Verify what the agent can actually load.
                paths = FILESYSTEM_SKILL_SYNC
                active = Path(paths.legacy_root) / path.relative_to(
                    Path(paths.pool_root) / paths.local_name
                )
                self.runtime_files[active.as_posix()] = (released, changed)
        self.stage.mkdir()
        self._owned = self.stage.stat()
        shutil.copytree(
            self.parent,
            self.child,
            symlinks=True,
            ignore=lambda directory, _: [
                p.name
                for p in replacements
                if self.parent / p.parent == Path(directory)
            ],
        )
        for path, data in replacements.items():
            if any((self.child / d).is_symlink() for d in path.parents):
                raise EvalParentMismatch("unsafe staged directory")
            with (self.child / path).open("xb") as stream:
                stream.write(data)
        self.verify()

    def verify(self) -> None:
        if _manifest(self.parent) != self.before or _manifest(self.child) != self.after:
            raise EvalParentMismatch("evaluation assets changed")

    def cleanup(self) -> None:
        if self._owned is not None:
            if not os.path.samestat(self._owned, self.stage.lstat()):
                raise EvalParentMismatch(
                    "refusing to remove a different evaluation directory"
                )
            shutil.rmtree(self.stage)
            self._owned = None


async def _run_io(action, *args) -> None:
    task = asyncio.create_task(asyncio.to_thread(action, *args))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


def published_document(root: Path, gene: str, *, optional=False) -> bytes | None:
    """Use the same trusted roots, unique paths and managed suffix as paired staging."""
    matches = []
    if root.is_symlink() or root.parent.is_symlink() or not root.is_dir():
        raise EvalParentMismatch("unsafe publication root")
    for path in asset_paths(gene):
        current = root
        for part in path.parts:
            current = current / part
            if current.is_symlink():
                raise EvalParentMismatch("unsafe publication member")
        if current.is_file():
            matches.append(current)
    if optional and not matches:
        return None
    if len(matches) != 1:
        raise EvalParentMismatch("absent or ambiguous release document")
    with matches[0].open("rb") as stream:
        data = stream.read(512 * 1024 + 1)
    if len(data) > 512 * 1024 or b"\0" in data:
        raise EvalParentMismatch("invalid release document")
    text = data.decode("utf-8")
    if gene == "persona/AGENTS.md":
        return agents_md_text(text).encode()
    return data
