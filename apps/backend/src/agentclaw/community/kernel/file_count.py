"""Neutral values for current-runtime file counting."""

from dataclasses import dataclass
import hashlib
import json
from typing import Literal


@dataclass(frozen=True)
class FileCountQuery:
    bot_id: str
    entity_id: str
    stage: Literal["draft", "verify", "online"]
    path: str
    request_id: str
    count_mode: Literal["raw", "effective", "defaults"] = "raw"
    timeout_seconds: float = 2.0


@dataclass(frozen=True)
class FileCountBuildPolicy:
    """Versioned system patterns, separate from literal user exclusions."""

    engine_type: str
    default_excludes: tuple[str, ...]
    additional_excludes: tuple[str, ...] = ()

    @property
    def revision(self) -> str:
        value = {
            "engine_type": self.engine_type,
            "default_excludes": self.default_excludes,
            "additional_excludes": self.additional_excludes,
        }
        return hashlib.sha256(
            json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    def payload(self) -> dict:
        return {
            "schema_version": 1,
            "engine_type": self.engine_type,
            "default_excludes": list(self.default_excludes),
            "additional_excludes": list(self.additional_excludes),
            "revision": self.revision,
        }


@dataclass(frozen=True)
class FileCountPolicy:
    """One immutable, authorized build-ignore snapshot for all current instances."""

    paths: tuple[str, ...]
    ignore_revision: int
    build_policy: FileCountBuildPolicy | None = None

    def metadata(self) -> dict:
        result = {
            "count_mode": "effective",
            "rule_source": "build_ignore",
            "ignore_revision": self.ignore_revision,
            "exclude_local_skills": False,
        }
        if self.build_policy is not None:
            result["build_policy_revision"] = self.build_policy.revision
        return result


@dataclass(frozen=True)
class FileCountBinding:
    id: int
    device_provider: str
    device_id: str


class FileCountError(ValueError):
    """A stable safe error code, without upstream exception details."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def safe_log_fields(value):
    """Copy structured boundary fields and recursively remove reusable credentials."""
    # COSEC: case-insensitive credential matching also covers nested lists/maps.
    if isinstance(value, dict):
        return {
            key: "[REDACTED]"
            if any(
                part in str(key).lower()
                for part in (
                    "token",
                    "authorization",
                    "cookie",
                    "password",
                    "secret",
                    "key",
                    "credential",
                    "session",
                )
            )
            else safe_log_fields(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [safe_log_fields(item) for item in value]
    return value
