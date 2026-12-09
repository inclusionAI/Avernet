"""Operation-scoped eligibility for platform Default Skill supply."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from agentclaw.community.core.common_config.models import (
    DEFAULT_SKILL_ALLOWLIST_KEY,
    CommonConfigRecord,
)
from agentclaw.community.core.repository.protocols.config import (
    CommonConfigRepositoryProtocol,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.utils.work_no import normalize_work_no_for_lookup


BUSINESS_CODE, PARAM_CODE = DEFAULT_SKILL_ALLOWLIST_KEY


def is_platform_default(
    is_default: bool, user_id: str | None, bot_id: str | None
) -> bool:
    return bool(is_default and not user_id and not bot_id)


def is_platform_default_view(item: Mapping[str, Any]) -> bool:
    """Recognize platform defaults in serialized SkillSet repository results."""
    bolt_id = item.get("bolt_id")
    return is_platform_default(
        item.get("is_default", False),
        item.get("user_id"),
        None if bolt_id == "default" else bolt_id,
    )


class DefaultSkillAllowlistConfigError(RuntimeError):
    """The operation cannot safely infer which Default Skills to supply."""


def normalize_staff_ids(staff_ids: Iterable[str]) -> frozenset[str]:
    normalized = frozenset(normalize_work_no_for_lookup(value) for value in staff_ids)
    if "" in normalized:
        raise ValueError("Staff IDs must not be blank")
    return normalized


def parse_allowlist(value: str | None) -> dict:
    """Validate the entire environment document before using any tenant rules."""
    try:
        document = json.loads(value) if value is not None else None
        if (
            not isinstance(document, dict)
            or type(document.get("schema_version")) is not int
            or document["schema_version"] != 1
            or type(document.get("revision")) is not int
            or document["revision"] < 0
            or not isinstance(document.get("tenants"), dict)
        ):
            raise ValueError("Invalid schema version, revision or tenants")
        for tenant, rules in document["tenants"].items():
            if not tenant.strip() or not isinstance(rules, dict):
                raise ValueError("Invalid tenant rules")
            for skill_id, rule in rules.items():
                if (
                    not skill_id.isascii()
                    or not skill_id.isdecimal()
                    or skill_id.startswith("0")
                    or len(skill_id) > 20
                    or int(skill_id) > 2**64 - 1
                ):
                    raise ValueError("Invalid Skill ID")
                if not isinstance(rule, dict) or not isinstance(
                    rule.get("staff_ids"), list
                ):
                    raise ValueError("Invalid staff list")
                if any(not isinstance(staff_id, str) for staff_id in rule["staff_ids"]):
                    raise ValueError("Staff IDs must be strings")
                normalize_staff_ids(rule["staff_ids"])
                if any(
                    not isinstance(rule.get(key), str)
                    for key in ("skill_name", "git_path", "updated_by", "updated_at")
                ):
                    raise ValueError("Invalid rule metadata")
    except (TypeError, ValueError, RecursionError) as exc:
        raise DefaultSkillAllowlistConfigError(
            "Invalid Default Skill allowlist configuration"
        ) from exc
    return document


@dataclass(frozen=True, slots=True)
class DefaultSkillAllowlistSnapshot:
    revision: int = 0
    rules: Mapping[int, frozenset[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "rules",
            MappingProxyType(
                {skill_id: frozenset(ids) for skill_id, ids in self.rules.items()}
            ),
        )

    def is_allowed(self, skill_id: int, owner_id: str | None) -> bool:
        staff_ids = self.rules.get(skill_id)
        return (
            staff_ids is None
            or normalize_work_no_for_lookup(owner_id or "") in staff_ids
        )

    def filter_skill_ids(
        self, skill_ids: Iterable[int], owner_id: str | None
    ) -> set[int]:
        return {
            skill_id for skill_id in skill_ids if self.is_allowed(skill_id, owner_id)
        }


@dataclass(frozen=True, slots=True)
class DefaultSkillEligibility:
    snapshot: DefaultSkillAllowlistSnapshot = field(
        default_factory=DefaultSkillAllowlistSnapshot
    )
    owner_id: str = ""

    def is_allowed(self, skill_id: int) -> bool:
        return self.snapshot.is_allowed(skill_id, self.owner_id)

    def allows_member(
        self, raw_id: int, resolved: Mapping[int, Mapping[str, Any]]
    ) -> bool:
        asset = resolved.get(raw_id)
        return self.is_allowed(int(asset["id"]) if asset is not None else raw_id)

    def filter_skill_ids(self, skill_ids: Iterable[int]) -> set[int]:
        return self.snapshot.filter_skill_ids(skill_ids, self.owner_id)


UNRESTRICTED = DefaultSkillEligibility()


class DefaultSkillAllowlistConfig:
    def __init__(self, repository: CommonConfigRepositoryProtocol) -> None:
        self._repository = repository

    def load(self) -> DefaultSkillAllowlistSnapshot:
        try:
            row = self._repository.get_by_biz_param(
                business_code=BUSINESS_CODE,
                param_code=PARAM_CODE,
                env=get_current_env(),
            )
        except Exception as exc:
            raise DefaultSkillAllowlistConfigError(
                "Cannot read Default Skill allowlist configuration"
            ) from exc
        return self.snapshot_from_record(row)

    @staticmethod
    def snapshot_from_record(
        row: CommonConfigRecord | None,
    ) -> DefaultSkillAllowlistSnapshot:
        if row is None or row.enable == "0":
            return DefaultSkillAllowlistSnapshot()
        if row.enable != "1":
            raise DefaultSkillAllowlistConfigError(
                "Invalid Default Skill allowlist enable flag"
            )
        document = parse_allowlist(row.param_value)
        rules = document["tenants"].get(get_current_avernet_tenant(), {})
        return DefaultSkillAllowlistSnapshot(
            revision=document["revision"],
            rules={
                int(skill_id): normalize_staff_ids(rule["staff_ids"])
                for skill_id, rule in rules.items()
            },
        )
