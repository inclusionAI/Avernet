"""Validated Manifest declarations preserve omission independently for every area."""

import pytest
import yaml

from agentclaw.community.core.bot_config_manifest.bot_config_manifest_service_protocol import (
    MANIFEST_STATE,
)
from tests.community.core.apply_engine._fakes import make_context
from .test_compile import _compiler


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["identity", "resources", "cli_tools", "script"])
@pytest.mark.parametrize("declared", [False, True])
async def test_list_area_omitted_or_explicitly_empty(field, declared):
    document = {"schema_version": 1, "manifest": {}}
    if declared:
        (document if field == "script" else document["manifest"])[field] = []
    compiler, content = _compiler(yaml.safe_dump(document))
    state = (await compiler.compile(make_context(), MANIFEST_STATE)).state
    declaration = getattr(state, field)
    if declared:
        assert declaration is not None
        assert declaration.entries == () and declaration.failures == ()
    else:
        assert declaration is None
    assert state.bot_file_sync is None
    assert content.blobs == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "wrapped,field",
    [
        (wrapped, field)
        for wrapped in (False, True)
        for field in ("skills", "mcp", "skill_sets", "clis")
        if wrapped or field != "clis"
    ],
)
async def test_capability_empty_child_leaves_all_omitted_siblings_unmanaged(
    wrapped, field
):
    for target in ({}, {field: []}):
        manifest = {"capabilities": target} if wrapped else target
        compiler, _ = _compiler(
            yaml.safe_dump({"schema_version": 1, "manifest": manifest})
        )
        state = (await compiler.compile(make_context(), MANIFEST_STATE)).state
        if not target:
            assert state.capabilities is None
        else:
            capabilities = state.capabilities.entries[0]
            for key, child in capabilities.children():
                if key == field:
                    assert (
                        child is not None
                        and child.entries == ()
                        and child.failures == ()
                    )
                else:
                    assert child is None


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["engine_config", "bot_config"])
async def test_mapping_areas_omitted_remain_unmanaged(field):
    compiler, _ = _compiler("schema_version: 1\nmanifest: {}\n")
    assert (
        getattr((await compiler.compile(make_context(), MANIFEST_STATE)).state, field)
        is None
    )


@pytest.mark.asyncio
async def test_bot_config_preserves_explicit_empty_kind_for_handler_cleanup():
    compiler, _ = _compiler(
        "schema_version: 1\nmanifest:\n  bot_config:\n    render_screen: []\n"
    )
    state = (await compiler.compile(make_context(), MANIFEST_STATE)).state
    assert dict(state.bot_config.entries[0].config) == {"render_screen": ()}


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["engine_config", "bot_config"])
async def test_mapping_categories_keep_their_mapping_grammar(field):
    from agentclaw.community.core.apply_engine.compiler import CompileRefused

    compiler, _ = _compiler(
        yaml.safe_dump({"schema_version": 1, "manifest": {field: []}})
    )
    with pytest.raises(CompileRefused, match="must be a mapping"):
        await compiler.compile(make_context(), MANIFEST_STATE)
