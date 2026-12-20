"""Immutable snapshots and owner-scoped publication metadata."""

import hashlib
import io
import json
import re
import stat
import unicodedata
import zipfile
from datetime import UTC, datetime

from .protocols import Actor, Failure, Rejected, ReleaseStore

MAX_BYTES = 24 * 1024 * 1024
MAX_FILES = 512


def now():
    return datetime.now(UTC).isoformat()


def encode(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        ensure_ascii=False,
    ).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, code="invalid_request", failure=Failure.INVALID):
    if not ok:
        raise Rejected(failure, code)


def segment(value):
    require(
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}", value),
        "invalid_identifier",
    )
    return value


def safe_path(path):
    require(
        isinstance(path, str)
        and len(path.encode()) <= 512
        and "\\" not in path
        and ":" not in path
        and all(
            p not in ("", ".", "..") and len(p.encode()) <= 240 and p == p.strip()
            for p in path.split("/")
        )
        and not any(unicodedata.category(c).startswith("C") for c in path),
        "unsafe_path",
    )
    return path


def unpack(upload):
    filename, content = upload
    safe_path(filename)
    require("/" not in filename, "unsafe_path")
    require(len(content) <= MAX_BYTES, "input_too_large", Failure.TOO_LARGE)
    if not filename.lower().endswith(".zip"):
        return {filename: content}
    result, seen, total = {}, set(), 0
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            require(
                len(archive.infolist()) <= MAX_FILES * 2,
                "too_many_entries",
                Failure.TOO_LARGE,
            )
            for entry in archive.infolist():
                name = safe_path(entry.orig_filename.removesuffix("/"))
                key = unicodedata.normalize("NFC", name).casefold()
                mode = stat.S_IFMT(entry.external_attr >> 16)
                require(
                    key not in seen
                    and not entry.flag_bits & 1
                    and mode in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG),
                    "invalid_archive_entry",
                )
                seen.add(key)
                if entry.is_dir():
                    continue
                total += entry.file_size
                require(
                    total <= MAX_BYTES and len(result) < MAX_FILES,
                    "input_too_large",
                    Failure.TOO_LARGE,
                )
                require(
                    entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                    "unsupported_compression",
                )
                result[name] = archive.read(entry)
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError) as exc:
        raise Rejected(Failure.INVALID, "invalid_archive") from exc
    require(result, "empty_archive")
    for name in result:
        prefix = unicodedata.normalize("NFC", name).casefold() + "/"
        require(not any(k.startswith(prefix) for k in seen), "conflicting_paths")
    return result


def page(items, query):
    offset, size = int(query.get("cursor", 0)), int(query.get("limit", 50))
    require(offset >= 0 and 1 <= size <= 200, "invalid_page")
    return {
        "items": items[offset : offset + size],
        "total": len(items),
        "next_cursor": str(offset + size) if offset + size < len(items) else None,
    }


class Objects:
    def __init__(self, registry: ReleaseStore, actor: Actor):
        self.registry = registry
        self.root = (
            f"{registry.root}control/{segment(actor.tenant)}/{segment(actor.owner)}/"
        )

    def read(self, key, optional=False):
        raw = self.registry.read(self.root + safe_path(key))
        if raw is None:
            require(optional, "resource_not_found", Failure.MISSING)
            return None
        return json.loads(raw)

    def write(self, key, data, immutable=False):
        path = self.root + safe_path(key)
        raw = encode(data)
        if immutable:
            self.registry.create(path, raw)
        else:
            require(
                self.registry.replace(path, raw),
                "storage_unavailable",
                Failure.UNAVAILABLE,
            )
        return data

    def list(self, kind):
        prefix = self.root + segment(kind) + "/"
        keys = self.registry.keys(prefix, 1000)
        require(len(keys) < 1000, "catalog_capacity", Failure.UNAVAILABLE)
        return [
            self.read(k[len(self.root) :])
            for k in sorted(keys)
            if k.startswith(prefix) and "/" not in k[len(prefix) :]
        ]

    def snapshot(self, uid, name, files, *, inline=False):
        require(isinstance(name, str) and 0 < len(name.strip()) <= 160, "invalid_name")
        entries = []
        for path, data in sorted(files.items()):
            sha = digest(data)
            self.registry.create(self.root + "blobs/" + sha, data)
            entries.append({"path": safe_path(path), "size": len(data), "sha256": sha})
        record = {
            "input_id": uid,
            "name": name,
            "created_at": now(),
            "status": "ready",
            "file_count": len(entries),
            "size_bytes": sum(e["size"] for e in entries),
            "files": entries,
            "sha256": digest(encode(entries)),
            "inline": inline,
        }
        return self.write("inputs/" + uid, record)

    def bindings(self, bindings, files, seed, required, resources):
        aliases, used, refs = set(), set(), []
        require(len(bindings) <= 16, "too_many_inputs")
        for item in bindings:
            alias = segment(item["alias"])
            require(
                alias not in aliases
                and set(item) in ({"alias", "input_id"}, {"alias", "part"}),
                "invalid_binding",
            )
            aliases.add(alias)
            if "part" in item:
                part = segment(item["part"])
                require(part in files and part not in used, "missing_input_part")
                used.add(part)
                uid = "in_" + digest(encode([seed, alias]))[:32]
                entry = self.snapshot(uid, alias, unpack(files[part]), inline=True)
            else:
                entry = self.read("inputs/" + segment(item["input_id"]))
                require(not entry["inline"], "private_snapshot", Failure.DENIED)
            require(entry["status"] == "ready", "input_archived", Failure.CONFLICT)
            refs.append(
                {
                    "alias": alias,
                    "input_id": entry["input_id"],
                    "sha256": entry["sha256"],
                }
            )
        require(set(files) == used, "unused_input_part")
        require(set(required) <= aliases, "required_input_missing")
        manifest = []
        for bind in refs + ([resources] if resources else []):
            row = self.read("inputs/" + bind["input_id"])
            require(row["sha256"] == bind["sha256"], "input_changed", Failure.CONFLICT)
            base = (
                "strategy/resources" if bind is resources else "inputs/" + bind["alias"]
            )
            manifest.extend(e | {"path": base + "/" + e["path"]} for e in row["files"])
        require(
            len(manifest) <= MAX_FILES
            and sum(e["size"] for e in manifest) <= MAX_BYTES,
            "input_too_large",
            Failure.TOO_LARGE,
        )
        return refs, manifest


def event(registry, row):
    """Single writer per scope. A retry of the same transition is a no-op."""
    api = ((row.get("payload") or {}).get("spec") or {}).get("api")
    if not api:
        return

    objects = Objects(registry, Actor(api["tenant"], api["owner"]))
    name = "timeline/" + segment(row["id"])
    events = objects.read(name, True) or []
    value = {"status": row["state"], "stage": row["payload"]["phase"]}
    if not events or any(events[-1][k] != v for k, v in value.items()):
        events.append(value | {"at": now(), "seq": len(events) + 1})
        objects.write(name, events)
