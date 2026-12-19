"""HTTP-client concern — neutral binding (real httpx, all real deployments).

Scoped HTTP transport (``baas`` / ``bcn`` / ``general`` / ``masa_agent_eval``).
Every qualifier binds the real ``HttpxClient`` (the neutral shared impl at
``plugins/http_client.py``) with base_urls read from the neutral config — one
host per upstream, already selected by the deployment overlay SOFAPy merged.

This module carries no profile-specific dependency, so corp and community share
it verbatim — it is installed in the profile-independent base list. Only the
``test`` and ``corp_test`` columns install ``TestHttpClientModule`` after it to
override these keys with no-network ``LocalHttpClient`` doubles. ``singlebox``
deliberately consumes these real HTTP clients to reach its local services.
"""
from __future__ import annotations

from typing import Annotated

from injector import Module, inject, provider, singleton

from agentclaw.community.di import config as cfg
from agentclaw.community.di.accs_registry_config import AccsRegistryConfig
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.http_client import (
    QUALIFIER_ACCS_REGISTRY,
    QUALIFIER_BAAS,
    QUALIFIER_BCN,
    QUALIFIER_CLAWWEB,
    QUALIFIER_GENERAL,
    QUALIFIER_MASA_AGENT_EVAL,
    HttpClient,
)
from agentclaw.community.plugins.http_client import HttpxClient

logger = get_logger()


def _log_binding(qualifier: str, base_url: str, policy: cfg.HttpClientPoolPolicy) -> None:
    """Record one binding's *resolved* transport policy at boot.

    This is the only place a deployment can see what an override actually
    resolved to, so it doubles as the check for a mistyped ``overrides`` key
    (which is inert by design) and as confirmation that an ``http2`` flip took
    effect in a pre environment.
    """
    logger.info(
        "HttpClient[%s]: HttpxClient(base_url=%s, max_connections=%d, "
        "max_keepalive=%d, keepalive_expiry=%s, http2=%s)",
        qualifier,
        base_url or "''",
        policy.max_connections,
        policy.max_keepalive_connections,
        policy.keepalive_expiry,
        policy.http2,
    )


def _client(base_url: str, policy: cfg.HttpClientPoolPolicy) -> HttpxClient:
    """Build one pooled client from a resolved policy."""
    return HttpxClient(
        base_url=base_url,
        max_connections=policy.max_connections,
        max_keepalive_connections=policy.max_keepalive_connections,
        keepalive_expiry=policy.keepalive_expiry,
        http2=policy.http2,
    )


class HttpClientModule(Module):
    """Real httpx clients scoped per upstream base_url (corp + community).

    Each binding resolves its own transport policy from
    ``HttpClientPoolConfig`` — shared defaults unless an override names that
    qualifier — so the four upstreams can be tuned independently. Every provider
    passes its *own* ``QUALIFIER_*`` constant, the same one its return type is
    annotated with, so an override key cannot drift from the injector key.
    """

    @singleton
    @provider
    @inject
    def baas_http_client(
        self, baas: cfg.BaasConfig, pool: cfg.HttpClientPoolConfig
    ) -> Annotated[HttpClient, QUALIFIER_BAAS]:
        api_base = baas.api_base_url
        policy = pool.for_qualifier(QUALIFIER_BAAS)
        _log_binding(QUALIFIER_BAAS, api_base, policy)
        return _client(api_base, policy)

    @singleton
    @provider
    @inject
    def bcn_http_client(
        self, bcn: cfg.BcnConfig, pool: cfg.HttpClientPoolConfig
    ) -> Annotated[HttpClient, QUALIFIER_BCN]:
        # BCN hosts are per-deployment; the overlay pairs this host with the
        # provider token that host accepts, so both come from the same block.
        base_url = bcn.base_url
        policy = pool.for_qualifier(QUALIFIER_BCN)
        _log_binding(QUALIFIER_BCN, base_url, policy)
        return _client(base_url, policy)

    @singleton
    @provider
    @inject
    def accs_registry_http_client(
        self, accs_registry: AccsRegistryConfig, pool: cfg.HttpClientPoolConfig
    ) -> Annotated[HttpClient, QUALIFIER_ACCS_REGISTRY]:
        """accs 协作平面 S2S 通道。空 base_url（devbox/未接入部署）绑一个
        空地址 client —— AccsBotRegistryService 层按 is_configured 跳过，
        不会真正发请求。"""
        base_url = accs_registry.base_url
        policy = pool.for_qualifier(QUALIFIER_ACCS_REGISTRY)
        _log_binding(QUALIFIER_ACCS_REGISTRY, base_url, policy)
        return _client(base_url, policy)

    @singleton
    @provider
    @inject
    def general_http_client(
        self, pool: cfg.HttpClientPoolConfig
    ) -> Annotated[HttpClient, QUALIFIER_GENERAL]:
        """``base_url=""`` — callers pass full absolute URLs.

        This binding's pool spans every host its callers address (the agentclaw
        proxy, LLM endpoints, container IPs), and ``max_connections`` is a
        pool-wide budget rather than per-origin — so it is the binding most
        likely to want an override.
        """
        policy = pool.for_qualifier(QUALIFIER_GENERAL)
        _log_binding(QUALIFIER_GENERAL, "", policy)
        return _client("", policy)

    @singleton
    @provider
    @inject
    def masa_agent_eval_http_client(
        self, config: cfg.MasaAgentEvalConfig, pool: cfg.HttpClientPoolConfig
    ) -> Annotated[HttpClient, QUALIFIER_MASA_AGENT_EVAL]:
        """MasaAgentEval API client — host from the deployment overlay."""
        base_url = config.base_url
        policy = pool.for_qualifier(QUALIFIER_MASA_AGENT_EVAL)
        _log_binding(QUALIFIER_MASA_AGENT_EVAL, base_url, policy)
        return _client(base_url, policy)

    @singleton
    @provider
    @inject
    def clawweb_http_client(
        self, clawweb: cfg.ClawwebConfig, pool: cfg.HttpClientPoolConfig
    ) -> Annotated[HttpClient, QUALIFIER_CLAWWEB]:
        """Clawweb client — the ``task_nav`` clone target. Host (prod / pre /
        the simulator's clawweb service) is one canonical value per deployment,
        selected by the overlay the same way every other binding's is; the
        ``task_nav`` clone Port POSTs the relative clone path against it."""
        base_url = clawweb.base_url
        policy = pool.for_qualifier(QUALIFIER_CLAWWEB)
        _log_binding(QUALIFIER_CLAWWEB, base_url, policy)
        return _client(base_url, policy)
