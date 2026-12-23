"""Authorization and current-stage runtime selection for publish-ignore."""

import asyncio
import os
from contextlib import ExitStack
from pathlib import Path
from dataclasses import asdict, replace
from time import monotonic
from typing import Any

from agentclaw.community.kernel.publish_ignore import (
    PublishIgnoreCommand,
    PublishIgnoreError,
    PublishIgnoreBinding,
    PublishIgnoreQuery,
)
from agentclaw.community.core.bot_collaborator.collaborator_service_protocol import (
    CollaboratorServiceProtocol,
)
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.devices import (
    DeviceBindingRepository,
)
from agentclaw.community.core.runtime_binding.service import RuntimeBindingResolutionService
from agentclaw.community.core.runtime_binding.models import (
    RuntimeBindingRequest, RuntimeBindingTarget,
)
from agentclaw.community.core.runtime_binding.errors import RuntimeBindingResolutionError
from agentclaw.community.core.engine_runtime.errors import EngineStageNotLiveError
from agentclaw.community.plugin_api.publish_ignore_runtime import PublishIgnoreRuntime
from agentclaw.community.core.workspace.path_factory import get_bot_dir
from agentclaw.community.core.repository.protocols.identity import UserListRepositoryProtocol
from agentclaw.community.core.service_bot.services.runtime_artifact_policy import resolve_runtime_artifacts
from agentclaw.community.core.repository.protocols.publishing import BotPublishRepositoryProtocol
from agentclaw.community.log import get_logger

logger = get_logger()


