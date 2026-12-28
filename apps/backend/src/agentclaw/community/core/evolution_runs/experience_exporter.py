"""Host-side Bot experience & active Genome snapshot exporter for ``mount_v1`` runs.

Exports read-only, immutable snapshots into ``run_input_dir`` before OSS upload so
sandboxed strategies can call ``ctx.experience.sessions()``,
``ctx.experience.feedback()`` and ``ctx.parent.read(...)`` without ever holding
database credentials or querying live production stores.
"""

from __future__ import annotations

import hashlib
import re
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Protocol, runtime_checkable

from avernet_genome.gene_paths import persona_path, resource_path, skill_path

from agentclaw.community.core.agentswarm.runtime.security import redact_pii
from agentclaw.community.core.bot_chat.log_database import log_operation
from agentclaw.community.core.bot_genome.genome_registry_protocol import (
    GenomeRegistryProtocol,
)
from agentclaw.community.core.bot_genome.models import BotRef
from agentclaw.community.core.content_store.tree import decode_tree_bytes
from agentclaw.community.core.repository.protocols.chat import (
    BotChatDbRepositoryProtocol,
)

_MAX_OBSERVATIONS_PER_TRACE = 32
_MAX_GENOME_FILE_BYTES = 512 * 1024


@dataclass(frozen=True)
class BotExperienceSnapshotSpec:
    """Bounded snapshot selection for one Bot's ``mount_v1`` strategy input."""

    bot_id: str
    owner_id: str
    entity_id: str = ""
    engine_type: str = "openclaw"
    bot_type: str = "personal"
    days: int = 14
    limit: int = 200
    include_sessions: bool = True
    include_feedback: bool = True
    include_genome: bool = True
    revision_ref: str = "active"
    entity_type: str = "staff"
    actor_id: str = ""
    persona_only: str = ""
    allowed_genes: tuple[str, ...] = ()
    draft_only: bool = False
    draft_base: str | None = None
    active_base: str | None = None
    publication: dict[str, int | str | list[str] | None] | None = None


@runtime_checkable
class ExperienceExporterProtocol(Protocol):
    """Exports Bot experience and/or active Genome snapshots into ``input_dir``."""

    def export_to_input_dir(
        self, spec: BotExperienceSnapshotSpec, input_dir: Path
    ) -> dict[str, int]: ...


def _safe_rel_posix(path: str) -> str:
    clean = path.strip().lstrip("/")
    if not clean or "\\" in clean:
        raise ValueError(f"invalid relative snapshot path: {path!r}")
    parts = PurePosixPath(clean).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"unsafe relative snapshot path: {path!r}")
    return "/".join(parts)


def _serialize_model(obj: Any) -> dict[str, Any]:
    if isinstance(obj, dict):
        return dict(obj)
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json", exclude_none=True)
    if hasattr(obj, "__dict__"):
        return {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
    return {"value": str(obj)}


# Never send trace metadata, device details or tool payloads to a strategy.
_PRIVATE = re.compile(
    r"(?i)(?:bearer\s+\S+|(?:authorization|cookie|password|secret|token|api[_-]?key)"
    r"""["']?\s*[:=]\s*[^\r\n]+|sk-[a-z0-9_-]{12,}|[\w.+-]+@[\w.-]+\.\w+|1[3-9]\d{9})"""
)


def _project(item, fields):
    return {
        key: redact_pii(_PRIVATE.sub("[redacted]", str(item[key])[:4096]))[:2048]
        for key in fields
        if item.get(key) is not None
    }


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(rec, ensure_ascii=False, sort_keys=True, default=str)
        for rec in records
    ]
    path.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")


def genome_text_files(spec, read):
    """Canonical text view. Never export engine config, credentials or shared skills."""
    files = {}
    total = 0

    def blob(digest):
        data = read(digest)
        if "sha256:" + hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("invalid Genome content digest")
        return data

    def members(digest):
        entries = decode_tree_bytes(blob(digest))
        if entries is None:
            raise ValueError("invalid Genome tree")
        return entries

    def add(path, data):
        nonlocal total
        if path in files or _safe_rel_posix(path) != path:
            raise ValueError("ambiguous Genome member")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            return
        if b"\x00" in data:
            return
        total += len(data)
        if (
            len(data) > _MAX_GENOME_FILE_BYTES
            or total > 128 * 1024 * 1024
            or len(files) >= 10000
        ):
            raise ValueError("Genome text snapshot exceeds budget")
        files[path] = data

    for item in spec.persona:
        add(persona_path(item.type), blob(item.digest))
    for item in spec.skills:
        if item.origin == "local":
            for member, data in members(item.digest):
                add(skill_path(item.name, member), data)
    for item in spec.resources:
        if item.path.endswith("/"):
            for member, value in members(item.digest):
                add(resource_path(item.path, member), value)
        else:
            add(resource_path(item.path), blob(item.digest))
    return files


