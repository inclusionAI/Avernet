"""``ManifestCompiler``: the bot's stored document → a ``DesiredState``.

The one ``DesiredStateCompiler`` for ``MANIFEST_STATE`` (kind ``manifest``). Per compile it
re-reads and re-validates the stored document (capabilities resolve from the
bot's engine, which can change after a document is accepted), opens a
``CompileSession`` (budget, named sources, git baselines), compiles each
declared construct through its entry compiler in apply order, and closes the
session before answering — every byte worth keeping is in the content store
by then, the checkout trees are not.

A bot with no document compiles to ``DesiredState.EMPTY``: it applies
nothing and reports nothing applied, the same rule that makes an absent
document read as empty rather than a 404.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Collection, Mapping

from agentclaw.community.core.apply_engine.capabilities import Capabilities
from agentclaw.community.core.apply_engine.compiler import (
    Compiled,
    CompileRefused,
    DesiredStateCompiler,
    StateRef,
)
from agentclaw.community.core.apply_engine.constructs import (
    ApplyConstruct,
    Category,
    Section,
)
from agentclaw.community.core.apply_engine.desired_state import DesiredState
from agentclaw.community.core.apply_engine.context import ApplyContext
from agentclaw.community.core.apply_engine.outcomes import ApplyReport, ApplyStatus
from agentclaw.community.core.bot_config_manifest.sources.source_resolver import (
    DeclaredSourceResolver,
)
from agentclaw.community.core.bot_config_manifest.sources.source_session import (
    SourceSession,
)
from agentclaw.community.core.bot_config_manifest.bot_config_manifest_service_protocol import (
    BotConfigManifestServiceProtocol,
)
from agentclaw.community.core.bot_config_manifest.compiler.baselines import (
    BASELINE_HISTORY_APPLIES,
    last_resolutions,
)
from agentclaw.community.core.bot_config_manifest.compiler.declared import (
    declared_entries,
)
from agentclaw.community.core.bot_config_manifest.compiler.entries.cli_tools import (
    compile_cli_tools,
)
from agentclaw.community.core.bot_config_manifest.compiler.entries.engine_config import (
    compile_engine_config,
)
from agentclaw.community.core.bot_config_manifest.compiler.entries.bot_config import (
    compile_bot_config,
)
from agentclaw.community.core.bot_config_manifest.compiler.entries.identity import (
    compile_identity,
)
from agentclaw.community.core.bot_config_manifest.compiler.entries.resources import (
    compile_resources,
)
from agentclaw.community.core.bot_config_manifest.compiler.entries.script import (
    compile_script,
)
from agentclaw.community.core.bot_config_manifest.compiler.entries.capabilities import (
    compile_capabilities,
)
from agentclaw.community.core.bot_config_manifest.schema.skill_sets import (
    capability_input,
)
from agentclaw.community.core.bot_config_manifest.compiler.entries.bot_file_sync import (
    compile_bot_file_sync,
)
from agentclaw.community.core.bot_config_manifest.compiler.session import CompileSession
from agentclaw.community.core.bot_config_manifest.schema import ManifestValidationError
from agentclaw.community.core.bot_config_manifest.binding import (
    ManifestBindingMismatchError,
    expected_manifest_digest,
    verify_parsed_document,
)
from agentclaw.community.core.bot_config_manifest.fetch.git_source import (
    GitSourceClient,
)
from agentclaw.community.core.apply_engine.run.report_codec import report_from_payload
from agentclaw.community.core.content_store import ContentStoreProtocol
from agentclaw.community.core.repository.protocols.bot import (
    BotConfigManifestApplyRepositoryProtocol,
)
from agentclaw.community.core.skill_center.skill_package import SkillPackageValidator
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env

__all__ = ["ManifestCompiler"]


class ManifestCompiler(DesiredStateCompiler):
    """Compiles ``MANIFEST_STATE`` (kind ``manifest``): the bot's stored Manifest document."""

    def __init__(
        self,
        *,
        manifests: BotConfigManifestServiceProtocol,
        content: ContentStoreProtocol,
        resolver: DeclaredSourceResolver,
        validator: SkillPackageValidator,
        git_client_provider: Callable[[], GitSourceClient],
        applies: BotConfigManifestApplyRepositoryProtocol,
    ) -> None:
        self._manifests = manifests
        self._content = content
        self._resolver = resolver
        self._validator = validator
        self._git = git_client_provider
        self._applies = applies

    def check(self, ctx: ApplyContext, ref: StateRef) -> None:
        """Re-validate the stored document for the bot as it is now; raises ``ManifestValidationError``.

        Called for its exception: a document that cannot be applied is
        refused to the caller, before an apply id exists, exactly as it was
        when the run service validated here itself. Validity is relative to
        the bot, and the bot moves — the engine changed since the ``PUT``,
        or a construct's materialiser was withdrawn — so the ``PUT``'s own
        validation is not enough.
        """
        self._load_document(ctx, ref)

    async def compile(
        self,
        ctx: ApplyContext,
        ref: StateRef,
        *,
        only: Collection[ApplyConstruct] | None = None,
    ) -> Compiled:
        """The stored document's state; a document that does not validate is ``CompileRefused``.

        ``compile`` runs in the apply worker, after ``check`` accepted the
        document and an apply id was minted — the bot can have moved in
        between (its engine, a withdrawn materialiser) — and it is the dry
        run's front door, with no ``check`` before it; either way the
        refusal is a reason the report (or the caller) should carry, not an
        engine failure.
        """
        try:
            parsed = self._load_document(ctx, ref)
        except (ManifestValidationError, ManifestBindingMismatchError) as exc:
            raise CompileRefused(
                f"the stored document no longer validates for this bot: {exc}",
                domain_error=exc,
            ) from exc
        if parsed is None:
            return Compiled(DesiredState.EMPTY, ())
        return await self.compile_document(ctx, parsed, only=only)

    async def compile_submitted_document(
        self, ctx: ApplyContext, document: str
    ) -> Compiled:
        parsed = self._manifests.validate(
            document=document,
            active_engine=ctx.bot.get("active_engine"),
            bot_type=ctx.bot.get("bot_type"),
        ).parsed
        return await self.compile_document(ctx, parsed)

    async def compile_document(
        self,
        ctx: ApplyContext,
        parsed: Mapping[str, Any],
        *,
        only: Collection[ApplyConstruct] | None = None,
    ) -> Compiled:
        """Compile an already-parsed document (the stored one, or a caller's own, e.g. the creation preflight).

        ``only`` narrows the compile to the constructs a run will apply (a
        creation phase's half); the rest are left undeclared in the state, so
        the pre-container phase fetches nothing it cannot deliver.
        """
        session = CompileSession.open(
            ctx,
            source_session=SourceSession(
                sources=parsed.get("sources") or {},
                baselines=lambda: self._baselines(ctx),
                git=self._git(),
            ),
        )
        try:
            state = await self._state(session, parsed, only, ctx.capabilities)
            sources = tuple(session.source_session.resolution_records())
        finally:
            session.close()
        return Compiled(state, sources)

    async def _state(
        self,
        session: CompileSession,
        parsed: Mapping[str, Any],
        only: Collection[ApplyConstruct] | None,
        capabilities: Capabilities,
    ) -> DesiredState:
        def declared(construct: ApplyConstruct):
            if only is not None and construct not in only:
                return None
            return declared_entries(parsed, construct)

        script = declared(Section.SCRIPT)
        identity = declared(Category.IDENTITY)
        resources = declared(Category.RESOURCES)
        include_capabilities = (
            only is None or Category.CAPABILITIES in only
        ) and capabilities.supports(Category.CAPABILITIES)
        cli_tools = declared(Category.CLI_TOOLS)
        manifest = parsed.get("manifest")
        engine_config_declared = (
            (only is None or Category.ENGINE_CONFIG in only)
            and isinstance(manifest, Mapping)
            and "engine_config" in manifest
        )
        # ``bot_config`` is a mapping-valued Category like ``engine_config``:
        # its own gate, not the list categories' ``declared(construct)``, and
        # carries the whole kind mapping on one entry.
        bot_config_declared = (
            (only is None or Category.BOT_CONFIG in only)
            and isinstance(manifest, Mapping)
            and "bot_config" in manifest
        )
        # Compiled in apply order, so fetches happen in the order the report lists.
        kwargs = dict(resolver=self._resolver, content=self._content)
        return DesiredState(
            script=compile_script(session, script) if script is not None else None,
            identity=await compile_identity(session, identity, **kwargs)
            if identity is not None
            else None,
            resources=await compile_resources(session, resources, **kwargs)
            if resources is not None
            else None,
            # ``BOT_FILE_SYNC`` reclassifies the ``protocol: bot`` entries that sit
            # under ``manifest.resources``: the same raw entries, scanned by a
            # different compiler that owns a different convergence model. Reads
            # them as-is — no resolver/content, because the sync builds paths and
            # never fetches bytes through the content store.
            bot_file_sync=compile_bot_file_sync(session, resources)
            if resources is not None
            else None,
            capabilities=(
                await compile_capabilities(
                    session,
                    capability_input(manifest or {}),
                    validator=self._validator,
                    **kwargs,
                )
                if include_capabilities
                else None
            ),
            engine_config=compile_engine_config(manifest.get("engine_config"))
            if engine_config_declared
            else None,
            bot_config=compile_bot_config(manifest.get("bot_config"))
            if bot_config_declared
            else None,
            cli_tools=await compile_cli_tools(session, cli_tools, **kwargs)
            if cli_tools is not None
            else None,
        )

    def _load_document(self, ctx: ApplyContext, ref: StateRef) -> dict[str, Any] | None:
        """The stored document, re-validated, or ``None`` when there is none."""
        expected = expected_manifest_digest(ref)
        if expected is not None:
            if (
                ctx.env != get_current_env()
                or ctx.tenant != get_current_avernet_tenant()
            ):
                raise ManifestBindingMismatchError(
                    "bound Manifest execution scope does not match storage"
                )
        record = self._manifests.get(entity_id=ctx.entity_id, bot_id=ctx.bot_id)
        if record is None:
            if expected is not None:
                raise ManifestBindingMismatchError("bound Manifest document is missing")
            return None
        parsed = self._manifests.validate(
            document=record.document,
            active_engine=ctx.engine_type,
            bot_type=ctx.bot_type,
        ).parsed
        if expected is not None:
            verify_parsed_document(parsed, expected)
        return parsed

    def _baselines(self, ctx: ApplyContext) -> dict[tuple[str, str, str], str]:
        """Each git source's SHA as the bot's recent applies resolved it (W7)."""
        records = self._applies.recent(
            env=ctx.env,
            entity_id=ctx.entity_id,
            bot_id=ctx.bot_id,
            limit=BASELINE_HISTORY_APPLIES,
        )
        reports: list[ApplyReport] = []
        for record in records:
            payload = json.loads(record.report) if record.report else {}
            reports.append(
                report_from_payload(
                    payload, record=record, status=ApplyStatus(record.status)
                )
            )
        return last_resolutions(reports)
