"""Scope-confined discovery and observed active skill/runtime mapping checks."""

import asyncio
import time
from agentclaw.community.core.bot_management.addressing import (
    BotAddressResolverProtocol,
)
from agentclaw.community.core.bot_management.errors import (
    BotAddressNotFoundError,
    BotLookupAmbiguousError,
)
from agentclaw.community.core.workspace.skill_layout import (
    runtime_layout_engine_for_bot,
)
from agentclaw.community.core.bot_management.bcn_identity import bcn_bot_reference
from agentclaw.community.core.bot_public.bot_discover_service_protocol import (
    BotDiscoverServiceProtocol,
)
from agentclaw.community.core.bot_public.catalog_metadata import BotCatalogSearchFilters
from agentclaw.community.core.skill_center.capability_state_contract import (
    BotCapabilityStateReaderProtocol,
)
from agentclaw.community.core.skills_pool.ports import SkillsPoolRuntimeProtocol
from agentclaw.community.core.skills_pool.mapping_intent import (
    build_logical_skill_mappings,
    mapping_contract_for,
)
from agentclaw.community.core.skills_pool.models import MappingProjectionStatus
from ...collaboration import CandidateScope
from ...errors import ContextCollabValidationError as Invalid


class HostCandidates:
    def __init__(
        self,
        addresses: BotAddressResolverProtocol,
        discovery: BotDiscoverServiceProtocol,
        skills: BotCapabilityStateReaderProtocol,
        runtime: SkillsPoolRuntimeProtocol,
    ):
        self.addresses, self.discovery, self.skills, self.runtime = (
            addresses,
            discovery,
            skills,
            runtime,
        )

    def resolve(self, reference):
        bot_id, separator, locator = reference.partition(":")
        if not bot_id or separator and (not locator or ":" in locator):
            raise Invalid("invalid DSL Bot reference")
        return self.addresses.resolve(
            bot_id=bot_id,
            legacy_owner_id=locator or None,
            allow_unique_bot_id=not separator,
        )

    def bcs_identity(self, reference):
        return bcn_bot_reference(self.resolve(reference).bot)

    def check_skills(self, reference, bindings):
        identity = self.resolve(reference)
        snapshot = self.skills.active_capabilities(
            bot_id=identity.bot_id,
            owner_id=identity.entity_id,
            bot=identity.bot,
            synchronize=False,
        )
        # A source prefix or desired installation alone is not runtime evidence.
        assets = list(snapshot.skills)
        for binding in bindings:
            matches = [asset for asset in assets if asset.name == binding["skill_name"]]
            # Existing frozen tasks keep their original exact identity. New
            # tasks contain only the name and use that Bot's active installation.
            if "skill_ref" in binding or "skill_version" in binding:
                matches = [
                    asset
                    for asset in matches
                    if asset.git_path == binding.get("skill_ref")
                    and asset.sc_version_number == binding.get("skill_version")
                ]
                if len(matches) != 1:
                    raise Invalid(
                        "Bot is missing exact historical handoff skill identity"
                    )
            elif len(matches) != 1:
                raise Invalid(
                    "Bot requires one unambiguous active handoff skill by name"
                )
        if not bindings:
            return identity
        mappings = build_logical_skill_mappings(assets)

        async def verify():
            probe = await self.runtime.probe(
                bot_id=identity.bot_id,
                user_id=identity.entity_id,
                engine=runtime_layout_engine_for_bot(identity.bot),
            )
            contract = mapping_contract_for(
                mappings, probe.evidence.get("supported_mapping_contract_versions")
            )
            result = await self.runtime.verify_mappings(
                bot_id=identity.bot_id,
                user_id=identity.entity_id,
                mappings=mappings,
                mapping_contract_version=contract,
            )
            if not result.valid or result.status != MappingProjectionStatus.CONVERGED:
                raise Invalid("Bot handoff skill runtime mappings are not verified")

        # require runs in an IO worker, never block/nest the request event loop.
        asyncio.run(asyncio.wait_for(verify(), timeout=5))
        return identity

    def pool(self, scope: CandidateScope, objective: str):
        if scope.kind == "allowlist":
            if not scope.bot_ids or len(scope.bot_ids) > 1000:
                raise Invalid(
                    "candidate allowlist is empty or exceeds discovery budget"
                )
            return list(scope.bot_ids)  # NEVER query a global catalog for scoped work.
        data = self.discovery.search_by_keyword(
            objective[:4096],
            top_k=100,
            filters={"runtime_state": ["online"]},
            catalog_filters=BotCatalogSearchFilters(
                visibility=("public",), user_visibility=("public",), status="online"
            ),
        )
        items = data.get("items") if type(data) is dict else None
        if type(items) is not list or len(items) > 100:
            raise Invalid("invalid public candidate discovery result")
        # Explicit public metadata is mandatory even if a discovery impl ignores filters.
        return [
            item["bot_uuid"]
            for item in items
            if type(item) is dict
            and item.get("visibility") == "public"
            and item.get("user_visibility") == "public"
            and item.get("is_online") is True
            and type(item.get("bot_uuid")) is str
        ]

    def ensure_scope(self, scope, roster):
        if scope.kind == "allowlist":
            if not set(roster) <= set(scope.bot_ids):
                raise Invalid("Bot is outside the allowed candidate scope")
        elif roster:
            public = set(self.pool(scope, " ".join(roster)))
            if not set(roster) <= public:
                raise Invalid("Bot is not publicly recruitable")

    def eligible(self, scope, objective, bindings):
        result, seen = [], set()
        deadline = time.monotonic() + 20
        for reference in self.pool(scope, objective):
            if time.monotonic() >= deadline:
                break
            try:
                identity = self.check_skills(reference, bindings)
            except (
                ValueError,
                TimeoutError,
                Invalid,
                BotAddressNotFoundError,
                BotLookupAmbiguousError,
            ):
                continue
            stable = (identity.bot_id, identity.entity_id)
            if stable not in seen:
                result.append(reference)
                seen.add(stable)
            if len(result) == 100:
                break
        if not result:
            raise Invalid("no candidate has verified runtime handoff skills")
        return result
