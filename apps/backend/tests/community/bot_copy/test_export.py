"""The export read path: refusals, exclusions, and the document it emits.

``BotManifestExporter`` splits at the async boundary: ``check`` performs every
refusal and returns the source record, ``render`` turns gathered observations into
the document and its warnings. These tests drive both halves directly so a
refusal is pinned independently of any transport.
"""

from __future__ import annotations

import yaml
import pytest

from agentclaw.community.core.bot_copy.export import (
    WARN_MCP,
    WARN_TASK_NAV,
    WARN_WORKSPACE_SYNC,
    BotExportObservations,
    BotManifestExporter,
    BotNotExportable,
)

_OWNER = "u1"
_BOT_ID = "src_1"
_SOURCE = {
    "id": 1,
    "bot_id": _BOT_ID,
    "active_engine": "openclaw",
    "status": "ACTIVE",
    "owner_id": _OWNER,
    "bot_type": "personal",
    "entity_id": _OWNER,
}


def _exporter() -> BotManifestExporter:
    return BotManifestExporter()


def _not_collaborator(_bot_pk, _owner):
    return False


def _check(**over):
    """Run ``check`` with the source overridden field by field."""
    source = dict(_SOURCE)
    source.update(over.pop("source", {}))
    return _exporter().check(
        source=source,
        bot_id=over.pop("bot_id", _BOT_ID),
        owner_id=over.pop("owner_id", _OWNER),
        is_collaborator=over.pop("is_collaborator", _not_collaborator),
    )


def _render(**over):
    kwargs = {
        "source": dict(_SOURCE),
        "owner_id": _OWNER,
        "script_body": "echo hi",
        "render_screen_rows": (),
        "skill_snapshot": None,
        "observations": BotExportObservations(),
    }
    kwargs.update(over)
    return _exporter().render(**kwargs)


# ── 3.1 the read operation and its not-found refusal ───────────────────────


def test_check_returns_the_source_record_for_an_existing_bot():
    assert _check()["bot_id"] == _BOT_ID


def test_check_refuses_an_unknown_bot_as_not_found():
    with pytest.raises(BotNotExportable) as exc:
        _exporter().check(
            source=None,
            bot_id=_BOT_ID,
            owner_id=_OWNER,
            is_collaborator=_not_collaborator,
        )
    assert exc.value.status_code == 404
    assert _BOT_ID in exc.value.message


# ── 3.2 engine and lifecycle gates ──────────────────────────────────────────


def test_check_refuses_an_unsupported_engine_naming_it():
    with pytest.raises(BotNotExportable) as exc:
        _check(source={"active_engine": "teclaw"})
    assert exc.value.status_code == 409
    assert "teclaw" in exc.value.message


def test_check_falls_back_to_engine_type_when_active_engine_is_absent():
    source = {k: v for k, v in _SOURCE.items() if k != "active_engine"}
    source["engine_type"] = "openclaw"
    assert _exporter().check(
        source=source,
        bot_id=_BOT_ID,
        owner_id=_OWNER,
        is_collaborator=_not_collaborator,
    )["engine_type"] == "openclaw"


@pytest.mark.parametrize("status", ["DEPLOYING", "FAILED", "UNKNOWN"])
def test_check_refuses_a_non_exportable_lifecycle_state_naming_it(status):
    with pytest.raises(BotNotExportable) as exc:
        _check(source={"status": status})
    assert exc.value.status_code == 409
    assert status in exc.value.message


# ── 3.3 the access rule ────────────────────────────────────────────────────


def test_check_allows_the_owner():
    assert _check()["bot_id"] == _BOT_ID


def test_check_allows_a_collaborator_of_another_owners_bot():
    assert _check(
        source={"owner_id": "real_owner"},
        is_collaborator=lambda bot_pk, user: bot_pk == 1 and user == _OWNER,
    )["bot_id"] == _BOT_ID


