"""Device Binding Record — 设备绑定记录数据类.

对应数据库表 ac_entity_device_binding 的一条记录。
从 plugins/device_repository.py 移入 core/ 层，因为它是业务数据模型。
"""

from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Any

from agentclaw.community.plugin_api.eval_env import DYNAMIC_ENV_TAG_KEY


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

    def eval_tag_for_legacy_lookup(self, *, bot_id: str) -> str | None:
        """按标签选择评测 binding 时，返回该记录可被选中的标签；不可选返回 None。

        只允许标准分区的主环境和旧标签参与按标签选择：bot_id 不匹配，
        或 ``default``/``eval`` 分区下不是主环境（``*-main``）的自定义环境，
        均不可只凭标签选中。
        """
        props = self.device_props or {}
        if props.get("bot_id", bot_id) != bot_id:
            return None
        tag = props.get(DYNAMIC_ENV_TAG_KEY)
        if tag in ("default", "eval"):
            # 历史主环境 binding 没有 env_name，默认视为该分区的主环境。
            main = f"{tag}-main"
            if props.get("env_name", main) != main:
                return None
        return tag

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
