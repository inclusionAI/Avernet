"""Avernet-owned Product Bot delivery assembly for every deployment profile.

Named-credential hosts use the existing public SecretResolver contract. No
enterprise config types, SDKs or task-runner adapters are imported here.
"""

from collections.abc import Callable

from injector import Injector, Module, inject, provider, singleton

from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    L1OpenApiBotDelivery,
    OpenApiBotDeliveryPort,
    OpenApiBotError,
)
from agentclaw.community.di.config import OpenApiBotConfig
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.secret_resolver import SecretResolver
from agentclaw.community.utils.env_utils import get_current_env

logger = get_logger()


class ProductBotDeliveryModule(Module):
    def __init__(self, *, use_secret_names: bool) -> None:
        self._use_secret_names = use_secret_names

    @singleton
    @provider
    @inject
    def openapi_bot_delivery(
        self, cfg: OpenApiBotConfig, injector: Injector
    ) -> OpenApiBotDeliveryPort:
        env = get_current_env()
        if env == "prod":
            api_key = cfg.api_key_secret_prod
        else:
            api_key = cfg.api_key_secret
        # Named-credential hosts already select base_url through config overlays.
        # Keep the community's explicit pre host selection unchanged.
        base_url = cfg.base_url
        if env == "pre":
            base_url = cfg.base_url_pre or (
                cfg.base_url if self._use_secret_names else ""
            )
        if not base_url.strip() or not api_key.strip():
            logger.info(
                "CONTEXT_COLLAB， runtime.delivery.unavailable env=%s base_url_configured=%s credential_configured=%s",
                env,
                bool(base_url.strip()),
                bool(api_key.strip()),
            )
            return None  # type: ignore[return-value] optional capability, fail closed
        credential: str | Callable[[], str] = api_key
        if self._use_secret_names:
            resolver = injector.get(SecretResolver)

            def resolve_credential() -> str:
                try:
                    secret = resolver.get_secret(api_key)
                    value = getattr(secret, "secret_value", None)
                except Exception as exc:
                    logger.info(
                        "CONTEXT_COLLAB， runtime.delivery.credential_failed error_type=%s",
                        type(exc).__name__,
                    )
                    raise OpenApiBotError(
                        "BaaS Open-API credential resolution failed"
                    ) from None
                if not isinstance(value, str) or not value.strip():
                    logger.info(
                        "CONTEXT_COLLAB， runtime.delivery.credential_unavailable"
                    )
                    raise OpenApiBotError("BaaS Open-API credential is unavailable")
                return value

            credential = resolve_credential

        delivery = L1OpenApiBotDelivery(base_url=base_url, api_key=credential)
        logger.info(
            "CONTEXT_COLLAB， runtime.delivery.configured env=%s credential_source=%s",
            env,
            "secret_resolver" if self._use_secret_names else "literal",
        )
        return delivery
