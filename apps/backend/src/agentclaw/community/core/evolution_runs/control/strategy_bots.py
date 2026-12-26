"""Claim and reclaim one execution identity per mounted run through BotPlatform."""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

from avernet_evolution.workspace import validate_workspace
from injector import ProviderOf

from agentclaw.community.core.bot_management.manifest_seam import ManifestCreationSeam
from agentclaw.community.core.evolution_runs.protocols import RunJournal
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.task_queue.types import TERMINAL_STATUSES
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.agentswarm.bot import (
    BotCreateSpec,
    BotId,
    BotPlatform,
    IdempotencyKey,
)
from agentclaw.community.plugin_api.object_storage import (
    ImmutableObjectStorageCapability,
    ObjectCreateResult,
    ObjectStoragePlugin,
)

from .releases import identity_owner

logger = get_logger()


class StrategyBotError(Exception):
    """Safe error code for a strategy response."""


def validate_bot_workspace(spec: dict, request: dict) -> None:
    """Admit one scoped Genome archive, bound to the same rules as the frozen Bot."""
    rules = (spec.get("bot_experience") or {}).get("allowed_genes")
    items = request.get("workspace_v1")
    validate_workspace(items)
    if (
        not rules
        or (spec.get("params") or {}).get("allowed_genes") != rules
        or "attachments" in request
        or [item["name"] for item in items] != ["genome.zip"]
    ):
        raise ValueError("invalid Bot workspace")


