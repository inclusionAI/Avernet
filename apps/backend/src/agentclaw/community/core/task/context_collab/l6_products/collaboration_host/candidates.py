"""Scope-confined discovery and observed active skill/runtime mapping checks."""

import asyncio
from dataclasses import replace
import time
from agentclaw.community.core.bot_public.bot_discover_service_protocol import (
    BotDiscoverServiceProtocol,
)
from agentclaw.community.core.task.task_runner.client.catalog_keyword_discover import (
    _DISPATCH_CATALOG_FILTERS,
    _runtime_ready,
)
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
from typing import Protocol, runtime_checkable
from agentclaw.community.core.repository.protocols.skills_pool import (
    SkillsPoolLayoutRepositoryProtocol,
)
from agentclaw.community.core.skill_center.capability_state_contract import (
    BotCapabilityStateReaderProtocol,
)
from agentclaw.community.core.skill_center.services.runtime_layout_probe import (
    RuntimeLayoutProbeStatus,
)
from agentclaw.community.core.skills_pool.ports import SkillsPoolRuntimeProtocol
from agentclaw.community.core.skills_pool.mapping_intent import (
    build_logical_skill_mappings,
    mapping_contract_for,
)
from agentclaw.community.core.skills_pool.models import (
    MappingProjectionStatus,
    SkillMappingSourceLayout,
)
from agentclaw.community.core.skills_pool.types import (
    BotSkillLayoutScope,
    SkillLayoutPhase,
    runtime_uses_pool_paths,
)
from ...collaboration import CandidateScope
from ..collaboration_runtime.worker_skills import repository_allowed
from ...errors import ContextCollabValidationError as Invalid
from ...runtime_logging import (
    new_runtime_active,
    runtime_span,
    runtime_event,
    runtime_failure,
)


@runtime_checkable
class PublicBotCandidateDiscovery(Protocol):
    """Task-module catalog search port used for explicit public recruitment.

    Implementations return runtime-ready, externally dispatchable Bots and own
    catalog visibility filtering. The Host does not reapply narrower private-field
    filters that caused simulator-only public discovery to become empty.
    """

    def search_by_keyword(
        self,
        *,
        keyword: str,
        user_id: str,
        top_k: int = 10,
        min_score: float = 0.01,
        filters: dict | None = None,
        fallback_to_all: bool = False,
    ) -> dict: ...


