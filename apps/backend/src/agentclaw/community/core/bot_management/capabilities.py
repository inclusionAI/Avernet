"""Helpers for consuming template-factory capability snapshots.

AC template factory resolved snapshots may declare ``template_config.capabilities``.
When this key is present it is the only truth source for capability gates: missing
nodes default to false and legacy template_type fallbacks must not be mixed in.

Application-coding Bots are the exception to the opt-in rule. They natively
support BCN provider registration and service-Bot conversion because the
service-Bot runtime shape is the same workspace-hosting form they already use
(validated by the factory path that builds service Bots from AC snapshots). The
native set keeps that capability independent of a template snapshot so a Bot
created from the hand-written application-coding form can be converted too.
"""
from typing import Any, Dict, Optional


TEMPLATE_FACTORY_MARKER_KEYS = frozenset({
    "template_key",
    "template_uid",
    "template_version_id",
    "template_version",
})


def is_template_factory_config(template_config: Optional[Dict[str, Any]]) -> bool:
    return isinstance(template_config, dict) and any(
        key in template_config for key in TEMPLATE_FACTORY_MARKER_KEYS
    )


def has_declared_capabilities(template_config: Optional[Dict[str, Any]]) -> bool:
    return isinstance(template_config, dict) and "capabilities" in template_config


def _capabilities(template_config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(template_config, dict):
        return {}
    capabilities = template_config.get("capabilities")
    return capabilities if isinstance(capabilities, dict) else {}


def _bool_capability(
    capabilities: Dict[str, Any],
    flat_key: str,
    nested_key: str,
    nested_value_key: str,
) -> bool:
    flat_value = capabilities.get(flat_key)
    if isinstance(flat_value, bool):
        return flat_value

    nested_value = capabilities.get(nested_key)
    if isinstance(nested_value, bool):
        return nested_value
    if isinstance(nested_value, dict):
        return bool(nested_value.get(nested_value_key))

    return False


def can_join_bcn_as_provider(template_config: Optional[Dict[str, Any]]) -> bool:
    capabilities = _capabilities(template_config)
    return _bool_capability(
        capabilities,
        "enable_bcn_network",
        "bcn",
        "join_as_provider",
    )


def can_upgrade_to_service_bot(template_config: Optional[Dict[str, Any]]) -> bool:
    """Whether a snapshot explicitly opts into personal-to-service conversion.

    ``upgrade_service_bot`` is the template-factory capability the Bot workshop
    reads for the upgrade entry. Accept the nested ``upgrade_to_service.allowed``
    form as well so both capability vocabularies resolve to the same gate.
    """
    capabilities = _capabilities(template_config)
    return _bool_capability(
        capabilities,
        "upgrade_service_bot",
        "upgrade_to_service",
        "allowed",
    )


#: Legacy template types whose BCN provider registration is guaranteed without a
#: declared capabilities node — the ``bot_service`` legacy registration bucket.
LEGACY_BCN_CAPABLE_TEMPLATE_TYPES = frozenset({"personalCoding", "normalCC"})

#: Template types that natively support service-Bot creation and conversion.
#: Application Coding is the enterprise application-hosting form; its service
#: shape reuses the same workspace-hosting provisioning path.
NATIVE_SERVICE_BOT_TEMPLATE_TYPES = frozenset({"applicationCoding"})


def is_native_service_bot_template(declarative_type: Optional[str]) -> bool:
    return declarative_type in NATIVE_SERVICE_BOT_TEMPLATE_TYPES


def can_create_service_with_template(
    declarative_type: Optional[str],
    template_config: Optional[Dict[str, Any]],
) -> bool:
    """Whether a factory snapshot may create a service bot directly.

    Declared capabilities govern service creation eligibility. Without a
    capabilities node, legacy personalCoding / normalCC templates remain
    eligible. Application Coding templates are natively eligible (and the
    hand-written form takes the same path). This policy is separate from
    lifecycle BCN registration, which is attempted for every created Bot.
    """
    if is_native_service_bot_template(declarative_type):
        return True
    if has_declared_capabilities(template_config):
        return can_join_bcn_as_provider(template_config) or can_upgrade_to_service_bot(
            template_config
        )
    return declarative_type in LEGACY_BCN_CAPABLE_TEMPLATE_TYPES