class StrategyBotLease:
    def __init__(
        self,
        *,
        source: str,
        bot_sources: Mapping[str, str] | None = None,
        namespace: str,
        platform: ProviderOf[BotPlatform],
        bots: ProviderOf[BotRepository],
        manifests: ProviderOf[ManifestCreationSeam],
        storage: ProviderOf[ObjectStoragePlugin],
        spawn_identity: Callable[[str], tuple[str, str]],
        repo_scope: str,
        bot_scope: str,
        instructions: Callable[[str], str],
    ):
        self.source, self.namespace = source, namespace
        self.bot_sources = dict(bot_sources or {})
        self.platform, self.bots, self.manifests = platform, bots, manifests
        self.storage, self.spawn_identity = storage, spawn_identity
        self.repo_scope, self.bot_scope, self.instructions = (
            repo_scope,
            bot_scope,
            instructions,
        )

    def _prefix(self, scope: str) -> str:
        partition = hashlib.sha256(f"{self.namespace}/{scope}".encode()).hexdigest()
        return f"rsi/strategy-bots/{partition}/"

    def source_for(self, spec: dict[str, Any]) -> str:
        if spec.get("scope") == self.bot_scope:
            api = spec.get("api") or {}
            if api.get("owner_source") is True:
                exp = spec.get("bot_experience") or {}
                owner = spec["operator"]
                target = api["request"]["target"]
                if not (
                    owner
                    and owner
                    == api.get("owner")
                    == exp.get("owner_id")
                    == exp.get("entity_id")
                    == exp.get("actor_id")
                    and exp.get("draft_only") is True
                    and exp.get("bot_type") == "service"
                    and target.get("kind") == "bot"
                    and exp.get("bot_id")
                    and target.get("bot_id")
                    in (exp["bot_id"], f"{exp['bot_id']}:{owner}")
                ):
                    raise StrategyBotError("strategy_identity_mismatch")
                return f"{exp['bot_id']}:{owner}"
            return self.bot_sources.get(spec["operator"], self.source)
        return self.source

    def _identity(self, row: dict[str, Any]) -> tuple[str, str, str, BotId]:
        spec = row["payload"]["spec"]
        address = self.source_for(spec)
        owner = identity_owner(address, spec["operator"])
        if (
            row["scope"] not in (self.bot_scope, self.repo_scope)
            or spec.get("strategy_identity") != address
            or row["payload"].get("operator") != owner
            or spec.get("scope") != row["scope"]
            or (
                row["scope"] == self.bot_scope
                and (spec.get("bot_experience") or {}).get("actor_id") != owner
            )
            or (row["scope"] == self.repo_scope and spec.get("bot_experience"))
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", row["id"])
        ):
            raise StrategyBotError("strategy_identity_mismatch")
        source = address.partition(":")[0]
        key, child = self.spawn_identity(self._prefix(row["scope"]) + row["id"])
        if not child or child in (
            source,
            (spec.get("bot_experience") or {}).get("bot_id"),
        ):
            raise StrategyBotError("strategy_identity_mismatch")
        return owner, source, key, BotId(child)

    def _child(self, owner: str, source: str, child: BotId) -> dict | None:
        bot = self.bots.get().get_by_id_and_entity(child, owner)
        if bot is not None and (
            bot.get("bot_id") != child
            or bot.get("identity_bot_id") != source
            or bot.get("entity_id") != owner
            or bot.get("owner_id") != owner
            or bot.get("bot_type") != "personal"
        ):
            raise StrategyBotError("strategy_child_mismatch")
        return bot

    def _check_source(self, row, source, owner):
        origin = self.bots.get().get_by_id_and_owner(source, owner)
        if (
            not origin
            or origin.get("entity_id") != owner
            or origin.get("owner_id") != owner
        ):
            raise StrategyBotError("strategy_source_unavailable")
        if (row["payload"]["spec"].get("api") or {}).get("owner_source"):
            if origin.get("bot_id") != source or origin.get("bot_type") != "service":
                raise StrategyBotError("strategy_source_unavailable")

    def acquire(self, row: dict[str, Any]) -> dict | None:
        """Only called for a validated request. A pending creation is polled on the next tick."""
        owner, source, key, child = self._identity(row)
        self._check_source(row, source, owner)
        manifests = self.manifests.get()
        job = manifests.find_job(entity_id=owner, bot_id=child)
        platform = self.platform.get()
        if job is None:
            if self._child(
                owner, source, child
            ) is not None or self.bots.get().is_soft_deleted(child, owner):
                raise StrategyBotError("strategy_child_conflict")
            # Persist intent before submission. A lost response resumes via the manifest job
            # and the same AgentSwarm key, even if the worker never saved a relay cursor.
            storage = self.storage.get()
            marker = self._prefix(row["scope"]) + row["id"]
            if not isinstance(
                storage, ImmutableObjectStorageCapability
            ) or storage.create_object_if_absent(marker, b"1") not in (
                ObjectCreateResult.CREATED,
                ObjectCreateResult.ALREADY_EXISTS,
            ):
                raise StrategyBotError("strategy_lease_unavailable")
            try:
                created = platform.create_bot(
                    owner_id=owner,
                    idempotency_key=IdempotencyKey(key),
                    spec=BotCreateSpec(
                        name="RSI strategy",
                        engine="openclaw",
                        bot_type="personal",
                        identity_bot_id=source,
                        instructions=self.instructions(row["scope"]),
                    ),
                )
            except Exception:
                # The submitter can lose its acknowledgement after the job commits.
                if manifests.find_job(entity_id=owner, bot_id=child) is None:
                    raise
                return None
            if created != child:
                raise StrategyBotError("strategy_child_mismatch")
            return None
        status = platform.bot_status(child, owner_id=owner)
        if status == "PROVISIONING":
            return None
        if status != "READY":
            raise StrategyBotError("strategy_provision_failed")
        bot = self._child(owner, source, child)
        if (
            not bot
            or not bot.get("binding_id")
            or not bot.get("device_id")
            or bot.get("active_engine") != "openclaw"
        ):
            raise StrategyBotError("strategy_binding_mismatch")
        return bot

    def reap(self, scope: str, journal: RunJournal) -> None:
        """Retry even after cancellation, worker loss or a failed delete. Never trust an OSS Bot ID."""
        storage = self.storage.get()
        prefix = self._prefix(scope)
        for marker in storage.list_objects(prefix):
            run_id = marker.removeprefix(prefix)
            if not marker.startswith(prefix) or not re.fullmatch(
                r"[a-zA-Z0-9_-]{1,128}", run_id
            ):
                continue
            try:
                row = journal.get(scope, run_id)
                if not row or row["id"] != run_id or row["scope"] != scope:
                    continue
                mount = row["payload"].get("mount_state") or {}
                if (
                    row["state"] == "running"
                    and mount.get("phase") == "strategy_running"
                    and time.time() < mount["deadline_ts"]
                ):
                    continue
                owner, source, _, child = self._identity(row)
                job = self.manifests.get().find_job(entity_id=owner, bot_id=child)
                # Never race a queued creation. Its worker may still allocate a device.
                if job and job.status not in TERMINAL_STATUSES:
                    continue
                bot = self._child(owner, source, child)
                if (bot or job) and not self.platform.get().delete_bot(
                    child, owner_id=owner
                ):
                    raise StrategyBotError("strategy_delete_failed")
                if not storage.delete_object(marker):
                    raise StrategyBotError("strategy_marker_delete_failed")
            except Exception as exc:
                logger.warning(
                    "RSI strategy cleanup pending run=%s type=%s",
                    run_id,
                    type(exc).__name__,
                )
