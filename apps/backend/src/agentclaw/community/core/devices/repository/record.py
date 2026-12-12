"""Device Binding Record — 设备绑定记录数据类.

对应数据库表 ac_entity_device_binding 的一条记录。
从 plugins/device_repository.py 移入 core/ 层，因为它是业务数据模型。
"""

from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Any


_CAPABILITY_RELEASE_PREFIX = "_local_skill_retirements:"
PASSPORT_RECOVERY_PROPERTY = "passport_recovery"


def capability_release_property(*, bot_id: str, entity_id: str, tenant: str) -> str:
    return f"{_CAPABILITY_RELEASE_PREFIX}{len(tenant)}:{tenant}:{len(entity_id)}:{entity_id}:{bot_id}"


def public_device_props(props: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value for key, value in props.items()
        if key != PASSPORT_RECOVERY_PROPERTY and not key.startswith(_CAPABILITY_RELEASE_PREFIX)
    }


def preserve_passport_recovery(
    existing: dict[str, Any], changes: dict[str, Any],
) -> dict[str, Any]:
    """Only the compare-and-set repository path may change Passport recovery."""
    updated = {key: value for key, value in changes.items() if key != PASSPORT_RECOVERY_PROPERTY}
    if PASSPORT_RECOVERY_PROPERTY in existing:
        updated[PASSPORT_RECOVERY_PROPERTY] = existing[PASSPORT_RECOVERY_PROPERTY]
    return updated


@dataclass
class DeviceBindingRecord:
    """设备绑定记录数据类.

    对应数据库表 ac_entity_device_binding 的一条记录。
    """

    id: int
    entity_id: str
    entity_type: str
    device_id: str
    device_provider: str
    env: str
    device_props: dict[str, Any]
    status: str
    apply_reason: str | None
    applied_by: str
    release_reason: str | None
    released_by: str | None
    released_at: datetime | None
    last_alive_at: datetime | None
    gmt_create: datetime | None
    gmt_modified: datetime | None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dict — compatible with Pydantic model_dump()."""
        result = asdict(self)
        result["device_props"] = public_device_props(self.device_props)
        # Convert datetime objects to ISO format strings for JSON serialization
        for key in ("released_at", "last_alive_at", "gmt_create", "gmt_modified"):
            val = result.get(key)
            if val is not None and hasattr(val, "isoformat"):
                result[key] = val.isoformat()
        return result


@dataclass(frozen=True, slots=True)
class DataInitTriggerClaim:
    """One fenced Pool data-init dispatch lease."""

    claim_token: str
    resume_stale_in_progress: bool


@dataclass(frozen=True, slots=True)
class DataInitExecutionClaim:
    """Immutable identity used to fence one Pool data-init worker's writes."""

    binding_id: int
    device_id: str
    startup_identity: str
    claim_token: str