class PublishIgnoreService:
    def __init__(
        self,
        bots: BotRepository,
        runtime_bindings: RuntimeBindingResolutionService,
        bindings: DeviceBindingRepository,
        permissions: CollaboratorServiceProtocol,
        runtime: PublishIgnoreRuntime,
        env: str,
        publishes: BotPublishRepositoryProtocol | None = None,
        users: UserListRepositoryProtocol | None = None,
    ):
        self.publishes = publishes
        self.users = users
        self.bots, self.runtime_bindings, self.bindings = bots, runtime_bindings, bindings
        self.permissions, self.runtime, self.env = permissions, runtime, env

    async def change(
        self, command: PublishIgnoreCommand, operator_id: str, *, is_admin: bool
    ) -> dict[str, Any]:
        started = monotonic()
        fields = {
            **asdict(command),
            "operator_id": operator_id,
            "system": "backend",
            "direction": "inbound",
            "method": "POST",
            "route": "/api/service-bot/publish/ops/publish-ignore",
            "elapsed_ms": 0,
        }
        logger.info("backend.publish_ignore.request %s", fields)
        try:
            result = await self._change(command, operator_id, is_admin)
            logger.info(
                "backend.publish_ignore.response %s",
                {**fields, **result, "elapsed_ms": int((monotonic() - started) * 1000)},
            )
            return result
        except Exception as exc:
            logger.warning(
                "backend.publish_ignore.failure %s",
                {
                    **fields,
                    "error_type": type(exc).__name__,
                    "code": exc.code
                    if isinstance(exc, PublishIgnoreError)
                    else "operation_failed",
                    "elapsed_ms": int((monotonic() - started) * 1000),
                },
            )
            raise

    async def _change(self, command, operator_id, is_admin):
        runtime_binding, targets, _ = await self._resolve_targets(command, operator_id, is_admin)
        results = []
        for target in targets:
            results.append(
                await self.runtime.change(runtime_binding, target, command, operator_id)
            )
        return {
            "success": all(r["status"] in {"changed", "unchanged"} for r in results),
            "scope": "current_instances",
            "results": results,
            "request_id": command.request_id,
        }

    async def query(
        self, query: PublishIgnoreQuery, operator_id: str, *, is_admin: bool,
    ) -> dict[str, Any]:
        started = monotonic()
        fields = {
            **asdict(query), "operator_id": operator_id, "system": "backend",
            "direction": "inbound", "method": "GET",
            "route": "/api/service-bot/publish/ops/publish-ignore", "elapsed_ms": 0,
        }
        logger.info("backend.publish_ignore.query_request %s", fields)
        try:
            binding, targets, _ = await self._resolve_targets(query, operator_id, is_admin)
            results = [
                await self.runtime.query(binding, target, query, operator_id)
                for target in targets
            ]
            result = {
                "success": all(r["status"] == "success" for r in results),
                "scope": "current_instances", "results": results,
                "request_id": query.request_id,
            }
            log_results = []
            for snapshot in results:
                log_snapshot = dict(snapshot)
                if sum(len(path.encode("utf-8")) for path in snapshot.get("paths", [])) > 4096:
                    log_snapshot.pop("paths")
                    log_snapshot["paths_omitted"] = True
                log_results.append(log_snapshot)
            logger.info("backend.publish_ignore.query_response %s", {
                **fields, **result, "results": log_results,
                "elapsed_ms": int((monotonic() - started) * 1000),
            })
            return result
        except Exception as exc:
            # COSEC: upstream exception messages may contain connection credentials.
            logger.warning("backend.publish_ignore.query_failure %s", {
                **fields, "error_type": type(exc).__name__,
                "code": exc.code if isinstance(exc, PublishIgnoreError) else "operation_failed",
                "elapsed_ms": int((monotonic() - started) * 1000),
            })
            raise

    async def _resolve_targets(self, command, operator_id, is_admin):
        if not operator_id or operator_id == "anonymous":
            raise PublishIgnoreError("permission_denied")
        bot = await asyncio.to_thread(
            self.bots.get_by_id_and_entity, command.bot_id, command.entity_id
        )
        if not bot:
            raise PublishIgnoreError("bot_not_found")
        # COSEC: entity is a lookup key, never proof of mutation permission.
        if not is_admin:
            level = await asyncio.to_thread(
                self.permissions.get_operable_permission_level,
                bot=bot,
                user_id=operator_id,
                env=self.env,
            )
            if level < PermissionLevel.ADMIN:
                raise PublishIgnoreError("permission_denied")
        if bot.get("bot_type") != "service":
            raise PublishIgnoreError("not_service_bot")
        try:
            resolved = await asyncio.to_thread(
                self.runtime_bindings.resolve,
                RuntimeBindingRequest(
                    bot_id=command.bot_id, owner_id=bot["owner_id"],
                    actor_user_id=operator_id, stage=command.stage,
                    environment=self.env, target=RuntimeBindingTarget.CALLER_SERVICE,
                ),
            )
        except (RuntimeBindingResolutionError, EngineStageNotLiveError) as exc:
            raise PublishIgnoreError("stage_not_bound") from exc
        binding = await asyncio.to_thread(self.bindings.get_by_id, resolved.binding_id)
        if not binding:
            raise PublishIgnoreError("binding_conflict")
        if binding.device_provider not in {"baas", "arca"}:
            raise PublishIgnoreError("unsupported_provider")
        runtime_binding = PublishIgnoreBinding(
            binding.id, binding.device_provider, binding.device_id
        )
        targets = await self.runtime.targets(runtime_binding)
        if not targets:
            raise PublishIgnoreError("no_current_instances")
        return runtime_binding, targets, bot

    async def draft_symlinks(self, query, policy, operator_id, *, progress):
        binding, targets, _ = await self._resolve_targets(query, operator_id, False)
        if policy.engine not in {"openclaw", "claude_code"}:
            raise PublishIgnoreError("unsupported_engine")
        draft = replace(query, stage="draft")
        try:
            source, replicas, bot = await self._resolve_targets(draft, operator_id, False)
        except PublishIgnoreError as exc:
            if exc.code in {"stage_not_bound", "no_current_instances"}:
                raise PublishIgnoreError("draft_unavailable") from exc
            raise
        # Match the build's server-owned owner/environment allowlist, never the caller.
        enabled = self.users is not None and await asyncio.to_thread(
            resolve_runtime_artifacts, self.users, bot_id=query.bot_id,
            entity_id=bot.get("entity_id", ""), env=self.env,
        )
        policy = replace(policy, include_runtime_artifacts=enabled)
        paths, cli_paths = set(), set()
        for replica in replicas:
            manifest = await self.runtime.draft_paths(source, replica, draft, operator_id, policy)
            paths.update(manifest["paths"])
            if enabled:
                cli_paths.update(manifest["cli_paths"])
            if len(paths) + len(cli_paths) > 50000:
                raise PublishIgnoreError("artifact_too_large")
        progress.extend({"status": "pending"} for _ in targets)
        return await self._scan(binding, targets, query, operator_id, policy.engine,
                                sorted(paths), sorted(cli_paths), progress, None)

    async def symlinks(self, query, version, operator_id, *, is_admin, progress=None):
        binding, targets, bot = await self._resolve_targets(query, operator_id, is_admin)
        # A precheck can time out before gather returns. Keep its completed
        # slots visible to the caller without intercepting cancellation.
        if progress is not None:
            progress.extend({"status": "pending"} for _ in targets)
        if not self.publishes:
            raise PublishIgnoreError("artifact_unavailable")
        publication = await asyncio.to_thread(
            self.publishes.get_by_source_bot_and_version, bot["id"], version, self.env
        )
        ext = publication.ext if publication else None
        if not ext or not ext.get("migration_path") or not ext.get("build_target_path"):
            raise PublishIgnoreError("artifact_unavailable")
        engine = Path(ext["build_target_path"]).name
        if engine not in {"openclaw", "claude_code"}:
            raise PublishIgnoreError("unsupported_engine")
        root = get_bot_dir(bot["entity_id"], bot["bot_id"], bot.get("entity_type", "staff"))
        # COSEC: do not accept a directory supplied by the caller or follow a stored pointer.
        if root / str(version) / engine != Path(ext["build_target_path"]):
            raise PublishIgnoreError("artifact_mismatch")
        paths, cli_paths = await asyncio.to_thread(_artifact_paths, root, version, engine)
        return await self._scan(binding, targets, query, operator_id, engine, paths, cli_paths, progress, version)

    async def _scan(self, binding, targets, query, operator_id, engine, paths, cli_paths, progress, version):
        slots = asyncio.Semaphore(2)

        async def scan(index, target):
            async with slots:
                row = await self.runtime.symlinks(binding, target, query, operator_id, engine, paths, cli_paths)
                if progress is not None:
                    progress[index] = row
                return row

        results = await asyncio.gather(*(scan(i, target) for i, target in enumerate(targets)))
        success = all(result["status"] == "success" for result in results)
        logger.info("publish_symlinks.checked request_id=%s version=%s targets=%d paths=%d success=%s",
                    query.request_id, version, len(targets), len(paths), success)
        return {"success": success, "version": version, "request_id": query.request_id, "results": results}


