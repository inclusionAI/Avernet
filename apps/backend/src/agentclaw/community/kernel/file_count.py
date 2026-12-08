"""Neutral values for current-runtime file counting."""
from dataclasses import dataclass
from typing import Literal

MAX_FILTER_RULE_BYTES = 1024 * 1024


@dataclass(frozen=True)
class FileCountQuery:
    bot_id: str
    entity_id: str
    stage: Literal["draft", "verify", "online"]
    path: str
    request_id: str
    apply_build_ignore: bool = False
    exclude_skills_local: bool = False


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


@dataclass(frozen=True)
class FileCountFilterSpec:
    apply_build_ignore: bool = False
    exclude_skills_local: bool = False
    ignore_paths: tuple[str, ...] = ()
    ignore_revision: int = 0
    ignore_engine_type: str | None = None

    def __post_init__(self) -> None:
        if type(self.ignore_revision) is not int or self.ignore_revision < 0:
            raise FileCountError("invalid_ignore_path")
        if not self.apply_build_ignore:
            if self.ignore_paths or self.ignore_revision != 0 or self.ignore_engine_type is not None:
                raise FileCountError("invalid_ignore_path")
            return
        if not isinstance(self.ignore_engine_type, str) or not self.ignore_engine_type.strip():
            raise FileCountError("unsupported_engine")
        if sum(len(item.encode("utf-8")) + 1 for item in self.ignore_paths) > MAX_FILTER_RULE_BYTES:
            raise FileCountError("invalid_ignore_path")

    @property
    def enabled(self) -> bool:
        return self.apply_build_ignore or self.exclude_skills_local


def safe_log_fields(value):
    """Copy structured boundary fields and recursively remove reusable credentials."""
    # COSEC: case-insensitive credential matching also covers nested lists/maps.
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if any(part in str(key).lower() for part in (
                "token", "authorization", "cookie", "password", "secret", "key", "credential", "session",
            )) else safe_log_fields(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [safe_log_fields(item) for item in value]
    return value
