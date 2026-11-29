"""Profile-independent reader for the shared ``openapi_bot`` config block.

The public and enterprise config DTOs are different DI keys. Product delivery
reads this neutral DTO directly in Avernet rather than relying on a host alias.
Credential interpretation belongs to the delivery composition root, not here.
"""

from dataclasses import fields

from injector import Module, provider, singleton

from agentclaw.community.di.config import OpenApiBotConfig
from agentclaw.community.di.modules import config_module


class OpenApiBotConfigModule(Module):
    @singleton
    @provider
    def openapi_bot(self) -> OpenApiBotConfig:
        raw = config_module.read_user_config().get("openapi_bot", {})
        if not isinstance(raw, dict):
            raise ValueError("openapi_bot must be a mapping")
        defaults = OpenApiBotConfig()
        values = {}
        for field in fields(defaults):
            value = raw.get(field.name, getattr(defaults, field.name))
            if not isinstance(value, str):
                raise ValueError(f"openapi_bot.{field.name} must be a string")
            values[field.name] = value
        return OpenApiBotConfig(**values)