class DefaultBotExperienceExporter:
    """Exports Bot chat traces, feedback records, and active Genome files to ``run_input_dir``."""

    def __init__(
        self,
        *,
        chat_repo: BotChatDbRepositoryProtocol | None = None,
        genome_registry: GenomeRegistryProtocol | None = None,
        include_document: Callable[[str], bool] | None = None,
        feedback_loader: Callable[[BotExperienceSnapshotSpec], list[dict[str, Any]]]
        | None = None,
    ) -> None:
        self._chat_repo = chat_repo
        self._genome_registry = genome_registry
        self._feedback_loader = feedback_loader
        self._include_document = include_document

    @log_operation()
    def _export_sessions(
        self, spec: BotExperienceSnapshotSpec, experience_dir: Path
    ) -> int:
        if not spec.include_sessions or self._chat_repo is None:
            return 0
        to_ms = int(time.time() * 1000)
        from_ms = max(0, to_ms - max(1, spec.days) * 86_400_000)
        rows, _ = self._chat_repo.list_ocb_traces(
            owner_id=spec.owner_id,
            from_ms=from_ms,
            to_ms=to_ms,
            page=1,
            limit=max(1, spec.limit),
            bot_id=spec.bot_id,
        )
        use_ocb = True
        if not rows:
            rows, _ = self._chat_repo.list_traces(
                owner_id=spec.owner_id,
                from_ms=from_ms,
                to_ms=to_ms,
                page=1,
                limit=max(1, spec.limit),
                bot_id=spec.bot_id,
            )
            use_ocb = False

        records: list[dict[str, Any]] = []
        for row in rows[: max(0, spec.limit)]:
            entry = _serialize_model(row)
            trace_id = str(entry.get("trace_id") or entry.get("id") or "").strip()
            if spec.draft_only:
                if entry.get("bot_id") != spec.bot_id:
                    raise PermissionError("unbound Bot trace")
                records.append(
                    {
                        "id": hashlib.sha256(trace_id.encode()).hexdigest()[:24],
                        **_project(entry, ("input", "output_preview", "status")),
                    }
                )
                continue
            if trace_id:
                obs_list = (
                    self._chat_repo.list_ocb_observations(trace_id)
                    if use_ocb
                    else self._chat_repo.list_legacy_observations(trace_id)
                )
                entry["observations"] = [
                    _serialize_model(obs)
                    for obs in obs_list[:_MAX_OBSERVATIONS_PER_TRACE]
                ]
            records.append(entry)

        _write_jsonl(experience_dir / "sessions.jsonl", records)
        return len(records)

    def _export_feedback(
        self, spec: BotExperienceSnapshotSpec, experience_dir: Path
    ) -> int:
        if not spec.include_feedback or self._feedback_loader is None:
            return 0
        records = [
            _serialize_model(item)
            for item in self._feedback_loader(spec)[: max(0, spec.limit)]
        ]
        if spec.draft_only:
            fields = (
                "id",
                "feedback_type",
                "reason",
                "comment",
                "user_message_content",
                "message_content",
            )
            records = [_project(item, fields) for item in records]
        _write_jsonl(experience_dir / "feedback.jsonl", records)
        return len(records)

    def _export_genome(self, spec: BotExperienceSnapshotSpec, input_dir: Path) -> int:
        if not spec.include_genome or self._genome_registry is None:
            return 0
        bot = BotRef(
            entity_id=spec.entity_id or spec.owner_id,
            bot_id=spec.bot_id,
            owner_id=spec.owner_id,
            engine_type=spec.engine_type,
            bot_type=spec.bot_type,
            entity_type=spec.entity_type,
        )
        rev = self._genome_registry.get_revision(bot, spec.revision_ref)
        genome_dir = input_dir / "parent_genome"
        files_dir = genome_dir / "files"
        files_dir.mkdir(parents=True, exist_ok=True)

        if spec.allowed_genes:
            files = genome_text_files(
                rev.spec, lambda digest: self._genome_registry.read_content(bot, digest)
            )
            # Keep all hashes for revision verification. Filter before writing any document bytes.
            written = 0
            for path, data in files.items():
                if self._include_document is not None and not self._include_document(
                    path
                ):
                    continue
                written += 1
                target = files_dir / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            manifest = {
                "id": str(rev.revision.id),
                "seq": str(rev.revision.seq),
                "text_files": {
                    path: hashlib.sha256(data).hexdigest()
                    for path, data in files.items()
                },
            }
            (genome_dir / "manifest.json").write_text(
                json.dumps(manifest, sort_keys=True), encoding="utf-8"
            )
            return written

        written = 0
        for persona in getattr(rev.spec, "persona", ()) or ():
            rel = _safe_rel_posix(persona_path(persona.type))
            if spec.persona_only and rel != spec.persona_only:
                continue
            data = self._genome_registry.read_content(bot, persona.digest)
            if len(data) <= _MAX_GENOME_FILE_BYTES:
                target = files_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                written += 1

        skills = () if spec.persona_only else getattr(rev.spec, "skills", ())
        for skill in skills or ():
            if getattr(skill, "origin", None) != "local" or not getattr(
                skill, "digest", None
            ):
                continue
            blob = self._genome_registry.read_content(bot, skill.digest)
            for sub_rel, sub_bytes in decode_tree_bytes(blob) or ():
                if len(sub_bytes) > _MAX_GENOME_FILE_BYTES:
                    continue
                rel = _safe_rel_posix(f"skills/{skill.name}/{sub_rel}")
                target = files_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(sub_bytes)
                written += 1

        manifest = {
            "id": str(rev.revision.id),
            "seq": str(rev.revision.seq),
        }
        if not spec.persona_only:
            manifest["spec"] = rev.spec.to_json()
        (genome_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        return written

    def export_to_input_dir(
        self, spec: BotExperienceSnapshotSpec, input_dir: Path
    ) -> dict[str, int]:
        experience_dir = input_dir / "experience"
        return {
            "sessions": self._export_sessions(spec, experience_dir),
            "feedback": self._export_feedback(spec, experience_dir),
            "genome_files": self._export_genome(spec, input_dir),
        }
