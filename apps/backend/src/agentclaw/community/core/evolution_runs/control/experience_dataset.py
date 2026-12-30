"""Private, write-once conversation inputs shared only within one Bot loop."""

import json
from dataclasses import asdict, replace
from typing import Protocol, runtime_checkable

from .objects import digest, encode, require, segment
from .protocols import Failure


@runtime_checkable
class SnapshotStore(Protocol):
    def create_once(self, rel_path: str, data: bytes) -> None:
        """Atomically retain the first object. Never overwrite a competing capture."""
        ...

    def read_bytes(self, rel_path: str) -> bytes | None: ...


def experience_root(payload, run_id):
    api = payload["spec"]["api"]
    return segment(
        api.get("experience_root") or payload.get("loop_root_run_id") or run_id
    )


def snapshot_key(api, root):
    prefix = "/".join(segment(api[k]) for k in ("tenant", "owner"))
    return f"rsi/registry/{segment(api['environment'])}/control/{prefix}/bot-experience/{root}.json"


def pin_retry(ctx, row, frozen):
    payload = row["payload"]
    root = experience_root(payload, row["id"])
    key = ctx.objects.root + f"bot-experience/{root}.json"
    if ctx.registry.read(key) is not None:
        frozen["api"]["experience_root"] = root
        return
    api = frozen["api"]
    if (
        api.get("legacy_history")
        and payload.get("round_index", 1) > 1
        and not api.get("experience_root")
        and ctx.registry.read(key + ".manifest") is None
    ):
        # An unfrozen operator loop may outlive a bridge upgrade. Its retry
        # is a new one-round job and must keep the original export contract.
        api.pop("experience_version")
        return
    # Only an original first round can have failed before the first capture.
    require(
        root == row["id"]
        and payload.get("round_index", 1) == 1
        and ctx.registry.read(key + ".manifest") is None,
        "missing_experience_snapshot",
        Failure.CONFLICT,
    )


def stage_experience(store, exporter, spec, payload, input_dir):
    api = payload["spec"]["api"]
    source = spec.bot_experience
    history = api.get("candidate_history")
    require(
        api["experience_version"] == 1
        and source.draft_only
        and source.actor_id == source.owner_id == api["owner"]
        and (source.include_sessions or source.include_feedback or history),
        "invalid_experience",
        Failure.DENIED,
    )
    require(
        isinstance(store, SnapshotStore),
        "immutable_storage_required",
        Failure.UNAVAILABLE,
    )
    loop_root = segment(payload.get("loop_root_run_id") or spec.run_id)
    root = experience_root(payload, spec.run_id)
    require(
        (loop_root == spec.run_id) == (payload.get("round_index", 1) == 1),
        "invalid_experience_root",
    )
    key = snapshot_key(api, root)
    binding_fields = asdict(source)
    if source.publication is None:
        binding_fields.pop("publication")
    if history:
        binding_fields["candidate_history"] = history
    binding = digest(encode([root, key, binding_fields]))
    directory = input_dir / "experience"
    require(
        not directory.exists() and not directory.is_symlink(),
        "experience_input_conflict",
    )
    names = [k for k in ("sessions", "feedback") if getattr(source, "include_" + k)]
    if history:
        names.append("candidates")
    raw = store.read_bytes(key)
    if raw is None:
        require(
            root == spec.run_id and store.read_bytes(key + ".manifest") is None,
            "missing_experience_snapshot",
            Failure.CONFLICT,
        )
        exporter.export_to_input_dir(source, input_dir)
        files = {
            k: (directory / f"{k}.jsonl").read_text(encoding="utf-8")
            for k in names
            if k != "candidates"
        }
        if history:
            prefix = key.rsplit("/bot-experience/", 1)[0]
            records = store.read_bytes(
                f"{prefix}/candidate-history/{segment(history)}.json"
            )
            require(
                records and digest(records) == history,
                "candidate_history_changed",
                Failure.CONFLICT,
            )
            files["candidates"] = "".join(
                encode(row).decode() + "\n" for row in json.loads(records)
            )
        data = encode(
            {"binding": binding, "files": files, "sha256": digest(encode(files))}
        )
        require(len(data) <= 12 * 1024 * 1024, "experience_too_large")
        store.create_once(key, data)
        raw = store.read_bytes(key)
    else:
        # Recheck live Bot ownership and the pinned genome, without querying history again.
        exporter.export_to_input_dir(
            replace(source, include_sessions=False, include_feedback=False), input_dir
        )
    require(
        raw and len(raw) <= 12 * 1024 * 1024,
        "experience_snapshot_unavailable",
        Failure.UNAVAILABLE,
    )
    snapshot = json.loads(raw)
    files = snapshot["files"]
    require(
        snapshot["binding"] == binding
        and set(files) == set(names)
        and snapshot["sha256"] == digest(encode(files)),
        "experience_snapshot_changed",
        Failure.CONFLICT,
    )
    directory.mkdir(parents=True, exist_ok=True)
    for k in names:
        (directory / f"{k}.jsonl").write_text(files[k], encoding="utf-8")
    manifest = {
        "kind": "bot_experience",
        "version": 1,
        "root_run_id": root,
        "sha256": snapshot["sha256"],
        "days": source.days,
        "limit": source.limit,
        "counts": {k: files[k].count("\n") for k in names},
    }
    encoded = encode(manifest)
    store.create_once(key + ".manifest", encoded)
    require(
        store.read_bytes(key + ".manifest") == encoded,
        "experience_manifest_changed",
        Failure.CONFLICT,
    )
    (directory / "manifest.json").write_bytes(encoded)


def describe(ctx, row):
    payload = row["payload"]
    if not payload["spec"]["api"].get("experience_version"):
        return {}
    root = experience_root(payload, row["id"])
    manifest = ctx.objects.read(f"bot-experience/{root}.json.manifest", optional=True)
    if manifest is None:
        return {"experience": {"root_run_id": root, "status": "pending"}}
    require(
        manifest["root_run_id"] == root, "experience_manifest_changed", Failure.CONFLICT
    )
    return {
        "experience": {
            k: manifest[k]
            for k in (
                "kind",
                "version",
                "root_run_id",
                "days",
                "limit",
                "counts",
                "sha256",
            )
        }
    }
