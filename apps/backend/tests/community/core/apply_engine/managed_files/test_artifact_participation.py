"""Compile → materialize → artifact ownership preserves omitted file targets."""

import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from agentclaw.community.core.apply_engine.constructs import Category
from agentclaw.community.core.apply_engine.delivery import TeclawPlatformDelivery
from agentclaw.community.core.apply_engine.declared_state import artifact_categories_for
from agentclaw.community.core.apply_engine.redeliver import TeclawRedeliver
from agentclaw.community.core.apply_engine.managed_files.ports import (
    PlatformIdentity,
    PlatformResource,
)
from agentclaw.community.core.apply_engine.managed_files.reader import (
    ManagedFilesComposeReader,
)
from agentclaw.community.core.apply_engine.managed_files.store import CATEGORY_RESOURCES
from agentclaw.community.core.apply_engine.materialisers.identity import (
    IdentityMaterialiser,
)
from agentclaw.community.core.apply_engine.materialisers.resources import (
    ResourcesMaterialiser,
)
from agentclaw.community.core.apply_engine.orchestrator import ApplyOrchestrator
from agentclaw.community.core.apply_engine.order import ApplyStep
from agentclaw.community.core.apply_engine.outcomes import ApplyReport, ApplyStatus
from agentclaw.community.core.bot_config_manifest.binding import (
    bound_manifest_state,
    manifest_digest,
)
from agentclaw.community.core.bot_config_manifest.services.config_manifest_service import (
    BotConfigManifestService,
)
from agentclaw.community.core.config_compose.models import (
    ComposeOccasion,
    ComposeRequest,
)
from tests.community.core.apply_engine._resource_fakes import resource_rows_for
from tests.community.core.bot_config_manifest.compiler.test_compile import _compiler
from tests.community.core.config_compose.test_collector import _collector
from tests.community.core.config_compose.test_ownership import _composer, _skills_svc

from .test_store_ports import _ctx, _store, _SCOPE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "occasion", [ComposeOccasion.MANIFEST_APPLY, ComposeOccasion.PROVISION]
)
@pytest.mark.parametrize(
    "manifest",
    [
        {},
        {"identity": [{"type": "AGENTS.md", "content": "new"}]},
        {"capabilities": {"mcp": []}},
        {"capabilities": {}},
        {"capabilities": {"skills": []}},
        {"identity": []},
        {"resources": []},
    ],
)
async def test_artifact_owns_only_declared_file_targets(manifest, occasion):
    document = json.dumps({"schema_version": 1, "manifest": manifest})
    store, _ = _store()
    identity = PlatformIdentity(store)
    for name in ("RULES.md", "IDENTITY.md", "MEMORY.md"):
        await identity.update_bot_file("staff", "u_owner", "b_1", name, name, "u_owner")
    store.put(
        _SCOPE,
        category=CATEGORY_RESOURCES,
        name="notes.txt",
        rel_path="workspace/notes.txt",
        content=b"runtime",
    )
    compiler, content = _compiler(document)
    ctx = _ctx()
    compiled = await compiler.compile(
        ctx, bound_manifest_state(manifest_digest(document))
    )
    # The actual file writers execute; capability-only declarations deliberately
    # have no file writer and therefore cannot touch these regions.
    resources = PlatformResource(store)
    orchestrator = ApplyOrchestrator(
        {
            Category.IDENTITY: IdentityMaterialiser(identity, content),
            Category.RESOURCES: ResourcesMaterialiser(
                resources, content, resource_rows_for()[0]
            ),
        },
        steps=lambda _: (
            ApplyStep(Category.IDENTITY, 1),
            ApplyStep(Category.RESOURCES, 1),
        ),
    )
    report = await orchestrator.apply(
        ctx,
        compiled.state,
        apply_id="file-targets",
        trigger="explicit",
        started_at=datetime.now(timezone.utc),
    )
    assert report.status is ApplyStatus.SUCCEEDED
    source = BotConfigManifestService(
        SimpleNamespace(get=lambda **_: SimpleNamespace(document=document)),
        lambda: None,
    )
    reader = ManagedFilesComposeReader(
        store=store, declared_state_provider=lambda: source
    )
    collector = _collector(
        skill_set_service=_skills_svc([]), managed_files_reader=reader
    )
    composer = _composer(collector)
    artifact = composer.compose(
        ComposeRequest(
            entity_id="entity",
            bot_id="b_1",
            user_id="u_owner",
            engine_type="teclaw",
            occasion=occasion,
            artifact_categories=artifact_categories_for(compiled.state)
            if occasion is ComposeOccasion.MANIFEST_APPLY
            else None,
        )
    )
    assert artifact.ownership["identity_files"] == (
        "platform" if "identity" in manifest else "engine"
    )
    assert artifact.ownership["resources"] == (
        "platform" if "resources" in manifest else "engine"
    )
    assert artifact.ownership["skills"] == (
        "platform" if "skills" in manifest.get("capabilities", {}) else "engine"
    )
    if occasion is ComposeOccasion.MANIFEST_APPLY and report.categories:
        from tests.community.core.devices.test_teclaw_device_sync import _make_service

        service, mocks = _make_service(
            composer_provider=lambda: composer,
            bot_id="b_1",
            owner_id="u_owner",
            entity_id="entity",
        )
        redeliver = TeclawRedeliver(
            resolve=lambda *_: object(),
            dispatch=lambda _: service,
            not_bound=LookupError,
        )
        strategy = TeclawPlatformDelivery(ports=lambda: None, redeliver=redeliver)
        # Stored declarations are irrelevant to this closing delivery.
        source.declared_categories = lambda **_: (_ for _ in ()).throw(
            AssertionError("must use compiled participation")
        )
        assert (
            await strategy.finish(
                replace(
                    ctx, artifact_categories=artifact_categories_for(compiled.state)
                ),
                report,
            )
            is None
        )
        delivered = mocks["http_client"].post.call_args.kwargs["json"]["bot_config"]
        assert delivered["ownership"] == artifact.ownership
    if "identity" in manifest:
        names = {ref.name for ref in artifact.identity_files}
        assert names == {"IDENTITY.md", "MEMORY.md"} | (
            {"AGENTS.md"} if manifest["identity"] else set()
        )
    else:
        assert artifact.identity_files == []
        assert {
            f.name
            for f in reader.identity_files(
                ComposeRequest(
                    entity_id="entity",
                    bot_id="b_1",
                    user_id="u_owner",
                    engine_type="teclaw",
                )
            )
        } == {"RULES.md", "IDENTITY.md", "MEMORY.md"}
    if "resources" in manifest:
        assert artifact.resources == []  # explicit [] owns and clears the target
        assert store.list(_SCOPE, category=CATEGORY_RESOURCES) == []
    else:
        assert artifact.resources == []  # engine ownership preserves runtime bytes
        assert (
            store.read(store.list(_SCOPE, category=CATEGORY_RESOURCES)[0]) == b"runtime"
        )


