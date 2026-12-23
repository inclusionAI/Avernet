"""Runtime policy for dormant-bot scheduled scans.

The policy is stored in ``ac_common_config`` so pre/prod can be controlled
without code changes:

``business_code=bot_dormant, param_code=scan_policy, env=<current_env>``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from injector import inject

from agentclaw.community.core.bot_dormant.datetime_utils import parse_dt
from agentclaw.community.core.common_config import CommonConfigService
from agentclaw.community.log import get_logger
from agentclaw.community.utils.env_utils import get_current_env


logger = get_logger()

BUSINESS_CODE = "bot_dormant"
PARAM_CODE = "scan_policy"
DEFAULT_INACTIVE_THRESHOLD_DAYS = 7
DEFAULT_RECYCLE_GRACE_DAYS = 3
DEFAULT_ALIVE_CHECK_CONCURRENCY = 8
MIN_ALIVE_CHECK_CONCURRENCY = 1
MAX_ALIVE_CHECK_CONCURRENCY = 32
PUSH_SCOPE_ALLOWLIST = "allowlist"
PUSH_SCOPE_ALL = "all"

_TRUE_STRINGS = frozenset({"1", "true", "yes", "y", "on"})
_FALSE_STRINGS = frozenset({"0", "false", "no", "n", "off"})


def positive_int_or_default(value: Any, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    if not isinstance(value, (int, float, str)):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if parsed < 1:
        return default
    return parsed


def parse_alive_check_concurrency(value: Any, *, env: str = "") -> int:
    """Parse bounded ``alive_check_concurrency`` (default 8, range 1..32).

    Missing/``None`` returns the default silently. Booleans, non-integers, and
    values ``< 1`` log a warning and fall back to the default. Values ``> 32``
    log a warning and clamp to 32.
    """
    if value is None:
        return DEFAULT_ALIVE_CHECK_CONCURRENCY
    if isinstance(value, bool):
        logger.warning(
            "[dormant.scan_policy] invalid alive_check_concurrency env=%s value=%r; "
            "using default=%d",
            env,
            value,
            DEFAULT_ALIVE_CHECK_CONCURRENCY,
        )
        return DEFAULT_ALIVE_CHECK_CONCURRENCY
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = int(value.strip())
        except ValueError:
            logger.warning(
                "[dormant.scan_policy] invalid alive_check_concurrency env=%s value=%r; "
                "using default=%d",
                env,
                value,
                DEFAULT_ALIVE_CHECK_CONCURRENCY,
            )
            return DEFAULT_ALIVE_CHECK_CONCURRENCY
    else:
        logger.warning(
            "[dormant.scan_policy] invalid alive_check_concurrency env=%s value=%r; "
            "using default=%d",
            env,
            value,
            DEFAULT_ALIVE_CHECK_CONCURRENCY,
        )
        return DEFAULT_ALIVE_CHECK_CONCURRENCY

    if parsed < MIN_ALIVE_CHECK_CONCURRENCY:
        logger.warning(
            "[dormant.scan_policy] alive_check_concurrency below min (%d) env=%s value=%r; "
            "using default=%d",
            MIN_ALIVE_CHECK_CONCURRENCY,
            env,
            value,
            DEFAULT_ALIVE_CHECK_CONCURRENCY,
        )
        return DEFAULT_ALIVE_CHECK_CONCURRENCY
    if parsed > MAX_ALIVE_CHECK_CONCURRENCY:
        logger.warning(
            "[dormant.scan_policy] alive_check_concurrency above max (%d) env=%s value=%r; "
            "clamping to %d",
            MAX_ALIVE_CHECK_CONCURRENCY,
            env,
            value,
            MAX_ALIVE_CHECK_CONCURRENCY,
        )
        return MAX_ALIVE_CHECK_CONCURRENCY
    return parsed


@dataclass(frozen=True)
class DormantScanPolicy:
    """Effective runtime policy snapshot for a dormant scan or push check."""

    scheduled_scan_enabled: bool
    dry_run: bool
    source: str
    env: str
    inactive_threshold_days: int = DEFAULT_INACTIVE_THRESHOLD_DAYS
    recycle_grace_days: int = DEFAULT_RECYCLE_GRACE_DAYS
    gate_effective_from: datetime | None = None
    push_scope: str = PUSH_SCOPE_ALLOWLIST
    push_allowlist_owners: frozenset[str] = frozenset()
    alive_check_concurrency: int = DEFAULT_ALIVE_CHECK_CONCURRENCY


class DormantScanPolicyService:
    """Reads dormant scan switches from ``ac_common_config``.

    Missing config falls back to the legacy-safe behavior requested by ops:
    prod starts the 03:00 scan in dry-run mode; non-prod does not start scans.
    Disabled rows explicitly disable scheduled scans for that env.
    """

    @inject
    def __init__(self, common_config_service: CommonConfigService) -> None:
        self._common_config_service = common_config_service

    @staticmethod
    def _fallback(
        env: str,
        source: str = "fallback_missing",
        *,
        inactive_threshold_days: int = DEFAULT_INACTIVE_THRESHOLD_DAYS,
        recycle_grace_days: int = DEFAULT_RECYCLE_GRACE_DAYS,
    ) -> DormantScanPolicy:
        return DormantScanPolicy(
            scheduled_scan_enabled=(env == "prod"),
            dry_run=True,
            source=source,
            env=env,
            inactive_threshold_days=inactive_threshold_days,
            recycle_grace_days=recycle_grace_days,
            gate_effective_from=None,
            push_scope=PUSH_SCOPE_ALLOWLIST,
            push_allowlist_owners=frozenset(),
        )

    @staticmethod
    def _as_bool(
        value: Any,
        *,
        default: bool,
        invalid_default: bool | None = None,
        field_name: str = "flag",
        env: str = "",
    ) -> bool:
        """Strictly parse a boolean policy flag.

        Missing (``None``) returns ``default``. Invalid values log a warning
        and return ``invalid_default`` (defaults to ``default`` when omitted).
        """
        if value is None:
            return default
        fallback_invalid = default if invalid_default is None else invalid_default
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in _TRUE_STRINGS:
                return True
            if normalized in _FALSE_STRINGS:
                return False
        logger.warning(
            "[dormant.scan_policy] invalid bool for %s env=%s value=%r; "
            "using fail-safe=%s",
            field_name,
            env,
            value,
            fallback_invalid,
        )
        return fallback_invalid

    @staticmethod
    def _parse_gate_effective_from(value: Any, *, env: str) -> datetime | None:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if isinstance(value, str):
            parsed = parse_dt(value)
            if parsed is not None:
                return parsed
        logger.warning(
            "[dormant.scan_policy] invalid gate_effective_from env=%s value=%r; "
            "auto-recycle gate fail-safe disabled",
            env,
            value,
        )
        return None

    @staticmethod
    def _parse_push_scope(value: Any, *, env: str) -> str:
        if value is None:
            return PUSH_SCOPE_ALLOWLIST
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {PUSH_SCOPE_ALLOWLIST, PUSH_SCOPE_ALL}:
                return normalized
        logger.warning(
            "[dormant.scan_policy] invalid push_scope env=%s value=%r; "
            "using fail-safe=%s",
            env,
            value,
            PUSH_SCOPE_ALLOWLIST,
        )
        return PUSH_SCOPE_ALLOWLIST

    @staticmethod
    def _parse_push_allowlist_owners(value: Any, *, env: str) -> frozenset[str]:
        if value is None:
            return frozenset()
        if not isinstance(value, (list, tuple, set, frozenset)):
            logger.warning(
                "[dormant.scan_policy] invalid push_allowlist_owners type env=%s value=%r; "
                "using empty allowlist",
                env,
                value,
            )
            return frozenset()
        owners: set[str] = set()
        for item in value:
            if isinstance(item, str) and item.strip():
                owners.add(item.strip())
            else:
                logger.warning(
                    "[dormant.scan_policy] ignoring invalid push_allowlist_owners entry "
                    "env=%s item=%r",
                    env,
                    item,
                )
        return frozenset(owners)

    def get_policy(
        self,
        *,
        default_inactive_threshold_days: int = DEFAULT_INACTIVE_THRESHOLD_DAYS,
        default_recycle_grace_days: int = DEFAULT_RECYCLE_GRACE_DAYS,
    ) -> DormantScanPolicy:
        env = get_current_env()
        fallback_kwargs = {
            "inactive_threshold_days": default_inactive_threshold_days,
            "recycle_grace_days": default_recycle_grace_days,
        }
        try:
            config = self._common_config_service.get_config(
                business_code=BUSINESS_CODE,
                param_code=PARAM_CODE,
                env=env,
                only_enabled=False,
            )
        except Exception:
            logger.exception(
                "[dormant.scan_policy] failed to read ac_common_config, using fallback env=%s",
                env,
            )
            return self._fallback(env, source="fallback_error", **fallback_kwargs)

        if config is None:
            return self._fallback(env, **fallback_kwargs)

        if str(config.get("enable")) != "1":
            return DormantScanPolicy(
                scheduled_scan_enabled=False,
                dry_run=True,
                source="common_config_disabled",
                env=env,
                gate_effective_from=None,
                push_scope=PUSH_SCOPE_ALLOWLIST,
                push_allowlist_owners=frozenset(),
                **fallback_kwargs,
            )

        raw_value = config.get("param_value")
        if not isinstance(raw_value, dict):
            logger.warning(
                "[dormant.scan_policy] invalid param_value type env=%s value=%r, using fallback",
                env,
                raw_value,
            )
            return self._fallback(env, source="fallback_invalid", **fallback_kwargs)

        fallback = self._fallback(env, source="fallback_partial", **fallback_kwargs)
        return DormantScanPolicy(
            scheduled_scan_enabled=self._as_bool(
                raw_value.get("scheduled_scan_enabled"),
                default=fallback.scheduled_scan_enabled,
                invalid_default=False,
                field_name="scheduled_scan_enabled",
                env=env,
            ),
            dry_run=self._as_bool(
                raw_value.get("dry_run"),
                default=True,
                invalid_default=True,
                field_name="dry_run",
                env=env,
            ),
            source="common_config",
            env=env,
            inactive_threshold_days=positive_int_or_default(
                raw_value.get("inactive_threshold_days"),
                default_inactive_threshold_days,
            ),
            recycle_grace_days=positive_int_or_default(
                raw_value.get("recycle_grace_days"),
                default_recycle_grace_days,
            ),
            gate_effective_from=self._parse_gate_effective_from(
                raw_value.get("gate_effective_from"),
                env=env,
            ),
            push_scope=self._parse_push_scope(
                raw_value.get("push_scope"),
                env=env,
            ),
            push_allowlist_owners=self._parse_push_allowlist_owners(
                raw_value.get("push_allowlist_owners"),
                env=env,
            ),
            alive_check_concurrency=parse_alive_check_concurrency(
                raw_value.get("alive_check_concurrency"),
                env=env,
            ),
        )

    def scheduled_scan_enabled(self) -> bool:
        return self.get_policy().scheduled_scan_enabled

    def dry_run(self) -> bool:
        return self.get_policy().dry_run

    def inactive_threshold_days(self) -> int:
        return self.get_policy().inactive_threshold_days

    def recycle_grace_days(self) -> int:
        return self.get_policy().recycle_grace_days


def resolve_scan_policy(
    scan_policy: DormantScanPolicyService,
    *,
    default_inactive_threshold_days: int,
    default_recycle_grace_days: int,
) -> DormantScanPolicy:
    """Resolve an immutable per-run policy snapshot with safe fallback."""
    env = get_current_env()
    try:
        policy = scan_policy.get_policy(
            default_inactive_threshold_days=default_inactive_threshold_days,
            default_recycle_grace_days=default_recycle_grace_days,
        )
    except Exception:
        logger.exception(
            "[dormant.scan_policy] failed to read scan policy; "
            "using defaults N=%d M=%d",
            default_inactive_threshold_days,
            default_recycle_grace_days,
        )
        return DormantScanPolicy(
            scheduled_scan_enabled=(env == "prod"),
            dry_run=True,
            source="fallback_error",
            env=env,
            inactive_threshold_days=default_inactive_threshold_days,
            recycle_grace_days=default_recycle_grace_days,
            gate_effective_from=None,
            push_scope=PUSH_SCOPE_ALLOWLIST,
            push_allowlist_owners=frozenset(),
        )
    n_days = positive_int_or_default(
        getattr(policy, "inactive_threshold_days", None),
        default_inactive_threshold_days,
    )
    m_days = positive_int_or_default(
        getattr(policy, "recycle_grace_days", None),
        default_recycle_grace_days,
    )
    gate_raw = getattr(policy, "gate_effective_from", None)
    gate_dt = gate_raw if isinstance(gate_raw, datetime) else None
    concurrency = parse_alive_check_concurrency(
        getattr(policy, "alive_check_concurrency", None),
        env=env,
    )
    return DormantScanPolicy(
        scheduled_scan_enabled=bool(getattr(policy, "scheduled_scan_enabled", False)),
        dry_run=bool(getattr(policy, "dry_run", True)),
        source=str(getattr(policy, "source", "common_config")),
        env=str(getattr(policy, "env", env)),
        inactive_threshold_days=n_days,
        recycle_grace_days=m_days,
        gate_effective_from=gate_dt,
        push_scope=str(getattr(policy, "push_scope", PUSH_SCOPE_ALLOWLIST)),
        push_allowlist_owners=frozenset(
            getattr(policy, "push_allowlist_owners", frozenset()) or ()
        ),
        alive_check_concurrency=concurrency,
    )


def resolve_scan_window(
    scan_policy: DormantScanPolicyService,
    *,
    default_inactive_threshold_days: int,
    default_recycle_grace_days: int,
) -> tuple[int, int]:
    """Resolve N/M for one run, preserving the legacy default fallback."""
    policy = resolve_scan_policy(
        scan_policy,
        default_inactive_threshold_days=default_inactive_threshold_days,
        default_recycle_grace_days=default_recycle_grace_days,
    )
    return policy.inactive_threshold_days, policy.recycle_grace_days
