"""Shared SQL predicates for the per-Caller container TTL exclusion.

Caller containers are recorded in ``ac_entity_device_binding`` with
``apply_reason=caller_instance:<bot_id>`` (see
``expert_chat_instance_service``).  They are deliberately outside the ARCA TTL
renewal universe so an idle container keeps its own TTL instead of being
renewed forever.

The binding's ``device_id`` stores the BaaS ``bot_uuid`` (``BOT-<hex>``), not
a ``baas_device.device_uuid`` (``DEVICE-<hex>``): the two identifier spaces
never overlap.  Resolving the matching ``baas_device`` row therefore has to go
through the published bot-device relation::

    ac_entity_device_binding.device_id == baas_bot.bot_uuid
        -> baas_bot.id == baas_bot_device_rel.bot_id
        -> baas_bot_device_rel.device_uuid == baas_device.device_uuid

Both renewal engines share these predicates so their exclusion semantics stay
identical.
"""

from __future__ import annotations

from sqlalchemy import and_, exists, or_

CALLER_INSTANCE_APPLY_REASON_PREFIX = "caller_instance:"


def binding_allowed():
    """SQL predicate: the binding row is not a Caller container binding."""
    from .device_binding._orm_model import DeviceBindingModel

    return or_(
        DeviceBindingModel.apply_reason.is_(None),
        ~DeviceBindingModel.apply_reason.like(
            f"{CALLER_INSTANCE_APPLY_REASON_PREFIX}%"
        ),
    )


def device_exists():
    """SQL predicate: the outer ``baas_device`` row backs a Caller container.

    Correlates on ``DeviceModel.device_uuid`` and resolves the real device
    through ``baas_bot`` / ``baas_bot_device_rel`` as described in the module
    docstring.  A plain ``device_id == device_uuid`` comparison is wrong: the
    Caller binding stores a ``BOT-...`` bot uuid while ``baas_device`` rows
    carry ``DEVICE-...`` uuids.
    """
    # Imported lazily: at module import time the repository packages are still
    # initialising (device_binding.__init__ imports its ORM repository, which
    # imports this module).  The models are fully loaded by the first query.
    from .bot._orm_model import BotModel
    from .bot_device_rel._orm_model import BotDeviceRelModel
    from .device._orm_model import DeviceModel
    from .device_binding._orm_model import DeviceBindingModel

    return exists().where(
        and_(
            DeviceBindingModel.apply_reason.like(
                f"{CALLER_INSTANCE_APPLY_REASON_PREFIX}%"
            ),
            DeviceBindingModel.env == DeviceModel.env,
            BotModel.bot_uuid == DeviceBindingModel.device_id,
            BotModel.tenant == DeviceModel.tenant,
            BotModel.env == DeviceModel.env,
            BotModel.is_deleted == 0,
            BotDeviceRelModel.bot_id == BotModel.id,
            BotDeviceRelModel.tenant == DeviceModel.tenant,
            BotDeviceRelModel.env == DeviceModel.env,
            BotDeviceRelModel.is_deleted == 0,
            BotDeviceRelModel.device_uuid == DeviceModel.device_uuid,
        )
    )


def exclusion_for(source_table: str):
    """Return the Caller exclusion predicate for a renewal source table."""
    if source_table == "baas_device":
        return ~device_exists()
    return binding_allowed()
