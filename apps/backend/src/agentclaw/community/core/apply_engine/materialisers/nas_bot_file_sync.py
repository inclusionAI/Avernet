"""A NAS-rsync ``BotFileSyncPort`` — the openclaw family's workspace convergence.

The NAS-rsync family (``openclaw`` today, and the engines that share its
storage model: ``claude_code``, ``deepseek_harness``, ``hermes``) keeps a bot's
workspace on the NAS merge area (``/home/admin/.merge_nas/<storage_id>/.<engine>``).
A copy converges the source bot's tree onto the destination's by ``sudo rsync``
— the same primitive publish's ``_migrate_bot_instance`` uses, over the same
``get_bot_nas_dir`` paths, reading the system-level excludes off the same
``EngineBuildPlan.rsync_excludes`` the publish chain reads. That is the whole
point: one source of truth for *what a workspace sync looks like*, not a second
shipping of it for copy.

The port is engine-generic *within the family*: the engine root name and the
system excludes both come off the resolved build plan, so registering the same
strategy under a family member's engine_type is all the wiring a new NAS-rsync
engine needs. Fastdisk engines and teclaw live on different storage models and
have their own strategies (or the noop refusal, until they land). **The port
does not know which engines are in its family** — the registry resolving to it
is what says an engine runs NAS-rsync, and the W8 rule that a materialiser
never branches on an engine string is why it must not. The sandbox registry
refusing an unknown engine at ``resolve`` is the gate that keeps the same
strategy off a non-NAS engine the root did not register.

What the port does **not** touch: the content store, or any per-file fetch. A
sync is a path-to-path move; the destination's resource rows are reconciled by
whatever the engine's storage model already does.

The rsync runs as ``sudo`` (the publish migration's own privilege) and lands
files ``--chown=1000:1000``: the NAS merge area holds sandbox-owned files
(uid 1000 / mode 0600), and the destination container runs as uid 1000, so an
un-chowned ``sudo`` write would leave root-owned files the container cannot
read — the same reason publish's restore path chowns.
"""
from __future__ import annotations

import subprocess
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Callable

from agentclaw.community.core.repository.protocols.bot.bot import BotRepository
from agentclaw.community.core.repository.protocols.skills_pool import SkillsPoolLayoutRepositoryProtocol
from agentclaw.community.core.skill_center.services.runtime_layout_probe import LAYOUT_CONTRACT_VERSION
from agentclaw.community.core.skills_pool.types import (
    BotSkillLayoutScope,
    BotSkillLayoutState,
    SkillLayout,
    SkillLayoutPhase,
    is_pool_native_state,
)
from agentclaw.community.core.workspace.engine_sandbox import (
    EngineBuildPlan,
    EngineSandboxRegistry,
)
from agentclaw.community.core.workspace.path_factory import WorkspacePathFactory
from agentclaw.community.log import get_logger
from agentclaw.community.core.ports.bot_file_sync_port import (
    BotFileSyncPort,
    BotFileSyncResult,
    BotFileSyncTarget,
)

logger = get_logger()

#: A failed sync never reaches the apply report as raw stderr. The one composed
#: reason the materialiser can stamp on an entry failure — the same discipline
#: the resources materialiser holds (no transport text, ever).
_SYNC_FAILED_REASON = "bot workspace sync failed"

# The uid:gid a NAS merge-area file belongs to: the container runs as uid 1000,
# so files a ``sudo`` rsync writes must be chowned back to it, or the container
# cannot read its own workspace. Mirrors publish's restore path (``--chown``).
_CHOWN = "1000:1000"

#: Copy-only rsync excludes — entries the copy convergence drops that publish's
#: own ``_migrate_bot_instance`` path must not. ``.bcs/`` holds BCS coordination
#: state (``session.json``: the bot's BCS session/token registration) bound to
#: the source instance; cloning it onto a fresh bot would alias another bot's
#: BCS identity. Deliberately kept here rather than on the shared
#: ``EngineBuildPlan.rsync_excludes`` so publish keeps its current behaviour —
#: only the copy tree (this port) skips it.
_COPY_ONLY_RSYNC_EXCLUDES = (".bcs/",)


def _eligible(state: BotSkillLayoutState, *, destination: bool, engine: str) -> bool:
    if state.active_layout is SkillLayout.LEGACY:
        return state.phase is SkillLayoutPhase.LEGACY_ACTIVE and not state.data_plane_cutover_committed
    return state.active_layout is SkillLayout.POOL and (
        state.phase is SkillLayoutPhase.POOL_ACTIVE
        or (
            destination and state.phase is SkillLayoutPhase.POOL_INITIALIZING
            and is_pool_native_state(
                state, layout_contract_version=LAYOUT_CONTRACT_VERSION, engine_type=engine,
            )
        )
    )


