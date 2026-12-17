"""Real Bot and principal fixtures for Backend RSI routes."""

import time

import jwt
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.utils.avernet_tenant import (
    DEFAULT_AVERNET_TENANT,
    avernet_tenant_scope,
)
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)

BOT = "rsi-control-fixture-bot"
OWNER = "rsi-control-fixture-owner"
ENTITY = "rsi-control-fixture-entity"
KEY = "rsi-control-fixture-signing-key-for-tests-only"


class _Secret:
    secret_user = "test"
    secret_value = KEY


class _Resolver:
    def get_secret(self, _name):
        return _Secret()


def headers(user_id=OWNER):
    now = int(time.time())
    return {
        "X-Avernet-Principal": jwt.encode(
            {
                "iss": "gateway",
                "aud": "backend",
                "iat": now,
                "exp": now + 3600,
                "principals": [
                    {
                        "type": "user",
                        "subject": {"id": user_id, "username": "owner@example.test"},
                    }
                ],
            },
            KEY,
            algorithm="HS256",
        ),
        "If-Match": '"fixture-etag"',
        "Idempotency-Key": "fixture-submit-key",
    }


def seed_control(world):
    init_principal_verifier_config(_Resolver(), "fixture-key", strict=False)
    with avernet_tenant_scope(DEFAULT_AVERNET_TENANT):
        world.get(BotRepository).insert(
            {
                "bot_id": BOT,
                "bot_name": "RSI control fixture",
                "owner_id": OWNER,
                "owner_name": "fixture owner",
                "entity_id": ENTITY,
                "entity_type": "staff",
                "creator_id": OWNER,
                "status": "ACTIVE",
                "active_engine": "openclaw",
                "bot_type": "personal",
            }
        )


def delegated_policy(image, digest):
    from agentclaw.community.core.evolution_bindings.delegation import Delegation

    return Delegation(
        strategy="clawevolve/bot-evolution@2.1.1",
        evaluator="clawevolve/native-bench@1.0.0",
        profile="clawevolve-delegate@1",
        engine="openclaw",
        genes=("persona/SOUL.md",),
        max_seconds=10800,
        image=image,
        space="42",
        callback_sha256=digest,
        enabled=True,
        legacy_executor="clawevolve",
    )
