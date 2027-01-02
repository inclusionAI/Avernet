"""Target path validation policy for harness ``update_file`` patch operations."""
from __future__ import annotations

import json
import posixpath
from typing import Iterable

from agentclaw.community.core.harness.models import PatchOperation


class PatchPathValidationError(ValueError):
    """Raised when a harness ``update_file`` operation specifies an unsafe path."""


_ALLOWED_ABSOLUTE_PREFIXES: tuple[str, ...] = (
    "/workspace/",
    "/identity/",
    "/aidesktop/",
    "/home/admin/.merge_nas/",
    "/home/admin/.openclaw/",
    "/home/admin/.claude/",
    "/home/admin/.claude_code/",
    "/home/admin/.aicoding/",
    "/home/admin/.hermes/",
    "/home/admin/.moltis/",
    "/home/admin/workspace/",
    "/root/.openclaw/",
    "/root/.claude/",
    "/root/.claude_code/",
    "/root/.aicoding/",
    "/root/.hermes/",
    "/root/.moltis/",
    "/root/workspace/",
)


def validate_update_file_target(target: str) -> str:
    """Validate target path for ``update_file`` operations.

    Rejects path traversal, null/control characters, backslashes, tilde
    expansion, and absolute paths outside managed sandbox workspace/skill
    roots. Allows clean relative workspace/skill paths and managed sandbox
    absolute paths.
    """
    if not isinstance(target, str) or not target.strip():
        raise PatchPathValidationError("Target path must be a non-empty string")

    if target != target.strip():
        raise PatchPathValidationError(
            f"Target path contains leading or trailing whitespace: {target!r}"
        )

    if any(ord(ch) < 32 or ord(ch) == 127 for ch in target):
        raise PatchPathValidationError("Target path contains control or null characters")

    if "\\" in target:
        raise PatchPathValidationError(
            f"Backslashes are not allowed in target path: {target!r}"
        )

    if target.startswith("~"):
        raise PatchPathValidationError(
            f"Tilde paths are not allowed in target path: {target!r}"
        )

    if target.startswith("//"):
        raise PatchPathValidationError(
            f"Invalid double-slash path prefix: {target!r}"
        )

    raw_segments = target.split("/")
    if any(seg == ".." for seg in raw_segments):
        raise PatchPathValidationError(
            f"Path traversal ('..') is not allowed in target path: {target!r}"
        )

    normalized = posixpath.normpath(target)
    if normalized in ("", ".", "/"):
        raise PatchPathValidationError(f"Invalid target path: {target!r}")

    if target.startswith("/"):
        if not any(
            normalized.startswith(prefix) and len(normalized) > len(prefix)
            for prefix in _ALLOWED_ABSOLUTE_PREFIXES
        ):
            raise PatchPathValidationError(
                f"Absolute target path is outside allowed workspace/skill roots: {target!r}"
            )
        return normalized

    first_seg = normalized.split("/", 1)[0]
    if ":" in first_seg or first_seg == "..":
        raise PatchPathValidationError(f"Invalid relative target path: {target!r}")
    return normalized


def validate_patch_operations(operations: Iterable[PatchOperation]) -> None:
    """Validate all operations in a patch list."""
    for op in operations:
        if op.op == "update_file":
            validate_update_file_target(op.target)


def validate_serialized_patch_content(content: str) -> None:
    """Validate serialized patch JSON content before persistence.

    Ensures any ``update_file`` operation carries a safe target path.
    """
    if not isinstance(content, str) or not content.strip():
        return
    try:
        ops_data = json.loads(content)
    except json.JSONDecodeError as e:
        raise PatchPathValidationError(f"Invalid patch content JSON: {e}") from e

    if not isinstance(ops_data, list):
        raise PatchPathValidationError("Patch content must be a JSON array of operations")

    for idx, op_data in enumerate(ops_data):
        if not isinstance(op_data, dict):
            raise PatchPathValidationError(
                f"Patch operation at index {idx} must be an object"
            )
        if op_data.get("op") == "update_file":
            validate_update_file_target(op_data.get("target", ""))
