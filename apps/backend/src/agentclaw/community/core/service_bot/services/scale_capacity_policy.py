"""Fail-closed allowlist and CPU capacity policy for service-Bot scaling."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import re
import time
from typing import Any, Literal

from agentclaw.community.core.repository.protocols.identity import (
    UserListRepositoryProtocol,
)
from agentclaw.community.core.service_bot.errors import (
    ServiceBotScaleCapacityExceededError,
    ServiceBotScaleNotAllowedError,
)
from agentclaw.community.core.user_list.rules import format_bot_subject_entity_id
from agentclaw.community.core.user_list.server_managed import (
    SERVICE_BOT_SCALE_USER_LIST_TYPE,
)
from agentclaw.community.log import get_logger

logger = get_logger()

DEFAULT_SERVICE_BOT_INSTANCE_CPU = 2
_CPU_TOKEN_PATTERN = re.compile(r"^([0-9]+)[cC]?$")
_SCALE_BOT_TYPES = ("service", "all")


@dataclass(frozen=True)
class ScaleCapacityDecision:
    """Immutable allowlist and CPU-capacity evaluation outcome."""

    whitelist_entity_id: str
    matched_bot_type: str
    target_count: int
    per_instance_cpu: int
    cpu_source: Literal["bot_config", "default"]
    required_cpu: int
    capacity_cpu: int


def parse_positive_cpu(raw: Any) -> int | None:
    """Parse a positive integer CPU value from int, numeric string, or ``Nc``/``NC``."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 1 else None
    if isinstance(raw, str):
        match = _CPU_TOKEN_PATTERN.fullmatch(raw.strip())
        if not match:
            return None
        parsed = int(match.group(1))
        return parsed if parsed >= 1 else None
    return None


def resolve_per_instance_cpu(
    bot: Mapping[str, Any],
) -> tuple[int, Literal["bot_config", "default"]]:
    """Resolve per-instance CPU cores for a service Bot (fail-closed on invalid values)."""
    ext = bot.get("ext")
    if isinstance(ext, str):
        stripped = ext.strip()
        if not stripped:
            ext = {}
        else:
            try:
                ext = json.loads(stripped)
            except (json.JSONDecodeError, TypeError) as exc:
                raise ServiceBotScaleNotAllowedError(
                    "Invalid service bot extension configuration",
                    reason="invalid_bot_cpu",
                ) from exc
    if ext is None:
        ext = {}
    if not isinstance(ext, Mapping):
        raise ServiceBotScaleNotAllowedError(
            "Invalid service bot extension configuration",
            reason="invalid_bot_cpu",
        )

    sbc = ext.get("service_bot_config")
    if sbc is None:
        return DEFAULT_SERVICE_BOT_INSTANCE_CPU, "default"
    if not isinstance(sbc, Mapping):
        raise ServiceBotScaleNotAllowedError(
            "Invalid service_bot_config",
            reason="invalid_bot_cpu",
        )
    if "cpu" not in sbc or sbc["cpu"] is None:
        return DEFAULT_SERVICE_BOT_INSTANCE_CPU, "default"

    parsed = parse_positive_cpu(sbc["cpu"])
    if parsed is None:
        raise ServiceBotScaleNotAllowedError(
            "Invalid service bot CPU configuration",
            reason="invalid_bot_cpu",
        )
    return parsed, "bot_config"


def parse_business_ext_capacity(raw_business_ext: str | None) -> int:
    """Strictly parse ``business_ext`` JSON object and return positive ``capacity``."""
    if not isinstance(raw_business_ext, str) or not raw_business_ext.strip():
        raise ServiceBotScaleNotAllowedError(
            "Scale allowlist business_ext is missing",
            reason="invalid_business_ext",
        )
    try:
        payload = json.loads(raw_business_ext)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ServiceBotScaleNotAllowedError(
            "Scale allowlist business_ext is invalid JSON",
            reason="invalid_business_ext",
        ) from exc
    if not isinstance(payload, dict):
        raise ServiceBotScaleNotAllowedError(
            "Scale allowlist business_ext must be a JSON object",
            reason="invalid_business_ext",
        )
    if "capacity" not in payload:
        raise ServiceBotScaleNotAllowedError(
            "Scale allowlist capacity is missing",
            reason="invalid_capacity",
        )
    capacity = parse_positive_cpu(payload.get("capacity"))
    if capacity is None:
        raise ServiceBotScaleNotAllowedError(
            "Scale allowlist capacity must be a positive CPU value",
            reason="invalid_capacity",
        )
    return capacity