def test_check_refuses_a_non_collaborator_as_permission_denied():
    with pytest.raises(BotNotExportable) as exc:
        _check(source={"owner_id": "real_owner"})
    assert exc.value.status_code == 403


def test_permission_denied_is_distinct_from_not_found():
    """A 403 must not be reachable by asking for a bot that does not exist."""
    with pytest.raises(BotNotExportable) as exc:
        _exporter().check(
            source=None,
            bot_id="nope",
            owner_id=_OWNER,
            is_collaborator=lambda *_: True,
        )
    assert exc.value.status_code == 404


# ── 3.4 caller exclusions ──────────────────────────────────────────────────


def test_exclusions_ride_the_workspace_entry():
    parsed = yaml.safe_load(
        _render(excludes=("secrets/", "tmp/big")).document
    )
    entry = parsed["manifest"]["resources"][0]
    assert entry["excludes"] == ["secrets/", "tmp/big"]


def test_no_exclusions_omits_the_key_rather_than_writing_an_empty_list():
    parsed = yaml.safe_load(_render().document)
    assert "excludes" not in parsed["manifest"]["resources"][0]


# ── 4.1-4.4 the document's content ─────────────────────────────────────────


def test_script_body_is_carried_verbatim_including_whitespace_and_quotes():
    body = '#!/bin/bash\necho "hi there"\n\n'
    parsed = yaml.safe_load(_render(script_body=body).document)
    assert parsed["script"]["body"] == body


def test_render_screens_are_carried_as_rows():
    parsed = yaml.safe_load(
        _render(
            render_screen_rows=(
                {"name": "home", "cdn_url": "https://cdn/home.png"},
                {"name": "list", "cdn_url": "https://cdn/list.png"},
            )
        ).document
    )
    assert parsed["manifest"]["bot_config"]["render_screen"] == [
        {"name": "home", "cdn_url": "https://cdn/home.png"},
        {"name": "list", "cdn_url": "https://cdn/list.png"},
    ]


def test_render_screen_section_is_absent_when_the_source_has_none():
    parsed = yaml.safe_load(_render(render_screen_rows=()).document)
    assert "render_screen" not in parsed["manifest"]["bot_config"]


def test_skill_sets_carry_member_origins():
    from agentclaw.community.core.skill_center.skill_set_apply import (
        BotCapabilityScope,
        SkillSetApplySnapshot,
        SkillSetSnapshot,
    )

    snapshot = SkillSetApplySnapshot(
        scope=BotCapabilityScope(
            bot_id=_BOT_ID,
            owner_id=_OWNER,
            engine_type="openclaw",
            default_engine_types=("openclaw",),
            tenant="teamclaw",
            env="dev",
        ),
        sets=(
            SkillSetSnapshot(
                id=1,
                name="mixed",
                description=None,
                is_default=False,
                is_active=True,
                skill_ids=(11, 12, 13),
                mcp_codes=(),
                skill_references=(),
            ),
        ),
        skill_exclusions=frozenset(),
        mcp_exclusions=frozenset(),
        installed_skill_ids=frozenset(),
        installed_mcp_codes=frozenset(),
        platform_default_codes=frozenset(),
        skills=(
            {"id": 11, "name": "c", "git_path": "center://x", "skill_uuid": "uuid-1"},
            {"id": 12, "name": "r", "git_path": "git://team/r", "skill_uuid": None},
            {"id": 13, "name": "l", "git_path": "local://l", "skill_uuid": None},
        ),
    )
    parsed = yaml.safe_load(_render(skill_snapshot=snapshot).document)
    origins = {
        member["name"]: member["origin"]
        for member in parsed["manifest"]["skill_sets"][0]["skills"]
    }
    assert origins == {"c": "center", "r": "repo", "l": "local"}


