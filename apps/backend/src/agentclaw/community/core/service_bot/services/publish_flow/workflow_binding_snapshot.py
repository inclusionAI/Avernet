"""Freeze workflow binding targets from the Bot draft for a publication.

This snapshot is a proposed release mapping, not admission authority. ClawWeb
checks the current grant revision and the actual BaaS online attempt before
applying it. No additional database table is needed.
"""
from __future__ import annotations

import re


WORKFLOW_BINDING_TARGETS = "workflowBindingTargets"
_MAX_SQL_ID = 9223372036854775807
_ID = re.compile(r"[1-9][0-9]{0,18}\Z")
_FIELDS = {"permissionId", "workflowId", "expectedRevision", "primaryReleaseId", "targetReleaseId"}


def _decimal_id(value: object) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value)) and int(value) <= _MAX_SQL_ID


def snapshot_workflow_binding_targets(ext: object) -> dict[str, dict[str, str]] | None:
    """Return a detached, validated copy without converting SQL IDs to numbers."""
    if not isinstance(ext, dict) or WORKFLOW_BINDING_TARGETS not in ext:
        return None
    targets = ext[WORKFLOW_BINDING_TARGETS]
    if not isinstance(targets, dict) or len(targets) > 256:
        raise ValueError("Invalid workflow binding draft targets")
    frozen: dict[str, dict[str, str]] = {}
    for permission_id, value in targets.items():
        if (
            not _decimal_id(permission_id)
            or not isinstance(value, dict)
            or set(value) != _FIELDS
            or value["permissionId"] != permission_id
            or not all(_decimal_id(value[key]) for key in _FIELDS - {"workflowId"})
            or not isinstance(value["workflowId"], str)
            or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", value["workflowId"])
            or value["primaryReleaseId"] == value["targetReleaseId"]
        ):
            raise ValueError("Invalid workflow binding draft target")
        frozen[permission_id] = dict(value)
    return frozen