class ScaleCapacityPolicy:
    """Enforce bot-scoped allowlist membership and total CPU capacity bounds."""

    def __init__(self, user_list_repo: UserListRepositoryProtocol) -> None:
        self._user_list_repo = user_list_repo

    def evaluate(
        self,
        *,
        bot: Mapping[str, Any],
        target_count: int,
        env: str,
    ) -> ScaleCapacityDecision:
        """Evaluate whether *bot* may scale to *target_count* in *env*."""
        started = time.monotonic()
        bot_id = str(bot.get("bot_id") or "")
        entity_id = str(bot.get("entity_id") or "")
        whitelist_entity_id: str | None = None
        matched = False
        matched_bot_type: str | None = None
        per_instance_cpu: int | None = None
        cpu_source: str | None = None
        required_cpu: int | None = None
        capacity_cpu: int | None = None
        allowed = False
        reason = "not_allowed"

        def _log_decision(error_type: str | None = None) -> None:
            elapsed_ms = round((time.monotonic() - started) * 1000, 3)
            logger.info(
                "service_bot.scale_capacity.decision bot_id=%s entity_id=%s "
                "whitelist_entity_id=%s user_list_type=%s env=%s matched=%s "
                "matched_bot_type=%s target_count=%s per_instance_cpu=%s "
                "cpu_source=%s required_cpu=%s capacity_cpu=%s allowed=%s "
                "reason=%s error_type=%s elapsed_ms=%.3f",
                bot_id,
                entity_id,
                whitelist_entity_id,
                SERVICE_BOT_SCALE_USER_LIST_TYPE,
                env,
                matched,
                matched_bot_type,
                target_count,
                per_instance_cpu,
                cpu_source,
                required_cpu,
                capacity_cpu,
                allowed,
                reason,
                error_type,
                elapsed_ms,
            )

        if isinstance(target_count, bool) or not isinstance(target_count, int) or target_count < 1:
            reason = "invalid_target_count"
            _log_decision()
            raise ServiceBotScaleNotAllowedError(
                "Target scale count must be a positive integer",
                reason=reason,
            )

        try:
            whitelist_entity_id = format_bot_subject_entity_id(bot_id, entity_id)
        except ValueError:
            reason = "invalid_bot_identity"
            _log_decision()
            raise ServiceBotScaleNotAllowedError(
                "Bot identity is missing for scale allowlist check",
                reason=reason,
            ) from None

        try:
            entry = self._user_list_repo.get_entry(
                entity_id=whitelist_entity_id,
                user_list_type=SERVICE_BOT_SCALE_USER_LIST_TYPE,
                env=env,
                subject_type="bot",
                bot_types=_SCALE_BOT_TYPES,
            )
        except Exception as exc:
            reason = "whitelist_query_error"
            _log_decision(error_type=type(exc).__name__)
            raise ServiceBotScaleNotAllowedError(
                "Scale allowlist lookup failed",
                reason=reason,
            ) from None

        if entry is None:
            reason = "not_in_whitelist"
            _log_decision()
            raise ServiceBotScaleNotAllowedError(
                "Service bot is not in scale allowlist",
                reason=reason,
            )

        matched = True
        matched_bot_type = entry.bot_type

        try:
            capacity_cpu = parse_business_ext_capacity(entry.business_ext)
            per_instance_cpu, cpu_source = resolve_per_instance_cpu(bot)
        except ServiceBotScaleNotAllowedError as exc:
            reason = exc.reason
            _log_decision(error_type=type(exc).__name__)
            raise

        required_cpu = target_count * per_instance_cpu
        if required_cpu > capacity_cpu:
            reason = "capacity_exceeded"
            _log_decision(error_type="ServiceBotScaleCapacityExceededError")
            raise ServiceBotScaleCapacityExceededError(
                "Requested scale count exceeds configured CPU capacity",
                reason=reason,
            )

        allowed = True
        reason = "allowed"
        _log_decision()
        return ScaleCapacityDecision(
            whitelist_entity_id=whitelist_entity_id,
            matched_bot_type=matched_bot_type,
            target_count=target_count,
            per_instance_cpu=per_instance_cpu,
            cpu_source=cpu_source,
            required_cpu=required_cpu,
            capacity_cpu=capacity_cpu,
        )


__all__ = [
    "DEFAULT_SERVICE_BOT_INSTANCE_CPU",
    "ScaleCapacityDecision",
    "ScaleCapacityPolicy",
    "parse_business_ext_capacity",
    "parse_positive_cpu",
    "resolve_per_instance_cpu",
]
