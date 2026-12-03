"""Device-binding storage operations used by guarded restart workflows."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import func, select

from agentclaw.community.core.devices.repository.models import EntityDeviceBinding
from agentclaw.community.core.repository.implementations.devices.guarded_lifecycle import (
    begin_guarded_transaction,
    load_device_props,
)


class GuardedDeviceRestartRepositoryMixin:
    """Uses the existing DeviceRepository session and binding environment."""

    def read_clock_seconds(self) -> float:
        with self._db.orm_session() as db:
            dialect = db.get_bind().dialect.name
            if dialect == "sqlite":
                clock = (func.julianday("now") - 2440587.5) * 86400.0
            elif dialect in {"mysql", "mariadb"}:
                clock = func.unix_timestamp(func.current_timestamp(6))
            elif dialect == "postgresql":
                clock = func.extract("epoch", func.clock_timestamp())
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
                db.rollback()
                return False
            props = load_device_props(binding.device_props)
            if props.get(key) != expected or any(
                props.get(identity_key) != identity_value
                for identity_key, identity_value in (identity_props or {}).items()
            ):
                db.rollback()
                return False
            props[key] = value
            binding.device_props = json.dumps(props, ensure_ascii=False)
            binding.gmt_modified = func.now()
            return True
