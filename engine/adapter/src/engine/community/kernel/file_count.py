"""Stable transport-neutral file count failures shared across boundaries."""

from contextvars import ContextVar

MAX_IGNORE_RULE_BYTES = 1024 * 1024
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


def normalize_ignore_path(path: str) -> str:
    """Validate and normalize one literal relative build-ignore rule path."""
    # COSEC: rules are literal relative paths, never glob, rsync filter or escape syntax.
    if not isinstance(path, str) or len(path) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise FileCountError("invalid_ignore_path")
    while path.startswith("./"):
        path = path[2:]
    path = path.rstrip("/")
    if (
        not path
        or path.startswith(("/", "#", "!"))
        or any(c in path for c in "*?[]\\")
        or any(part in ("", ".", "..") for part in path.split("/"))
    ):
        raise FileCountError("invalid_ignore_path")
    return path


def normalize_ignore_paths(paths) -> tuple[str, ...]:
    """Validate, deduplicate and enforce total byte cap for build-ignore paths."""
    if not isinstance(paths, (list, tuple)):
        raise FileCountError("invalid_ignore_path")
    normalized = tuple(dict.fromkeys(normalize_ignore_path(item) for item in paths))
    if sum(len(item.encode("utf-8")) + 1 for item in normalized) > MAX_IGNORE_RULE_BYTES:
        raise FileCountError("invalid_ignore_path")
    return normalized