@pytest.mark.asyncio
async def test_empty_apply_does_not_redeliver_any_artifact():
    async def forbidden(_ctx):
        raise AssertionError(
            "an apply without participating categories must not redeliver"
        )

    strategy = TeclawPlatformDelivery(ports=lambda: None, redeliver=forbidden)
    report = ApplyReport(
        apply_id="empty",
        bot_id="b_1",
        trigger="explicit",
        status=ApplyStatus.SUCCEEDED,
        started_at=datetime.now(timezone.utc),
    )
    assert await strategy.finish(_ctx(), report) is None


def test_provision_reads_one_declaration_for_all_category_decisions():
    reads = []

    def get(**kwargs):
        reads.append(kwargs)
        return SimpleNamespace(
            document='{"schema_version":1,"manifest":{"identity":[]}}'
        )

    source = BotConfigManifestService(SimpleNamespace(get=get), lambda: None)
    store, _ = _store()
    reader = ManagedFilesComposeReader(
        store=store, declared_state_provider=lambda: source
    )
    req = ComposeRequest(
        entity_id="entity",
        bot_id="b_1",
        user_id="u_owner",
        engine_type="teclaw",
        occasion=ComposeOccasion.PROVISION,
    )
    assert reader.platform_owns(req, "identity_files")
    assert not reader.platform_owns(req, "resources")
    assert not reader.platform_owns(req, "skills")
    assert len(reads) == 1


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        ("schema_version: 1\nmanifest: null\n", frozenset()),
        ("schema_version: 1\nmanifest:\n  skills: []\n", frozenset({"skills"})),
        (
            "schema_version: 1\nmanifest:\n  skill_sets: []\n",
            frozenset({"skills"}),
        ),
    ],
)
def test_declared_categories_handles_null_manifest_and_legacy_flat_capabilities(
    document, expected
):
    repo = SimpleNamespace(get=lambda **_: SimpleNamespace(document=document))
    source = BotConfigManifestService(repo, lambda: None)
    assert source.declared_categories(entity_id="entity", bot_id="b_1") == expected