class HostCandidates:
    def __init__(
        self,
        addresses: BotAddressResolverProtocol,
        discovery: PublicBotCandidateDiscovery,
        skills: BotCapabilityStateReaderProtocol,
        runtime: SkillsPoolRuntimeProtocol,
        pool_layouts: SkillsPoolLayoutRepositoryProtocol,
        *,
        semantic: BotDiscoverServiceProtocol | None = None,
    ):
        self.semantic = semantic
        self.pool_layouts = pool_layouts
        self.addresses, self.discovery, self.skills, self.runtime = (
            addresses,
            discovery,
            skills,
            runtime,
        )

    def resolve(self, reference):
        with runtime_span("dsl.candidate.resolve", bot_id=reference):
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
        with runtime_span("dsl.candidate.check_skills", bot_id=reference):
            identity = self.resolve(reference)
            with runtime_span("dsl.candidate.active_skills"):
                snapshot = self.skills.active_capabilities(
                    bot_id=identity.bot_id,
                    owner_id=identity.entity_id,
                    bot=identity.bot,
                    synchronize=False,
                )
            # A source prefix or desired installation alone is not runtime evidence.
            assets = list(snapshot.skills)
            allow_repo = (
                repository_allowed(bindings)
                and runtime_layout_engine_for_bot(identity.bot) == "openclaw"
            )
            needs_mapping = False
            for binding in bindings:
                matches = [
                    asset for asset in assets if asset.name == binding["skill_name"]
                ]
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
                        runtime_failure(
                            "dsl.candidate.skill_rejected",
                            reason="historical_skill_mismatch",
                            skill_name=binding["skill_name"],
                            match_count=len(matches),
                        )
                        raise Invalid(
                            "Bot is missing exact historical handoff skill identity"
                        )
                elif not matches and allow_repo:
                    # No active match only. Never catch auth/probe errors, treat a
                    # collision as absence or claim the remote file is readable.
                    runtime_event(
                        "dsl.candidate.repository_lookup",
                        skill_name=binding["skill_name"],
                    )
                    continue
                elif len(matches) != 1:
                    runtime_failure(
                        "dsl.candidate.skill_rejected",
                        reason="missing_active_skill"
                        if not matches
                        else "ambiguous_active_skill",
                        skill_name=binding["skill_name"],
                        match_count=len(matches),
                    )
                    raise Invalid(
                        "Bot requires one unambiguous active handoff skill by name"
                    )
                needs_mapping = True
            if not bindings:
                return identity
            # Strict Engine verification expects a complete installation snapshot.
            mappings = build_logical_skill_mappings(assets) if needs_mapping else []
            with runtime_span("dsl.candidate.source_layout"):
                env = identity.bot.get("env")
                if not isinstance(env, str) or not env.strip():
                    raise Invalid("missing Bot environment for skill layout")
                scope = BotSkillLayoutScope(env, identity.entity_id, identity.bot_id)
                state = self.pool_layouts.get(scope)
                # Match Skill Center's cutover fence, not just active_layout.
                use_pool = runtime_uses_pool_paths(state)
                if use_pool and state.phase is not SkillLayoutPhase.POOL_ACTIVE:
                    raise Invalid("Bot skill layout transition in progress")
                source_layout = (
                    SkillMappingSourceLayout.POOL
                    if use_pool
                    else SkillMappingSourceLayout.LEGACY
                )

            async def verify():
                with runtime_span("dsl.candidate.runtime_probe"):
                    probe = await self.runtime.probe(
                        bot_id=identity.bot_id,
                        user_id=identity.entity_id,
                        engine=runtime_layout_engine_for_bot(identity.bot),
                    )
                    if not needs_mapping:
                        # Legacy need not have a Pool preparation marker. Never
                        # turn a transport error or invalid probe into a grant.
                        if probe.status is RuntimeLayoutProbeStatus.READY or (
                            not use_pool
                            and probe.status is RuntimeLayoutProbeStatus.NOT_CAPABLE
                            and probe.evidence.get("reason") == "pool_ready_marker_absent"
                        ):
                            return
                        raise Invalid("Bot repository runtime probe failed")
                    contract = mapping_contract_for(
                        mappings,
                        probe.evidence.get("supported_mapping_contract_versions"),
                    )
                with runtime_span("dsl.candidate.runtime_verify"):
                    result = await self.runtime.verify_mappings(
                        bot_id=identity.bot_id,
                        user_id=identity.entity_id,
                        mappings=mappings,
                        source_layout=source_layout,
                        mapping_contract_version=contract,
                    )
                if (
                    not result.valid
                    or result.status != MappingProjectionStatus.CONVERGED
                ):
                    runtime_failure(
                        "dsl.candidate.skill_rejected",
                        reason="runtime_mapping_unverified",
                        source_layout=source_layout.value,
                        valid=result.valid,
                        mapping_status=result.status.value
                        if isinstance(result.status, MappingProjectionStatus)
                        else "UNKNOWN",
                    )
                    raise Invalid("Bot handoff skill runtime mappings are not verified")

            # require runs in an IO worker, never block/nest the request event loop.
            asyncio.run(asyncio.wait_for(verify(), timeout=5))
            return identity

    def ranked_scope(self, scope: CandidateScope, payload: dict) -> CandidateScope:
        """Only admitted delegated selections use global relevance as a ranking signal."""
        if scope.kind != "allowlist" or not 0 < len(scope.bot_ids) <= 1000:
            raise Invalid("invalid delegated candidate scope")
        allowed = set(scope.bot_ids)
        if payload.get("candidates"):
            allowed.intersection_update(payload["candidates"])
        allowed.discard(payload["delegator"])
        if not allowed:
            return CandidateScope("allowlist")
        if self.semantic is None:
            raise Invalid("semantic discovery is unavailable")
        filters = _DISPATCH_CATALOG_FILTERS
        catalog_filters = replace(
            filters,
            viewer_actor_type="bot",
            viewer_actor_id=payload["delegator"],
        )
        data = self.semantic.search_by_keyword(
            keyword=payload.get("search_query") or payload["objective"],
            user_id="",
            top_k=10,
            filters={"availability": list(filters.visibility), "runtime_state": ["online"]},
            catalog_filters=catalog_filters,
        )
        items = data.get("items")
        if (
            not isinstance(items, list)
            or len(items) > 10
            or data.get("context", {}).get("recommend_response", {}) is None
        ):
            raise Invalid("semantic discovery failed")
        # BotDiscoverService orders by descending score. Never iterate the set,
        # use a bare ID, or fetch a second page to fill a sparse intersection.
        ranked = tuple(
            dict.fromkeys(
                item["bot_uuid"]
                for item in items
                if item.get("bot_uuid") in allowed and _runtime_ready(item)
            )
        )
        runtime_event(
            "dsl.candidates.ranked", candidate_count=len(items), eligible_count=len(ranked)
        )
        return CandidateScope("allowlist", ranked)

    def pool(self, scope: CandidateScope, objective: str):
        with runtime_span("dsl.candidates.pool", scope_kind=scope.kind):
            if scope.kind == "allowlist":
                if not scope.bot_ids or len(scope.bot_ids) > 1000:
                    raise Invalid(
                        "candidate allowlist is empty or exceeds discovery budget"
                    )
                runtime_event(
                    "dsl.candidates.pool_ready", candidate_count=len(scope.bot_ids)
                )
                return list(
                    scope.bot_ids
                )  # NEVER query a global catalog for scoped work.
            # The default product pool means externally dispatchable public Bots,
            # not only Bots whose catalog metadata Exactly matches all three narrow
            # visibility fields. The task catalog search accepts an empty keyword and
            # directly returns the bounded all-public page; it still owns visibility
            # and runtime readiness filtering.
            data = self.discovery.search_by_keyword(
                keyword="",
                user_id="",
                top_k=100,
            )
            items = data.get("items") if type(data) is dict else None
            if type(items) is not list or len(items) > 100:
                raise Invalid("invalid public candidate discovery result")
            result = [
                value
                for item in items
                if type(item) is dict
                and type(item.get("bot_uuid")) is str
                and (value := item["bot_uuid"]).strip()
                and len(value) <= 256
            ]
            if len(set(result)) != len(result):
                raise Invalid("public candidate discovery returned duplicate Bots")
            runtime_event(
                "dsl.candidates.pool_ready",
                candidate_count=len(result),
                rejected_count=len(items) - len(result),
            )
            return result

    def ensure_scope(self, scope, roster):
        with runtime_span(
            "dsl.candidates.ensure_scope",
            scope_kind=scope.kind,
            participant_count=len(roster),
        ):
            if scope.kind == "allowlist":
                if not set(roster) <= set(scope.bot_ids):
                    raise Invalid("Bot is outside the allowed candidate scope")
            elif roster:
                public = set(self.pool(scope, " ".join(roster)))
                if not set(roster) <= public:
                    raise Invalid("Bot is not publicly recruitable")

    def eligible(self, scope, objective, bindings, *, allow_empty=False):
        with runtime_span("dsl.candidates.eligible", scope_kind=scope.kind):
            result, seen = [], set()
            checked, rejected, duplicates = 0, 0, 0
            deadline = time.monotonic() + 20
            pool = self.pool(scope, objective)
            budget_exhausted = False
            for reference in pool:
                if time.monotonic() >= deadline:
                    budget_exhausted = True
                    runtime_failure(
                        "dsl.candidates.budget_exhausted",
                        recoverable=True,
                        reason="candidate_time_budget_exhausted",
                        checked_count=checked,
                    )
                    break
                checked += 1
                try:
                    # Proxy-mode execution does not require installed skills as
                    # an admission prerequisite.
                    identity = (
                        self.resolve(reference)
                        if new_runtime_active()
                        else self.check_skills(reference, bindings)
                    )
                except (
                    ValueError,
                    TimeoutError,
                    Invalid,
                    BotAddressNotFoundError,
                    BotLookupAmbiguousError,
                ) as error:
                    rejected += 1
                    reason = (
                        "bot_resolution_failed"
                        if new_runtime_active()
                        else "skill_or_runtime_check_failed"
                    )
                    if isinstance(error, BotAddressNotFoundError):
                        reason = "bot_address_not_found"
                    elif isinstance(error, BotLookupAmbiguousError):
                        reason = "bot_address_ambiguous"
                    elif not new_runtime_active() and isinstance(error, TimeoutError):
                        reason = "skill_check_timeout"
                    runtime_failure(
                        "dsl.candidate.rejected",
                        error,
                        recoverable=True,
                        bot_id=reference,
                        reason=reason,
                    )
                    continue
                stable = (identity.bot_id, identity.entity_id)
                if stable not in seen:
                    result.append(reference)
                    seen.add(stable)
                else:
                    duplicates += 1
                if len(result) == 100:
                    break
            runtime_event(
                "dsl.candidates.summary",
                candidate_count=len(pool),
                checked_count=checked,
                rejected_count=rejected,
                duplicate_count=duplicates,
                eligible_count=len(result),
                budget_exhausted=budget_exhausted,
            )
            if not result and allow_empty and not budget_exhausted:
                return []
            if not result:
                runtime_failure(
                    "dsl.candidates.unavailable",
                    reason="no_candidates"
                    if new_runtime_active()
                    else "no_verified_candidates",
                )
                raise Invalid(
                    "no candidate is available"
                    if new_runtime_active()
                    else "no candidate has verified runtime handoff skills"
                )
            return result
