"""Real compiler and materialisers retain populated areas unless explicitly cleared."""

from datetime import datetime

import pytest
import yaml

from agentclaw.community.core.apply_engine.constructs import Category, Section
from agentclaw.community.core.apply_engine.delivery import ArcaDelivery
from agentclaw.community.core.apply_engine.identity_files import DeviceIdentity
from agentclaw.community.core.apply_engine.materialisers.identity import (
    IdentityMaterialiser,
)
from agentclaw.community.core.apply_engine.materialisers.resources import (
    ResourcesMaterialiser,
)
from agentclaw.community.core.apply_engine.materialisers.script import (
    ScriptMaterialiser,
)
from agentclaw.community.core.apply_engine.materialisers.cli_tools import (
    CliToolsMaterialiser,
)
from agentclaw.community.core.apply_engine.orchestrator import ApplyOrchestrator
from tests.community.core.apply_engine._fakes import (
    FakeIdentityService,
    FakeResourceFileService,
    FakeStartupScriptService,
    make_context,
    resource_rows_for,
)
from tests.community.core.apply_engine.test_cli_tools_materialiser import (
    _Rig,
    _apply,
    _ctx,
    _entry,
)
from .test_compile import _compiler


async def apply_document(document, ctx, materialisers, compiler):
    state = (await compiler.compile_document(ctx, document)).state
    return await ApplyOrchestrator(
        materialisers, steps=ArcaDelivery(lambda: None).steps_for
    ).apply(
        ctx,
        state,
        apply_id="semantics",
        trigger="explicit",
        started_at=datetime.now(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["identity", "resources", "script", "cli_tools"])
@pytest.mark.parametrize("declared", [False, True])
async def test_populated_list_area_omitted_or_cleared(field, declared):
    compiler, content = _compiler(None)
    ctx = make_context(engine_type="openclaw")
    identity = FakeIdentityService(
        {"RULES.md": "rules", "MEMORY.md": "memory", "IDENTITY.md": "profile"}
    )
    resources = FakeResourceFileService(exists_paths={"old.txt", "MEMORY.md"})
    scripts = FakeStartupScriptService("echo old")
    tools = _Rig()
    # Seed a real CliToolService row and delivery before exercising the Manifest boundary.
    await _apply(tools.mat, _ctx(), [_entry()])
    materialisers = {
        Category.IDENTITY: IdentityMaterialiser(DeviceIdentity(identity), content),
        Category.RESOURCES: ResourcesMaterialiser(
            resources, content, resource_rows_for()[0]
        ),
        Section.SCRIPT: ScriptMaterialiser(scripts),
        Category.CLI_TOOLS: CliToolsMaterialiser(tools.service),
    }
    document = {"schema_version": 1, "manifest": {}}
    if declared:
        (document if field == "script" else document["manifest"])[field] = []
    if field == "cli_tools":
        ctx = _ctx()
    report = await apply_document(document, ctx, materialisers, compiler)
    assert report.status.value == "SUCCEEDED", report
    if not declared:
        assert report.categories == ()
    assert identity.files["MEMORY.md"] == "memory"
    assert identity.files["IDENTITY.md"] == "profile"
    assert identity.files["RULES.md"] == (
        "" if declared and field == "identity" else "rules"
    )
    assert scripts.body == ("" if declared and field == "script" else "echo old")
    assert resources.deleted == (
        ["old.txt"] if declared and field == "resources" else []
    )
    assert bool(tools.service.list(_tool_context(_ctx()))) is not (
        declared and field == "cli_tools"
    )


def _tool_context(ctx):
    from agentclaw.community.core.apply_engine.materialisers.cli_tools import (
        context_for,
    )

    return context_for(ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["skills", "mcp", "skill_sets"])
async def test_empty_capability_child_clears_only_that_populated_scope(field):
    from tests.community.core.apply_engine._capabilities_world import CapabilityWorld

    world = CapabilityWorld()
    world.shared("review", "review")
    compiler, _ = _compiler(None)
    initial = {
        "schema_version": 1,
        "manifest": {
            "capabilities": {
                "skills": [{"name": "review", "origin": "repo", "repo_path": "review"}],
                "mcp": [{"server_code": "mcp.explicit"}],
                "skill_sets": [
                    {"name": "team", "is_active": False, "skills": [], "mcp": []}
                ],
            }
        },
    }
    materialisers = {Category.CAPABILITIES: world.materialiser}
    report = await apply_document(initial, world.ctx, materialisers, compiler)
    assert report.status.value == "SUCCEEDED", report
    before = world.snapshot()
    report = await apply_document(
        {"schema_version": 1}, world.ctx, materialisers, compiler
    )
    assert report.categories == () and world.snapshot() == before
    report = await apply_document(
        yaml.safe_load(
            f"schema_version: 1\nmanifest:\n  capabilities:\n    {field}: []\n"
        ),
        world.ctx,
        materialisers,
        compiler,
    )
    assert report.status.value == "SUCCEEDED", report
    after = world.snapshot()
    assert bool(after.installed_skill_ids) is (field != "skills")
    assert bool(after.installed_mcp_codes) is (field != "mcp")
    assert bool([group for group in after.sets if not group.is_default]) is (
        field != "skill_sets"
    )