def test_a_stale_skill_member_is_skipped_rather_than_failing_the_export():
    """A member id with no backing asset is a legacy row the source no longer
    resolves. Skipping keeps an export working on a bot that still runs; the
    member simply does not appear in the document.
    """
    from agentclaw.community.core.skill_center.skill_set_apply import (
        BotCapabilityScope,
        SkillSetApplySnapshot,
        SkillSetSnapshot,
    )

    snapshot = SkillSetApplySnapshot(
        scope=BotCapabilityScope(
            bot_id=_BOT_ID,
            owner_id=_OWNER,
            engine_type="openclaw",
            default_engine_types=("openclaw",),
            tenant="teamclaw",
            env="dev",
        ),
        sets=(
            SkillSetSnapshot(
                id=1,
                name="mixed",
                description=None,
                is_default=False,
                is_active=True,
                # 11 resolves; 99 has no asset behind it.
                skill_ids=(11, 99),
                mcp_codes=(),
                skill_references=(),
            ),
        ),
        skill_exclusions=frozenset(),
        mcp_exclusions=frozenset(),
        installed_skill_ids=frozenset(),
        installed_mcp_codes=frozenset(),
        platform_default_codes=frozenset(),
        skills=(
            {"id": 11, "name": "kept", "git_path": "center://x", "skill_uuid": "u1"},
        ),
    )
    parsed = yaml.safe_load(_render(skill_snapshot=snapshot).document)
    members = parsed["manifest"]["skill_sets"][0]["skills"]
    assert [m["name"] for m in members] == ["kept"]


def test_a_member_resolved_by_skill_reference_uuid_is_kept():
    """The id->uuid reference road: a member whose asset is only reachable by
    ``skill_references`` still exports."""
    from agentclaw.community.core.skill_center.skill_set_apply import (
        BotCapabilityScope,
        SkillSetApplySnapshot,
        SkillSetSnapshot,
    )

    snapshot = SkillSetApplySnapshot(
        scope=BotCapabilityScope(
            bot_id=_BOT_ID,
            owner_id=_OWNER,
            engine_type="openclaw",
            default_engine_types=("openclaw",),
            tenant="teamclaw",
            env="dev",
        ),
        sets=(
            SkillSetSnapshot(
                id=1,
                name="byUUID",
                description=None,
                is_default=False,
                is_active=True,
                skill_ids=(77,),
                mcp_codes=(),
                skill_references={77: "uuid-77"},
            ),
        ),
        skill_exclusions=frozenset(),
        mcp_exclusions=frozenset(),
        installed_skill_ids=frozenset(),
        installed_mcp_codes=frozenset(),
        platform_default_codes=frozenset(),
        skills=(
            {"id": 5, "name": "uuid-skill", "git_path": "center://y", "skill_uuid": "uuid-77"},
        ),
    )
    parsed = yaml.safe_load(_render(skill_snapshot=snapshot).document)
    members = parsed["manifest"]["skill_sets"][0]["skills"]
    assert [m["name"] for m in members] == ["uuid-skill"]


def test_skill_set_section_is_absent_when_the_source_has_none():
    parsed = yaml.safe_load(_render(skill_snapshot=None).document)
    assert "skill_sets" not in parsed["manifest"]


def test_cli_export_retains_policy_default_without_a_persisted_default_set():
    from agentclaw.community.core.skill_center.skill_set_apply import (
        BotCapabilityScope,
        SkillSetApplySnapshot,
        SkillSetSnapshot,
    )

    snapshot = SkillSetApplySnapshot(
        scope=BotCapabilityScope(
            bot_id=_BOT_ID,
            owner_id=_OWNER,
            engine_type="openclaw",
            default_engine_types=("openclaw",),
            tenant="teamclaw",
            env="dev",
            platform_default_clis=frozenset({"default-cli"}),
        ),
        sets=(
            SkillSetSnapshot(
                id=1, name="CLI Set", description=None, is_default=False, is_active=True,
                skill_ids=(), mcp_codes=(), cli_codes=("example-cli",),
            ),
        ),
        skill_exclusions=frozenset(),
        mcp_exclusions=frozenset(),
        installed_skill_ids=frozenset(),
        installed_mcp_codes=frozenset(),
        platform_default_codes=frozenset({"default-mcp"}),
        ordinary_cli_claims=frozenset({(1, "example-cli")}),
    )
    parsed = yaml.safe_load(_render(skill_snapshot=snapshot).document)
    sets = parsed["manifest"]["capabilities"]["skill_sets"]
    assert sets[0] == {"name": "default"}
    assert sets[1]["clis"] == [{"cli_code": "example-cli"}]


