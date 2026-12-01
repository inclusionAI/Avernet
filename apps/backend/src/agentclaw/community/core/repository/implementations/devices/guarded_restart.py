"""Device-binding storage operations used by guarded restart workflows."""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import Integer, cast, func, literal_column, or_, select

from agentclaw.community.core.devices.repository.models import EntityDeviceBinding
from agentclaw.community.core.repository.implementations.devices.guarded_lifecycle import (
    begin_guarded_transaction,
    load_device_props,
)
from agentclaw.community.core.service_bot.repository.models import BotPublishModel, PublishStatus
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.env_utils import get_current_env


def lock_arca_binding(
    db: Any, *, binding_id: int, sandbox_id: str, status: str, env: str,
) -> EntityDeviceBinding | None:
    """Lock and verify the identity of the ARCA binding in a guarded transaction."""
    binding = (
        db.query(EntityDeviceBinding)
        .filter_by(id=binding_id, env=env, device_provider="arca", status=status)
        .with_for_update()
        .one_or_none()
    )
    if binding is None or load_device_props(binding.device_props).get("sandbox_id") != sandbox_id:
        return None
    return binding


class GuardedDeviceRestartRepositoryMixin:
    """Uses the existing DeviceRepository session and binding environment."""

    def read_clock_seconds(self) -> float:
        with self._db.orm_session() as db:
            dialect = db.get_bind().dialect.name
            if dialect == "sqlite":
                seconds = cast(func.strftime("%s", "now"), Integer)
                milliseconds = cast(func.substr(func.strftime("%f", "now"), 4), Integer)
                clock = seconds + milliseconds / 1000.0
            elif dialect in {"mysql", "mariadb"}:
                clock = func.unix_timestamp(func.current_timestamp(literal_column("6")))
            else:
                raise RuntimeError(f"Unsupported device repository clock dialect: {dialect}")
            return float(db.execute(select(clock)).scalar_one())

    def compare_and_set_device_property(
        self, *, binding_id: int, device_id: str, device_provider: str, status: str,
        key: str, expected: Any, value: Any, identity_props: dict[str, Any] | None = None,
        entity_id: str | None = None,
    ) -> bool:
        with self._db.orm_session() as db:
            begin_guarded_transaction(db, purpose="Device property compare and set")
            binding = (
                db.query(EntityDeviceBinding)
                .filter(
                    EntityDeviceBinding.id == binding_id,
                    EntityDeviceBinding.device_id == device_id,
                    EntityDeviceBinding.device_provider == device_provider,
                    EntityDeviceBinding.status == status,
                    self._binding_env(),
                )
                .with_for_update()
                .one_or_none()
            )
            if binding is None or (entity_id is not None and entity_id != binding.entity_id):
                return False
            props = load_device_props(binding.device_props)
            if props.get(key) != expected or any(
                props.get(identity_key) != identity_value
                for identity_key, identity_value in (identity_props or {}).items()
            ):
                return False
            props[key] = value
            binding.device_props = json.dumps(props, ensure_ascii=False)
            return True

    def release_arca_binding_if_current(
        self, *, binding_id: int, sandbox_id: str, release_reason: str | None, released_by: str,
    ) -> bool:
        with self._db.orm_session() as db:
            begin_guarded_transaction(db, purpose="Guarded ARCA device release")
            binding = lock_arca_binding(
                db, binding_id=binding_id, sandbox_id=sandbox_id, status="ACTIVE", env=get_current_env(),
            )
            if binding is None:
                return False
            binding.status = "RELEASED"
            binding.release_reason = release_reason
            binding.released_by = released_by
            binding.released_at = func.now()
            binding.gmt_modified = func.now()
            return True

    def has_exclusive_active_device_binding(
        self, *, binding_id: int, env: str, device_id: str, sandbox_id: str,
    ) -> bool:
        raw_sandbox = re.sub(r"@[0-9]+$", "", sandbox_id)
        if not device_id or not raw_sandbox:
            return False
        locators = {device_id, raw_sandbox, sandbox_id}

        def matching_id(column):
            return or_(
                column.in_(locators),
                column.startswith(f"{raw_sandbox}@", autoescape=True),
            )

        with self._db.orm_session() as db:
            current = (
                db.query(EntityDeviceBinding.apply_reason)
                .filter_by(id=binding_id, env=env, device_id=device_id, status="ACTIVE")
                .one_or_none()
            )
            if current is None or str(current[0] or "").startswith("caller_instance:"):
                return False

            # Scope counts across tenants, because provider identifiers and
            # the binding table itself are not tenant-scoped.
            bots = (
                db.query(BotModel.binding_id)
                .filter(
                    BotModel.env == env,
                    BotModel.is_delete == 0,
                    or_(BotModel.binding_id == binding_id, matching_id(BotModel.device_id)),
                )
                .execution_options(skip_avernet_tenant_guard=True)
                .limit(2)
                .all()
            )
            if len(bots) != 1 or bots[0][0] != binding_id:
                return False

            aliases = db.query(
                EntityDeviceBinding.device_id, EntityDeviceBinding.device_props
            ).filter(
                EntityDeviceBinding.env == env,
                EntityDeviceBinding.id != binding_id,
                EntityDeviceBinding.status.not_in(("RELEASED", "STOPPED")),
                or_(
                    matching_id(EntityDeviceBinding.device_id),
                    EntityDeviceBinding.device_props.contains(raw_sandbox, autoescape=True),
                    EntityDeviceBinding.device_props.contains(device_id, autoescape=True),
                ),
            )
            for alias_id, raw_props in aliases.yield_per(50):
                props = load_device_props(raw_props)
                identifiers = (
                    alias_id, props.get("sandbox_id"), props.get("device_uuid"), props.get("bot_uuid"),
                )
                if any(
                    isinstance(identifier, str)
                    and (identifier in locators or re.sub(r"@[0-9]+$", "", identifier) == raw_sandbox)
                    for identifier in identifiers
                ):
                    return False

            # Published and verification bindings are recorded by stage in
            # publish metadata, and need not have their own ac_bots row.
            publishes = db.query(BotPublishModel.ext).filter(
                BotPublishModel.env == env,
                BotPublishModel.status.in_((
                    PublishStatus.VALIDATE_PUB, PublishStatus.VALIDATING,
                    PublishStatus.ONLINE_PUB, PublishStatus.SUCCESS,
                )),
                BotPublishModel.ext.contains(str(binding_id), autoescape=True),
            )
            for (ext,) in publishes.yield_per(50):
                bindings = load_device_props(ext).get("binding")
                if isinstance(bindings, dict) and any(
                    str(bindings.get(stage)) == str(binding_id) for stage in ("online", "verify")
                ):
                    return False
            return True
