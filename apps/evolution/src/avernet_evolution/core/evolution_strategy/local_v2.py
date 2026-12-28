"""Local and mounted-directory implementations for StrategyContext v2 ports.

Pure stdlib + pathlib (transport-free, no ``os`` import) so strategies using
``state.kv@1``, ``experience.tasks@1``, ``repos.readonly@1`` and
``agents.isolated@1`` can be developed and tested identically in-process and
against mounted OSS directories.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from .errors import CapabilityNotGranted
from .models import (
    RepoMutationScope,
    RepoPatch,
    SubagentResult,
    TaskSummary,
)

SubagentHandler = Callable[[str, str, Path | None, bool, int], Awaitable[SubagentResult]]


def _safe_rel(path: str) -> str:
    if not path or path.startswith("/") or "\\" in path:
        raise ValueError(f"invalid relative path: {path!r}")
    parts = PurePosixPath(path).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"path traversal refused: {path!r}")
    return "/".join(parts)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compute_evidence_fingerprint(
    task_dir: Path, task_doc: dict[str, Any]
) -> tuple[str, list[dict[str, Any]]]:
    """Compute the canonical v1 evidence fingerprint from a task directory.

    Matches the ``rsi-analysis-contract`` v1 hash specification: sorted entries
    over ``(kind, id)``, deduplicated ``coverage.missing``, compact UTF-8 JSON.
    """

    app = str(task_doc.get("app", ""))
    space_id = str(task_doc.get("space_id", ""))
    dima_id = str(task_doc.get("dima_id", ""))
    task_key = f"{app}/{space_id}/{dima_id}"
    entries: list[dict[str, Any]] = []

    dima_path = task_dir / "dima.json"
    if dima_path.is_file():
        entries.append(
            {
                "kind": "dima",
                "id": f"{space_id}:{dima_id}",
                "content_sha256": _sha256_file(dima_path),
                "coverage": {"missing": []},
            }
        )
    else:
        entries.append(
            {
                "kind": "dima",
                "id": f"{space_id}:{dima_id}",
                "content_sha256": None,
                "coverage": {"missing": ["dima.json"]},
            }
        )

    for pr in task_doc.get("prs") or []:
        if not isinstance(pr, dict):
            continue
        repo = str(pr.get("repository") or "unknown")
        iid = str(pr.get("iid") or pr.get("id") or "")
        snap_rel = str(pr.get("snapshot") or "")
        pr_hash: str | None = None
        missing: list[str] = []
        if snap_rel:
            candidate = task_dir / _safe_rel(snap_rel.split(f"{task_key}/", 1)[-1])
            if candidate.is_file():
                pr_hash = _sha256_file(candidate)
            elif candidate.is_dir():
                manifest = candidate / "manifest.json"
                if manifest.is_file():
                    pr_hash = _sha256_file(manifest)
                else:
                    missing.append("manifest.json")
            else:
                missing.append("snapshot")
        else:
            missing.append("snapshot")
        entries.append(
            {
                "kind": "pr",
                "id": f"{repo}:{iid}",
                "content_sha256": pr_hash,
                "coverage": {"missing": sorted(set(missing))},
            }
        )

    sessions_root = task_dir / "sessions"
    for session_id in task_doc.get("sessions") or []:
        sid = str(session_id)
        if sid in ("", ".", "..") or "/" in sid or "\\" in sid:
            raise ValueError("invalid task session")
        session_dir = sessions_root / sid
        sess_hash: str | None = None
        missing = []
        if session_dir.is_dir():
            snapshots = sorted(p for p in session_dir.iterdir() if p.is_dir())
            if snapshots:
                latest = snapshots[-1]
                manifest = latest / "manifest.json"
                rollout = latest / "rollout.jsonl.gz"
                if manifest.is_file():
                    sess_hash = _sha256_file(manifest)
                elif rollout.is_file():
                    sess_hash = _sha256_file(rollout)
                else:
                    missing.append("rollout.jsonl.gz")
            else:
                missing.append("snapshot")
        else:
            missing.append("session_dir")
        entries.append(
            {
                "kind": "session",
                "id": sid,
                "content_sha256": sess_hash,
                "coverage": {"missing": sorted(set(missing))},
            }
        )

    entries.sort(key=lambda item: (item["kind"], item["id"]))
    canonical = json.dumps(
        {"fingerprint_version": 1, "task_key": task_key, "entries": entries},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest(), entries


class LocalStateStore:
    """In-memory and optional mounted-dir implementation of ``RunStateStore``."""

    def __init__(
        self,
        initial: dict[str, dict[str, Any]] | None = None,
        *,
        input_dir: Path | None = None,
        output_dir: Path | None = None,
    ) -> None:
        self._initial: dict[str, dict[str, Any]] = {
            _safe_rel(k): json.loads(json.dumps(v)) for k, v in (initial or {}).items()
        }
        self._input_dir = input_dir
        self._output_dir = output_dir
        self.written: dict[str, dict[str, Any]] = {}

    async def get(self, key: str) -> dict[str, Any] | None:
        clean = _safe_rel(key)
        if clean in self.written:
            return json.loads(json.dumps(self.written[clean]))
        if clean in self._initial:
            return json.loads(json.dumps(self._initial[clean]))
        if self._input_dir is not None:
            path = (self._input_dir / f"{clean}.json").resolve()
            if not path.is_relative_to(self._input_dir.resolve()):
                raise ValueError(f"state key escapes input_dir: {key!r}")
            if path.is_file():
                return json.loads(path.read_text(encoding="utf-8"))
        return None

    async def put(self, key: str, value: dict[str, Any]) -> None:
        clean = _safe_rel(key)
        serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)
        self.written[clean] = json.loads(serialized)
        if self._output_dir is not None:
            path = (self._output_dir / f"{clean}.json").resolve()
            if not path.is_relative_to(self._output_dir.resolve()):
                raise ValueError(f"state key escapes output_dir: {key!r}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(serialized + "\n", encoding="utf-8")


def _parse_record_timestamp(record: dict[str, Any]) -> datetime | None:
    for key in ("timestamp", "started_at", "created_at", "gmt_create"):
        val = record.get(key)
        if val is None or isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            sec = float(val) / 1000.0 if abs(float(val)) >= 1e12 else float(val)
            return datetime.fromtimestamp(sec, tz=UTC)
        if isinstance(val, str) and val.strip():
            raw = val.strip()
            if raw.endswith("Z"):
                raw = raw[:-1] + "+00:00"
            try:
                dt = datetime.fromisoformat(raw)
                return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
            except ValueError:
                continue
    return None


def _load_experience_records(base_dir: Path | None, stem: str) -> list[dict[str, Any]]:
    if base_dir is None or not base_dir.is_dir():
        return []
    jsonl_path = base_dir / f"{stem}.jsonl"
    if jsonl_path.is_file():
        records: list[dict[str, Any]] = []
        for line in jsonl_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            item = json.loads(stripped)
            if isinstance(item, dict):
                records.append(item)
        return records
    json_path = base_dir / f"{stem}.json"
    if json_path.is_file():
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict) and isinstance(payload.get("items"), list):
            return [item for item in payload["items"] if isinstance(item, dict)]
    return []


def load_parent_genome(parent_dir: Path, *, default_revision: str) -> Any:
    """Load an optional pre-exported Bot genome snapshot from ``run_input_dir/parent_genome``."""

    from .local import StaticRevision

    if not parent_dir.is_dir():
        return StaticRevision(id=default_revision, seq="1", files={})
    resolved_root = parent_dir.resolve()
    rev_id = default_revision
    seq = "1"
    spec: dict[str, Any] = {}
    manifest_path = resolved_root / "manifest.json"
    if manifest_path.is_file() and not manifest_path.is_symlink():
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if isinstance(raw.get("id"), str) and raw["id"].strip():
                rev_id = raw["id"].strip()
            if raw.get("seq") is not None:
                seq = str(raw["seq"])
            if isinstance(raw.get("spec"), dict):
                spec = dict(raw["spec"])
    files_root = resolved_root / "files" if (resolved_root / "files").is_dir() else resolved_root
    files: dict[str, str] = {}
    for entry in sorted(files_root.rglob("*")):
        if entry.is_symlink() or not entry.is_file():
            continue
        if files_root == resolved_root and entry.name == "manifest.json":
            continue
        resolved = entry.resolve()
        if not resolved.is_relative_to(files_root):
            raise ValueError(f"parent genome file escapes snapshot root: {entry}")
        rel = entry.relative_to(files_root).as_posix()
        # Cumulative diffs must apply to the original bytes, including CRLF.
        files[rel] = resolved.read_bytes().decode("utf-8")
    return StaticRevision(id=rev_id, seq=seq, spec=spec, files=files)


class UnavailableDataset:
    async def list_files(self) -> list[str]:
        raise CapabilityNotGranted("dataset.files@1")

    async def read_file(self, path: str) -> bytes:
        raise CapabilityNotGranted("dataset.files@1")


class LocalDatasetFiles:
    """Immutable inventory of the verified, read-only mount."""

    def __init__(self, root: Path, checksums: dict[str, str]) -> None:
        self.root = root.resolve()
        self._checksums = dict(checksums)

    async def list_files(self) -> list[str]:
        return sorted(self._checksums)

    async def read_file(self, path: str) -> bytes:
        if _safe_rel(path) != path or path not in self._checksums:
            raise ValueError("unknown dataset file")
        target = self.root / path
        if target.resolve() != target or not target.is_file():
            raise ValueError("unsafe dataset file")
        data = target.read_bytes()
        if hashlib.sha256(data).hexdigest() != self._checksums[path]:
            raise ValueError("dataset file changed")
        return data


class LocalTaskArchive:
    """Lazy, read-only task & Bot experience archive backed by mounted snapshots."""

    def __init__(
        self,
        root: Path,
        *,
        index_path: Path | None = None,
        dataset_files: Path | None = None,
        experience_dir: Path | None = None,
    ) -> None:
        self._root = root.resolve()
        self._dataset_files = dataset_files
        self._tasks_root = dataset_files or (
            (self._root / "tasks") if (self._root / "tasks").is_dir() else self._root
        )
        self._index_path = index_path or (self._root / "tasks-index.json")
        self._experience_dir = experience_dir.resolve() if experience_dir is not None else None

    async def candidates(self, *, limit: int = 10) -> list[dict[str, Any]]:
        """Return the selected historical evidence in the order frozen by the host."""
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("candidate history limit must be between 1 and 10")
        return _load_experience_records(self._experience_dir, "candidates")[:limit]

    async def sessions(self, *, days: int, limit: int = 500, revision: str | None = None) -> list[Any]:
        records = _load_experience_records(self._experience_dir, "sessions")
        cutoff = datetime.now(UTC) - timedelta(days=days) if days > 0 else None
        out: list[dict[str, Any]] = []
        for rec in records:
            if revision is not None and rec.get("revision") != revision:
                continue
            if cutoff is not None:
                ts = _parse_record_timestamp(rec)
                if ts is not None and ts < cutoff:
                    continue
            out.append(rec)
            if len(out) >= max(0, limit):
                break
        return out

    async def feedback(self, *, days: int, kinds: list[str] | None = None, limit: int = 500) -> list[Any]:
        records = _load_experience_records(self._experience_dir, "feedback")
        cutoff = datetime.now(UTC) - timedelta(days=days) if days > 0 else None
        wanted_kinds = set(kinds) if kinds is not None else None
        out: list[dict[str, Any]] = []
        for rec in records:
            if wanted_kinds is not None:
                kind = rec.get("kind") or rec.get("feedback_type")
                if kind not in wanted_kinds:
                    continue
            if cutoff is not None:
                ts = _parse_record_timestamp(rec)
                if ts is not None and ts < cutoff:
                    continue
            out.append(rec)
            if len(out) >= max(0, limit):
                break
        return out

    async def list_tasks(self, *, ids: list[str] | None = None) -> list[TaskSummary]:
        if self._dataset_files is not None:
            summaries = self._scan_tasks()
            if not summaries:
                raise ValueError("dataset has no task archives")
        else:
            summaries = self._load_from_index() if self._index_path.is_file() else self._scan_tasks()
        if ids is None:
            return summaries
        wanted = set(ids)
        return [item for item in summaries if item.task_key in wanted or item.dima_id in wanted]

    def _load_from_index(self) -> list[TaskSummary]:
        raw = json.loads(self._index_path.read_text(encoding="utf-8"))
        items = raw.get("tasks", [])
        summaries = [
            TaskSummary(
                task_key=str(item["task_key"]),
                app=str(item["app"]),
                space_id=str(item["space_id"]),
                dima_id=str(item["dima_id"]),
                title=str(item.get("title", "")),
                status=str(item.get("status", "")),
                terminal_eligible=bool(item.get("terminal_eligible", False)),
                evidence_fingerprint=str(item["evidence_fingerprint"]),
                has_prs=bool(item.get("has_prs", False)),
                has_sessions=bool(item.get("has_sessions", False)),
            )
            for item in items
        ]
        return sorted(summaries, key=lambda item: item.task_key)

    def _scan_tasks(self) -> list[TaskSummary]:
        summaries: list[TaskSummary] = []
        if not self._tasks_root.is_dir():
            return summaries
        for task_file in sorted(self._tasks_root.glob("*/*/*/task.json")):
            doc = json.loads(task_file.read_text(encoding="utf-8"))
            task_dir = task_file.parent
            current = doc.get("current") or {}
            app = str(doc["app"])
            space_id = str(doc["space_id"])
            dima_id = str(doc["dima_id"])
            if self._dataset_files is not None:
                if (app, space_id, dima_id) != task_dir.relative_to(self._tasks_root).parts:
                    raise ValueError("task identity mismatch")
                dima = task_dir / "dima.json"
                if not dima.is_file() or not isinstance(json.loads(dima.read_bytes()), dict):
                    raise ValueError("invalid task feedback")
            fingerprint, _ = compute_evidence_fingerprint(task_dir, doc)
            summaries.append(
                TaskSummary(
                    task_key=f"{app}/{space_id}/{dima_id}",
                    app=app,
                    space_id=space_id,
                    dima_id=dima_id,
                    title=str(doc.get("title", "")),
                    status=str(current.get("status", "")),
                    terminal_eligible=bool(current.get("terminal_review_eligible", False)),
                    evidence_fingerprint=fingerprint,
                    has_prs=bool(doc.get("prs")),
                    has_sessions=bool(doc.get("sessions")),
                )
            )
        return sorted(summaries, key=lambda item: item.task_key)

    def task_tree(self) -> Path:
        """Expose only the explicit mounted task tree, including unindexed context."""
        root = self._dataset_files or (self._root / "tasks")
        if root.is_symlink() or not root.is_dir() or root.resolve() != root:
            raise ValueError("missing or unsafe task tree")
        return root

    def task_dir(self, task_key: str) -> Path:
        clean = _safe_rel(task_key)
        resolved = (self._tasks_root / clean).resolve()
        if not resolved.is_relative_to(self._tasks_root.resolve()):
            raise ValueError(f"task_key escapes archive root: {task_key!r}")
        if not resolved.is_dir():
            raise FileNotFoundError(task_key)
        return resolved

    async def read_file(self, task_key: str, rel_path: str) -> bytes:
        base = self.task_dir(task_key)
        clean = _safe_rel(rel_path)
        target = (base / clean).resolve()
        if not target.is_relative_to(base):
            raise ValueError(f"path escapes task directory: {rel_path!r}")
        if not target.is_file():
            raise FileNotFoundError(f"{task_key}/{clean}")
        return target.read_bytes()


class LocalRepoWorkspace:
    """Isolated git checkout backed by a local bundle or mirror."""

    def __init__(
        self,
        name: str,
        base_sha: str,
        root: Path,
        *,
        scope: RepoMutationScope | None = None,
    ) -> None:
        self.name = name
        self.base_sha = base_sha
        self.root = root
        self._scope = scope
        self.archive_tree = base_sha

    def _git(self, *args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True,
            capture_output=True,
        )
        # Universal newline translation would change patch context and its digest.
        return proc.stdout.decode("utf-8")

    async def to_patch(self, *, rationale: str, evidence: tuple[str, ...] = ()) -> RepoPatch:
        strict = self._scope is not None and self._scope.independent
        options = ("--no-renames", "--no-textconv") if strict else ()
        untracked = self._git("ls-files", "-z", "--others", "--exclude-standard").split("\0")[:-1]
        if untracked:
            self._git("--literal-pathspecs", "add", "-N", "--", *untracked)
        changed = tuple(
            sorted(self._git("diff", *options, "--name-only", "-z", self.base_sha).split("\0")[:-1])
        )
        if not changed:
            raise ValueError(f"repository workspace {self.name!r} unchanged: nothing to turn into a patch")
        if self._scope is not None:
            violations = [path for path in changed if not self._scope.permits(self.name, path)]
            if violations:
                raise ValueError(
                    f"repository edits outside authorized RepoMutationScope for {self.name!r}: {violations}"
                )
        config = ("-c", "core.quotePath=false") if strict else ()
        diff_text = self._git(*config, "diff", *options, "--no-ext-diff", "--binary", self.base_sha)
        if strict and "\nold mode " in diff_text:
            raise ValueError("independent repository patches do not support file mode changes")
        bundle_hash = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()
        return RepoPatch(
            repo=self.name,
            base_sha=self.base_sha,
            unified_diff=diff_text,
            changed_paths=changed,
            rationale=rationale,
            evidence=evidence,
            bundle_sha256=f"sha256:{bundle_hash}",
        )


class LocalRepoFactory:
    """Idempotent local checkout factory for pinned git bundles or bare/local repos."""

    def __init__(
        self,
        sources: dict[str, tuple[str, Path]],
        work_root: Path,
        *,
        scope: RepoMutationScope | None = None,
        inherited: dict[str, str] | None = None,
    ) -> None:
        self._inherited = dict(inherited or {})
        self._sources = dict(sources)
        self._work_root = work_root.resolve()
        self._scope = scope
        self._workspaces: dict[tuple[str, str], LocalRepoWorkspace] = {}

    async def list_repos(self) -> dict[str, str]:
        return {name: sha for name, (sha, _) in sorted(self._sources.items())}

    @staticmethod
    def _clone_and_checkout(source_path: Path, dest: Path, base_sha: str) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--quiet", str(source_path), str(dest)],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "-C", str(dest), "checkout", "--quiet", base_sha],
            check=True,
            capture_output=True,
            text=True,
        )

    @staticmethod
    def _apply_previous(ws: LocalRepoWorkspace, diff: str) -> None:
        # Keep HEAD at the frozen commit. The next to_patch() produces a cumulative diff.
        subprocess.run(
            ["git", "-C", str(ws.root), "apply", "--index", "--whitespace=nowarn", "-"],
            input=diff.encode("utf-8"),
            check=True,
            capture_output=True,
        )
        paths = ws._git("diff", "--cached", "--no-renames", "--name-only", "-z", ws.base_sha).split("\0")[:-1]
        if not paths or ws._scope is None or any(not ws._scope.permits(ws.name, path) for path in paths):
            raise ValueError("inherited patch outside repository scope")
        # Freeze the export before any strategy edits. Keep the patch base unchanged.
        ws.archive_tree = ws._git("write-tree").strip()

    async def checkout(self, name: str, *, key: str) -> LocalRepoWorkspace:
        if name not in self._sources:
            raise KeyError(f"unknown repository: {name!r}")
        clean_key = _safe_rel(key)
        cache_key = (name, clean_key)
        if cache_key in self._workspaces:
            return self._workspaces[cache_key]
        base_sha, source_path = self._sources[name]
        dest = (self._work_root / clean_key / name).resolve()
        if not dest.is_relative_to(self._work_root):
            raise ValueError(f"checkout key escapes work_root: {key!r}")
        await asyncio.to_thread(self._clone_and_checkout, source_path, dest, base_sha)
        ws = LocalRepoWorkspace(name, base_sha, dest, scope=self._scope)
        if name in self._inherited:
            await asyncio.to_thread(self._apply_previous, ws, self._inherited[name])
        self._workspaces[cache_key] = ws
        return ws


@dataclass(frozen=True)
class SubagentCall:
    role: str
    prompt: str
    workdir: Path | None
    read_only: bool
    max_turns: int
    result: SubagentResult


class LocalSubagentRunner:
    """Records and executes isolated blank-context subagent invocations."""

    def __init__(self, handler: SubagentHandler, *, budget: Any | None = None) -> None:
        self._handler = handler
        self._budget = budget
        self.calls: list[SubagentCall] = []

    async def run(
        self,
        *,
        role: str,
        prompt: str,
        workdir: Path | None = None,
        read_only: bool = True,
        max_turns: int = 20,
    ) -> SubagentResult:
        if not role.strip():
            raise ValueError("subagent role must not be empty")
        result = await self._handler(role, prompt, workdir, read_only, max_turns)
        if not isinstance(result, SubagentResult):
            raise TypeError(f"subagent handler returned {type(result)!r}, expected SubagentResult")
        if self._budget is not None and result.cost_usd > 0:
            await self._budget.charge(result.cost_usd, f"subagent:{role}")
        self.calls.append(
            SubagentCall(
                role=role,
                prompt=prompt,
                workdir=workdir,
                read_only=read_only,
                max_turns=max_turns,
                result=result,
            )
        )
        return result


class _UnavailableBase:
    _capability = "unknown"

    def __init__(self, granted: bool) -> None:
        self._granted = granted

    def _refuse(self) -> None:
        if self._granted:
            raise NotImplementedError(f"no local provider for {self._capability}")
        raise CapabilityNotGranted(self._capability)


class UnavailableStateStore(_UnavailableBase):
    _capability = "state.kv@1"

    async def get(self, key: str) -> dict[str, Any] | None:
        self._refuse()

    async def put(self, key: str, value: dict[str, Any]) -> None:
        self._refuse()


class UnavailableRepoFactory(_UnavailableBase):
    _capability = "repos.readonly@1"

    async def list_repos(self) -> dict[str, str]:
        self._refuse()

    async def checkout(self, name: str, *, key: str) -> Any:
        self._refuse()


class UnavailableSubagents(_UnavailableBase):
    _capability = "agents.isolated@1"

    async def run(
        self,
        *,
        role: str,
        prompt: str,
        workdir: Path | None = None,
        read_only: bool = True,
        max_turns: int = 20,
    ) -> SubagentResult:
        self._refuse()