def test_workspace_is_a_reference_to_the_source_bot():
    source = dict(_SOURCE, owner_id="real_owner")
    parsed = yaml.safe_load(
        _render(source=source, owner_id="real_owner").document
    )
    assert parsed["sources"]["from_bot"] == {
        "protocol": "bot",
        "bot_id": _BOT_ID,
        "owner_id": "real_owner",
    }
    entry = parsed["manifest"]["resources"][0]
    assert entry["path"] == "workspace/"
    assert entry["from"] == "from_bot"


# ── 4.5 task navigation is absent from the exported document ───────────────


def test_exported_document_contains_no_task_navigation():
    parsed = yaml.safe_load(_render().document)
    assert "task_nav" not in parsed["manifest"]["bot_config"]


# ── 4.6 repeatable ─────────────────────────────────────────────────────────


def test_two_renders_of_the_same_reads_are_identical():
    first = _render().document
    second = _render().document
    assert first == second


# ── 5.x warnings ───────────────────────────────────────────────────────────


def test_a_source_with_nothing_unexported_warns_only_about_the_workspace():
    assert _render().warnings == (WARN_WORKSPACE_SYNC.format(bot_id=_BOT_ID),)


def test_mcp_installations_are_reported():
    exported = _render(observations=BotExportObservations(mcp_codes=frozenset({"gh"})))
    assert WARN_MCP in exported.warnings


def test_engine_configuration_is_reported():
    from agentclaw.community.core.bot_copy.export import WARN_ENGINE_CONFIG

    exported = _render(
        observations=BotExportObservations(engine_config_present=True)
    )
    assert WARN_ENGINE_CONFIG in exported.warnings


def test_cli_tools_are_reported():
    from agentclaw.community.core.bot_copy.export import WARN_CLI_TOOLS

    exported = _render(
        observations=BotExportObservations(cli_tool_names=("jq",))
    )
    assert WARN_CLI_TOOLS in exported.warnings


def test_task_navigation_omission_is_reported_when_the_source_has_grants():
    exported = _render(
        observations=BotExportObservations(has_task_nav_grants=True)
    )
    assert WARN_TASK_NAV in exported.warnings


def test_task_navigation_omission_is_not_reported_without_grants():
    assert WARN_TASK_NAV not in _render().warnings


def test_every_unexported_kind_produces_its_own_warning():
    """All four together, so a new observed-but-unexported field cannot be added
    without its row."""
    from agentclaw.community.core.bot_copy.export import (
        WARN_CLI_TOOLS,
        WARN_ENGINE_CONFIG,
    )

    exported = _render(
        observations=BotExportObservations(
            mcp_codes=frozenset({"gh"}),
            cli_tool_names=("jq",),
            engine_config_present=True,
            has_task_nav_grants=True,
        )
    )
    for expected in (WARN_MCP, WARN_CLI_TOOLS, WARN_ENGINE_CONFIG, WARN_TASK_NAV):
        assert expected in exported.warnings
    # Four kinds plus the always-present workspace note.
    assert len(exported.warnings) == 5


def test_an_unreadable_engine_config_warns_rather_than_failing():
    from agentclaw.community.core.bot_copy.export import (
        WARN_ENGINE_CONFIG,
        WARN_UNREADABLE_ENGINE_CONFIG,
    )

    exported = _render(
        observations=BotExportObservations(engine_config_present=None)
    )
    assert WARN_UNREADABLE_ENGINE_CONFIG in exported.warnings
    assert WARN_ENGINE_CONFIG not in exported.warnings
