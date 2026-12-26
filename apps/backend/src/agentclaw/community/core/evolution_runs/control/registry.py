"""Host-only approved releases for the mounted RSI protocols.

Only the trusted deployment principal may publish under the configured prefix.
Neither the sandbox nor the strategy Bot is given a mount on this prefix.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict

from agentclaw.community.plugin_api.object_storage import (
    ImmutableObjectStorageCapability,
    ObjectCreateResult,
    ObjectReadStatus,
    ObjectStoragePlugin,
)

from .releases import Release, release_path


class MountedRegistry:
    def __init__(
        self, storage: ObjectStoragePlugin, namespace: str, protocols: frozenset[str]
    ):
        self.protocols = protocols
        if not isinstance(
            storage, ImmutableObjectStorageCapability
        ) or not re.fullmatch("[a-z0-9_-]+", namespace):
            raise ValueError("trusted RSI release storage is unavailable")
        self.storage = storage
        self.root = f"rsi/registry/{namespace}/"

    def read(self, key: str) -> bytes | None:
        result = self.storage.read_object(key)
        if result.status == ObjectReadStatus.NOT_FOUND:
            return None
        if result.status != ObjectReadStatus.FOUND or result.content is None:
            raise RuntimeError("RSI release read failed")
        return result.content

    def read_bytes(self, rel_path: str) -> bytes | None:
        return self.read(rel_path)

    def create_once(self, rel_path: str, data: bytes) -> None:
        """Retain a competing snapshot and let the reader validate the winner."""
        if not rel_path.startswith(self.root + "control/") or ".." in rel_path.split(
            "/"
        ):
            raise ValueError("invalid snapshot namespace")
        result = self.storage.create_object_if_absent(rel_path, data)
        if result not in (
            ObjectCreateResult.CREATED,
            ObjectCreateResult.ALREADY_EXISTS,
        ):
            raise RuntimeError("immutable snapshot write failed")

    def create(self, key: str, data: bytes) -> None:
        result = self.storage.create_object_if_absent(key, data)
        if (
            result
            not in (ObjectCreateResult.CREATED, ObjectCreateResult.ALREADY_EXISTS)
            or self.read(key) != data
        ):
            raise ValueError("immutable RSI publication conflict")

    def replace(self, key: str, data: bytes) -> bool:
        return bool(self.storage.put_object(key, data) and self.read(key) == data)

    def keys(self, prefix: str, limit: int) -> list[str]:
        return self.storage.list_objects(prefix, max_keys=limit)

    def resolve(self, ref: str, digest: str | None = None) -> Release | None:
        base = self.root + release_path(ref) + "/"
        if digest is None:
            pointer = self.read(base + "active")
            if pointer is None:
                return None
            digest = pointer.decode("ascii")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("invalid RSI digest")
        data = self.read(base + digest[7:] + ".json")
        if not data or len(data) > 1024:
            raise ValueError("missing approved release")
        release = Release(**json.loads(data))
        if (
            release.ref != ref
            or release.digest != digest
            or release.protocol not in self.protocols
        ):
            raise ValueError("mismatched approved release")
        return release

    def activate(self, ref: str, digest: str) -> Release:
        release = self.resolve(ref, digest)
        if not release or not self.storage.put_object(
            self.root + release_path(ref) + "/active", digest.encode()
        ):
            raise RuntimeError("RSI activation failed")
        if self.resolve(ref) != release:
            raise RuntimeError("RSI activation changed concurrently")
        return release

    def record(self, release: Release, *, activate: bool) -> Release:
        """Register a verified bundle after all its immutable objects are present."""
        if release.protocol not in self.protocols:
            raise ValueError("invalid strategy release")
        base = self.root + release_path(release.ref) + "/"
        self.create(
            base + release.digest[7:] + ".json",
            json.dumps(asdict(release), sort_keys=True).encode(),
        )
        return self.activate(release.ref, release.digest) if activate else release
