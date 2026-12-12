"""Validate and audit Default Skill allowlist operator commands."""

import json
from datetime import UTC, datetime

from injector import inject

from agentclaw.community.core.repository.protocols.config import (
    CommonConfigRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.default_skill_allowlist import (
    DefaultSkillAllowlistOpsRepositoryProtocol,
)
from agentclaw.community.core.skill_center.default_skill_allowlist import (
    BUSINESS_CODE,
    PARAM_CODE,
    normalize_staff_ids,
    parse_allowlist,
)
from agentclaw.community.core.skill_center.default_skill_allowlist_ops_protocol import (
    AllowlistEdit,
    DefaultSkillAllowlistOpsError,
    DefaultSkillAllowlistOpsProtocol,
)
from agentclaw.community.log import get_logger
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.utils.work_no import normalize_work_no_for_lookup


logger = get_logger()


def _response(document: dict, tenant: str, *, enabled: bool) -> dict:
    rules = document["tenants"].get(tenant, {})
    return {
        "revision": document["revision"],
        "enabled": enabled,
        "rules": [
            {
                **rule,
                "skill_id": int(skill_id),
                "staff_ids": sorted(normalize_staff_ids(rule["staff_ids"])),
            }
            for skill_id, rule in sorted(rules.items(), key=lambda item: int(item[0]))
        ],
    }


def _empty_document() -> dict:
    return {"schema_version": 1, "revision": 0, "tenants": {}}


class DefaultSkillAllowlistOpsService(DefaultSkillAllowlistOpsProtocol):
    @inject
    def __init__(
        self,
        configs: CommonConfigRepositoryProtocol,
        repository: DefaultSkillAllowlistOpsRepositoryProtocol,
    ) -> None:
        self._configs = configs
        self._repository = repository

    def list_rules(self) -> dict:
        row = self._configs.get_by_biz_param(
            business_code=BUSINESS_CODE, param_code=PARAM_CODE, env=get_current_env()
        )
        document = (
            parse_allowlist(row.param_value) if row is not None else _empty_document()
        )
        return _response(
            document,
            get_current_avernet_tenant(),
            enabled=row is not None and row.enable == "1",
        )

    def edit(self, command: AllowlistEdit, *, actor_id: str) -> dict:
        env, tenant = get_current_env(), get_current_avernet_tenant()
        try:
            added = normalize_staff_ids(command.staff_ids)
            removed = normalize_staff_ids(command.remove_staff_ids)
        except ValueError as error:
            raise DefaultSkillAllowlistOpsError("INVALID_STAFF_ID") from error
        if added & removed:
            raise DefaultSkillAllowlistOpsError("OVERLAPPING_STAFF_IDS")
        skill_id = str(command.skill_id)
        actor_id = normalize_work_no_for_lookup(actor_id)
        response = {}
        audit = {}

        def mutate(value, enabled, inspect):
            if not enabled and command.operation != "delete":
                raise DefaultSkillAllowlistOpsError("ALLOWLIST_DISABLED")
            document = parse_allowlist(value)
            if command.expected_revision != document["revision"]:
                raise DefaultSkillAllowlistOpsError("REVISION_CONFLICT")
            rules = document["tenants"].setdefault(tenant, {})
            existing = rules.get(skill_id)
            if command.operation != "put" and existing is None:
                raise DefaultSkillAllowlistOpsError("RULE_NOT_FOUND")
            before = (
                normalize_staff_ids(existing["staff_ids"])
                if existing is not None
                else frozenset()
            )
            if command.operation == "delete":
                del rules[skill_id]
                if not rules:
                    del document["tenants"][tenant]
                after = frozenset()
            else:
                after = (
                    added if command.operation == "put" else (before | added) - removed
                )
                inventory = inspect(existing is None)
                if inventory is None:
                    raise DefaultSkillAllowlistOpsError("SKILL_NOT_FOUND")
                if not inventory.has_published_version:
                    raise DefaultSkillAllowlistOpsError("LEGACY_CENTER_SKILL")
                if inventory.unknown_installations:
                    raise DefaultSkillAllowlistOpsError(
                        "UNKNOWN_INSTALLATIONS",
                        affected_bots=inventory.unknown_installations,
                    )
                outside = sum(
                    normalize_work_no_for_lookup(owner or "") not in after
                    for owner in inventory.default_owners
                )
                if outside and not command.force_existing_default:
                    raise DefaultSkillAllowlistOpsError(
                        "EXISTING_DEFAULT_INSTALLATIONS", affected_bots=outside
                    )
                rules[skill_id] = {
                    "staff_ids": sorted(after),
                    "skill_name": inventory.name,
                    "git_path": inventory.git_path,
                    "updated_by": actor_id,
                    "updated_at": datetime.now(UTC)
                    .isoformat(timespec="seconds")
                    .replace("+00:00", "Z"),
                }
            document["revision"] += 1
            response.update(_response(document, tenant, enabled=enabled))
            audit.update(added=len(after - before), removed=len(before - after))
            return json.dumps(document, ensure_ascii=False, sort_keys=True)

        self._repository.edit(
            env=env, tenant=tenant, skill_id=command.skill_id, mutate=mutate
        )
        logger.info(
            "default_skill_allowlist operation=%s actor_id=%s env=%s tenant=%s skill_id=%s "
            "revision=%s added=%s removed=%s force_existing_default=%s",
            command.operation,
            actor_id,
            env,
            tenant,
            command.skill_id,
            response["revision"],
            audit["added"],
            audit["removed"],
            command.force_existing_default,
        )
        return response