def _workspace_filters(
    plan: EngineBuildPlan, target: SkillLayout, separate_local_store: bool, cross_layout: bool,
) -> list[str]:
    skills = plan.skill_sync
    protected = list(skills.runtime_excludes)
    if cross_layout:
        protected.extend((skills.legacy_root, skills.pool_root, plan.skill_source_relpath))
    elif target is SkillLayout.LEGACY:
        protected.append(skills.pool_root)
    elif separate_local_store:
        protected.append(f"{skills.pool_root}/{skills.local_name}")
    # Hide on sender AND protect on receiver before any receiver-deletable rule
    # can match. Explicit H/P + H/R rules avoid ``--delete-excluded``, which BSD
    # openrsync treats as overriding ``--filter=P``.
    filters = [
        f"--filter={side} /{rule}"
        for rule in dict.fromkeys(protected) for side in ("H", "P")
    ]
    if target is SkillLayout.POOL and not cross_layout:
        filters.append(f"--filter=H /{skills.legacy_root}/{skills.local_name}")
        filters.append(f"--filter=R /{skills.legacy_root}/{skills.local_name}")
    return filters


def _deleted_exclude_filters(rules: tuple[str, ...]) -> list[str]:
    return [
        f"--filter={side} {rule}"
        for rule in dict.fromkeys(rules) for side in ("H", "R")
    ]


def _local_store_excludes(
    plan: EngineBuildPlan, source_root: str, excludes: tuple[str, ...],
) -> tuple[bool, list[str]]:
    local = plan.skill_sync.local_name
    src_rel = PurePosixPath(source_root)
    ws_sub = PurePosixPath(plan.workspace_subdir)
    store_rel = src_rel.relative_to(ws_sub) if src_rel.is_relative_to(ws_sub) else src_rel
    local_rel = store_rel / local
    filters: list[str] = []
    for rule in excludes:
        path = PurePosixPath(rule)
        if path == store_rel or path == local_rel:
            return True, []
        if path.is_relative_to(local_rel):
            rel = path.relative_to(store_rel)
            filters.extend((f"--filter=H /{rel}", f"--filter=R /{rel}"))
    return False, filters


def _store_baseline(plan: EngineBuildPlan, source_root: str, dest_root: str) -> tuple[str, ...]:
    """Rebase engine rules without turning engine-root exclusions into store exclusions."""
    local = plan.skill_sync.local_name
    prefixes = tuple(f"{root}/{local}/" for root in (source_root, dest_root))
    names = {PurePosixPath(root).name for root in (source_root, dest_root)}
    rules = []
    for rule in (*plan.rsync_excludes, *_COPY_ONLY_RSYNC_EXCLUDES):
        path = rule.removeprefix("/")
        if path.rstrip("/") == local:
            continue
        head, _, relative = path.partition("/")
        if path.startswith(prefixes):
            rules.append(f"/{local}/" + path.split(f"/{local}/", 1)[1])
        elif rule.startswith("/"):
            continue
        elif "/" not in rule.rstrip("/"):
            rules.append(rule)
        elif head in names:
            if relative.startswith((f"{local}/", "*/")):
                rules.append(f"/{relative}")
        elif not path.startswith(f"{plan.workspace_subdir}/"):
            rules.append(rule)
    return tuple(rules)


def _validate_store_args(store: Path, local: str) -> list[str]:
    args = ["!", "-L", str(store.parent)]
    for path in (str(store), str(store / local)):
        args.extend(("-a", "!", "-L", path, "-a", "(", "!", "-e", path, "-o", "-d", path, ")"))
    return args


def _local_store_command(
    plan: EngineBuildPlan, sources: list[str], target: Path, filters: list[str],
) -> list[str]:
    # Select only the real store directory. ``--exclude=/*`` without
    # ``--delete-excluded`` protects all siblings (markers, mounts) during
    # ``--delete``, while an empty fallback ``skills-local/`` source guarantees
    # rsync descends into the destination store and prunes stale packages even
    # when the source bot never created ``skills-local``.
    local = plan.skill_sync.local_name
    return [
        "sudo", "rsync", "-av", "--no-devices", "--no-specials",
        "--delete", f"--chown={_CHOWN}",
        f"--include=/{local}/", "--exclude=/*",
        *filters,
        f"--include=/{local}/***",
        *sources, f"{target}/",
    ]


