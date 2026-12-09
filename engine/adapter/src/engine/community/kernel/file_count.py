"""Stable transport-neutral file count failures shared across boundaries."""

from contextvars import ContextVar
from dataclasses import dataclass
import math

file_count_request_id: ContextVar[str] = ContextVar("file_count_request_id", default="")


def redact_fields(value):
    """Copy log data and recursively remove reusable credential fields."""
    # 以下为安全注释COSEC：嵌套字典/列表中的凭据按字段名递归脱敏，禁止打印原始异常。
    if isinstance(value, dict):
        sensitive = ("token", "authorization", "cookie", "password", "secret", "key", "credential", "session")
        return {
            name: "[REDACTED]" if any(part in str(name).lower() for part in sensitive) else redact_fields(item)
            for name, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_fields(item) for item in value]
    return value


class FileCountError(Exception):
    """A safe error identifier; never includes operating-system exception text."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


MAX_RULE_BYTES = 1024 * 1024
MAX_COUNT_BODY_BYTES = 6 * MAX_RULE_BYTES + 65536


@dataclass(frozen=True)
class FileCountPolicy:
    """One saved build-ignore snapshot; local Skills remain included and separately counted."""

    paths: tuple[str, ...]
    ignore_revision: int

    def __post_init__(self):
        if type(self.ignore_revision) is not int or self.ignore_revision < 0:
            raise ValueError("invalid_ignore_revision")
        normalized = []
        total = 0
        for value in self.paths:
            if not isinstance(value, str) or len(value) > 4096:
                raise ValueError("invalid_ignore_path")
            total += len(value.encode("utf-8"))
            if total > MAX_RULE_BYTES:
                raise ValueError("ignore_rules_too_large")
            path = value
            while path.startswith("./"):
                path = path[2:]
            path = path.rstrip("/")
            # COSEC: literal relative paths only, never glob, parent references or shell filters.
            if (not path or path.startswith(("/", "#", "!"))
                    or any(ord(c) < 32 or ord(c) == 127 or c in "*?[]\\" for c in path)
                    or any(part in ("", ".", "..") for part in path.split("/"))):
                raise ValueError("invalid_ignore_path")
            normalized.append(path)
        object.__setattr__(self, "paths", tuple(normalized))

    def metadata(self) -> dict:
        return {"count_mode": "effective", "rule_source": "build_ignore",
                "ignore_revision": self.ignore_revision, "exclude_local_skills": False}


DEFAULT_TIMEOUT_SECONDS = 2.0
MAX_SCAN_TIMEOUT_SECONDS = 120.0


def validate_timeout_seconds(value: float) -> float:
    """A scan budget is finite and positive; booleans are not durations."""
    if type(value) not in (float, int) or not math.isfinite(value) or not 0 < value <= MAX_SCAN_TIMEOUT_SECONDS:
        raise FileCountError("invalid_timeout")
    return float(value)