def _artifact_paths(root: Path, version: int, engine: str) -> tuple[list[str], list[str]]:
    """Read the frozen build (including build ignores), never the mutable draft."""
    paths = []
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    replaced = {"workspace/skills", "workspace/skills-pool"}
    if engine == "claude_code":
        replaced.add("claude/skills")

    def collect(fd, prefix):
        with os.scandir(fd) as entries:
            for entry in entries:
                path = prefix + entry.name
                # The runtime manages this link. Keep checking its parent directories.
                if path == "workspace/config/mcporter.json":
                    logger.debug("publish_symlinks.skip_managed_mcporter version=%s", version)
                    continue
                if len(paths) >= 50000:
                    raise PublishIgnoreError("artifact_too_large")
                paths.append(path)
                # The installer replaces managed Skill children before merging.
                if path not in replaced and entry.is_dir(follow_symlinks=False):
                    child = os.open(entry.name, flags, dir_fd=fd)
                    try:
                        collect(child, path + "/")
                    finally:
                        os.close(child)

    with ExitStack() as stack:
        def directory(name, parent=None):
            fd = os.open(name, flags, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        version_fd = directory(str(version), directory(root))
        collect(directory(engine, version_fd), "")
        if not paths:
            raise PublishIgnoreError("empty_artifact")
        main_count = len(paths)
        try:
            cli = directory("bin", directory(".local", version_fd))
        except FileNotFoundError:
            pass
        else:
            collect(cli, ".local/bin/")
    return paths[:main_count], paths[main_count:]