class NasBotFileSyncPort(BotFileSyncPort):
    """Converge a source bot's NAS workspace onto the destination's via rsync.

    Constructed by the composition root with the collaborator singletons the
    strategy needs — ``bot_repo`` to read the source bot's record, the
    ``sandbox_registry`` to resolve the engine's build plan (root name + system
    excludes), the ``path_factory`` for the NAS paths, and a ``run_command``
    callable that wraps ``subprocess`` (logging + error translation, the same
    shape publish's ``_run_local_command`` has). Construction holds no device
    graph and runs no command, so the thunk-at-boot discipline is kept.
    """

    def __init__(
        self,
        bot_repo: BotRepository,
        layouts: SkillsPoolLayoutRepositoryProtocol,
        sandbox_registry: EngineSandboxRegistry,
        path_factory: WorkspacePathFactory,
        run_command: Callable[..., subprocess.CompletedProcess],
        env: str,
    ) -> None:
        self._layouts = layouts
        self._bot_repo = bot_repo
        self._sandbox_registry = sandbox_registry
        self._path_factory = path_factory
        self._run_command = run_command
        self._env = env

    async def sync(
        self,
        *,
        target: BotFileSyncTarget,
        source_bot_id: str,
        source_owner_id: str,
        path: str,
        excludes: tuple[str, ...],
    ) -> BotFileSyncResult:
        """Converge the source bot's workspace tree onto the destination's."""
        # The literal ``path`` the copy serializer wrote (``workspace/``) is a
        # declared constant; the engine root is the real thing the strategy
        # syncs, so it is read off the build plan and ``path`` is unused here.
        del path

        engine_type = target.engine_type
        # Scope the lookup to the source owner: bot IDs are not globally unique.
        try:
            source = self._bot_repo.get_by_id_and_owner(source_bot_id, source_owner_id)
        except Exception:  # noqa: BLE001 — composed, never raw in the report
            logger.exception(
                "bot_file_sync.source_lookup_failed source_bot_id=%s engine=%s",
                source_bot_id, engine_type,
            )
            return BotFileSyncResult(ok=False, reason=_SYNC_FAILED_REASON)
        if source is None:
            return BotFileSyncResult(ok=False, reason="source bot not found")

        source_engine = source.get("active_engine") or source.get("engine_type")
        if source_engine != engine_type:
            # Copy preserves the source's engine onto a fresh bot of the same
            # engine; an unmatched pair is dirty data or a future cross-engine
            # feature this strategy does not serve.
            return BotFileSyncResult(
                ok=False, reason="cross-engine file sync is not supported"
            )

        # v1 same-env only: the source bot's NAS storage id keys on its env, and
        # ``get_current_env`` reads the *process* env. A source in another env
        # would resolve to a path that is not its own.
        if (source.get("env") or self._env) != target.env:
            return BotFileSyncResult(
                ok=False, reason="cross-env bot file sync is not supported"
            )

        try:
            build_plan = self._sandbox_registry.resolve(engine_type).get_build_plan(
                bot=source
            )
        except Exception:  # noqa: BLE001 — composed reason, never raw in report
            logger.exception(
                "bot_file_sync.resolve_build_plan_failed source_bot_id=%s engine=%s",
                source_bot_id, engine_type,
            )
            return BotFileSyncResult(ok=False, reason=_SYNC_FAILED_REASON)

        src_entity = source.get("entity_id") or source.get("owner_id") or ""
        src_type = source.get("entity_type") or "staff"
        try:
            src = self._layouts.get(BotSkillLayoutScope(target.env, src_entity, source_bot_id))
            dst = self._layouts.get(BotSkillLayoutScope(target.env, target.entity_id, target.bot_id))
        except Exception:
            logger.exception("bot_file_sync.layout_lookup_failed")
            return BotFileSyncResult(ok=False, reason="skill layout unavailable")
        for role, state in (("source", src), ("target", dst)):
            if not _eligible(state, destination=role == "target", engine=engine_type):
                return BotFileSyncResult(
                    ok=False, reason=f"{role} skill layout not ready: {state.phase.value}",
                )

        cross_layout = src.active_layout != dst.active_layout
        separate_local_store = cross_layout or dst.active_layout is SkillLayout.POOL
        filters = _workspace_filters(build_plan, dst.active_layout, separate_local_store, cross_layout)
        source_path = self._path_factory.get_bot_nas_dir(
            src_entity, source_bot_id, engine_type, src_type
        ) / build_plan.source_root_name
        target_path = self._path_factory.get_bot_nas_dir(
            target.entity_id, target.bot_id, engine_type, target.entity_type
        ) / build_plan.source_root_name

        # No pre-flight ``exists()`` / ``mkdir()`` here: ``.merge_nas`` workspaces
        # are root-owned (the sandbox's own mount), so an ``os.stat`` /
        # ``mkdir`` from the backend's admin user raises ``PermissionError``
        # *before* rsync runs — the same paths publish's
        # ``_migrate_bot_instance`` reads, and the reason it skips the stat too.
        # rsync runs under ``sudo`` and reads/writes through the root-owned tree;
        # it creates the target directory on demand, and a missing source is a
        # clean non-zero rsync exit caught below — translated to
        # ``_SYNC_FAILED_REASON``, never a raw exception in the report.
        deleted_excludes = (
            *build_plan.rsync_excludes,
            *_COPY_ONLY_RSYNC_EXCLUDES,
            *(f"/{build_plan.workspace_subdir}/{rule}" for rule in excludes),
        )
        argv = [
            "sudo", "rsync", "-av",
            "--no-devices", "--no-specials",
            "--delete",
            f"--chown={_CHOWN}",
            *filters,
            # System baseline, copy-only (.bcs/), and workspace-anchored caller
            # excludes use explicit H + R filters: hidden from sender and
            # removable on receiver unless an earlier P rule protected the path.
            *_deleted_exclude_filters(deleted_excludes),
            f"{source_path}/",
            f"{target_path}/",
        ]
        logger.info(
            "bot_file_sync.sync source=%s target=%s excludes=%s",
            source_path, target_path, len(excludes),
        )
        logger.info(
            "bot_file_sync.rsync_argv cmd=%s", argv,
        )
        try:
            if not separate_local_store:
                self._run_command(
                    cmd=argv, command_name="rsync bot file sync", error_message=_SYNC_FAILED_REASON,
                )
                return BotFileSyncResult(ok=True)

            skills = build_plan.skill_sync
            source_root = skills.pool_root if src.active_layout is SkillLayout.POOL else skills.legacy_root
            dest_root = skills.pool_root if dst.active_layout is SkillLayout.POOL else skills.legacy_root
            source_store = source_path / source_root
            target_store = target_path / dest_root
            local = skills.local_name
            # rsync follows command-line directory symlinks even in archive
            # mode. Never address a redirected parent or local store as a root.
            self._run_command(
                cmd=[
                    "sudo", "test",
                    *_validate_store_args(source_store, local),
                    "-a", *_validate_store_args(target_store, local),
                ],
                command_name="validate local skill roots",
                error_message=_SYNC_FAILED_REASON,
            )
            whole_excluded, local_filters = _local_store_excludes(
                build_plan, source_root, excludes,
            )
            has_source_store = False
            if not whole_excluded:
                probe = self._run_command(
                    cmd=["sudo", "test", "-d", str(source_store)],
                    command_name="probe local skill root",
                    error_message=_SYNC_FAILED_REASON,
                    allowed_returncodes=(0, 1),
                )
                has_source_store = probe.returncode == 0
            baseline = _store_baseline(build_plan, source_root, dest_root)
            local_filters.extend(_deleted_exclude_filters(baseline))
            self._run_command(
                cmd=argv, command_name="rsync bot file sync", error_message=_SYNC_FAILED_REASON,
            )
            with TemporaryDirectory(prefix="agentclaw-empty-local-") as fallback:
                fallback_root = Path(fallback)
                (fallback_root / local).mkdir(mode=0o755)
                sources = (
                    [f"{source_store}/", f"{fallback_root}/"]
                    if has_source_store
                    else [f"{fallback_root}/"]
                )
                self._run_command(
                    cmd=_local_store_command(
                        build_plan, sources, target_store, local_filters,
                    ),
                    command_name="rsync local skill store",
                    error_message=_SYNC_FAILED_REASON,
                )
        except Exception:  # noqa: BLE001 — composed, never raw in the report
            logger.warning(
                "bot_file_sync.rsync_failed source=%s target=%s", source_path, target_path,
            )
            return BotFileSyncResult(ok=False, reason=_SYNC_FAILED_REASON)
        return BotFileSyncResult(ok=True)


__all__ = ["NasBotFileSyncPort"]
