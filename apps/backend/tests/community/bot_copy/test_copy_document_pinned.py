"""Regression tests pinning the exact manifest document ``submit_copy`` emits.

These pin copy's *current* output byte for byte before the serializer is moved
out of the HTTP adapter (see ``openspec/changes/export-bot-manifest``). They
exist so the extraction can be shown to be behaviour-preserving: the expected
documents below are written against the unmodified serializer and must not need
editing when the serializer moves.

Copy's document is a function of the source's live rows only, so these tests
drive ``submit_copy`` with fully mocked collaborators and compare the whole YAML
string rather than poking at it with ``in`` assertions.
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import yaml

from agentclaw.community.adapters.http.openapi_v1.bots.copy import (
    BotCopyRequest,
    submit_copy,
)
from agentclaw.community.core.bot_management.render_screen.models import (
    RenderScreenRecord,
)
from agentclaw.community.core.skill_center.skill_set_apply import (
    BotCapabilityScope,
    SkillSetApplySnapshot,
    SkillSetSnapshot,
)

_OWNER = "u1"
_SOURCE_BOT_ID = "src_1"
_SOURCE = {
    "id": 1,
    "bot_id": _SOURCE_BOT_ID,
    "active_engine": "openclaw",
    "status": "ACTIVE",
    "owner_id": _OWNER,
    "actions": ["edit", "chat"],
    "bot_type": "personal",
    "entity_id": _OWNER,
}


def _record(name: str, cdn_url: str) -> RenderScreenRecord:
    return RenderScreenRecord(
        id=1,
        bot_id=_SOURCE_BOT_ID,
        owner_id=_OWNER,
        name=name,
        cdn_url=cdn_url,
        env="dev",
        creator_id=_OWNER,
        is_delete=0,
        gmt_create=datetime(2026, 1, 1),
        gmt_modified=datetime(2026, 1, 1),
    )


def _snapshot(sets: tuple[SkillSetSnapshot, ...], skills: tuple[dict, ...] = ()):
    return SkillSetApplySnapshot(
        scope=BotCapabilityScope(
            bot_id=_SOURCE_BOT_ID,
            owner_id=_OWNER,
            engine_type="openclaw",
            default_engine_types=("openclaw",),
            tenant="teamclaw",
            env="dev",
        ),
        sets=sets,
        skill_exclusions=frozenset(),
        mcp_exclusions=frozenset(),
        installed_skill_ids=frozenset(),
        installed_mcp_codes=frozenset(),
        platform_default_codes=frozenset(),
        skills=skills,
    )


def _drive_copy(*, script_body, render_screens, snapshot):
    """Run ``submit_copy`` with one source and return the persisted document."""
    bot_repo = MagicMock()
    bot_repo.get_by_id_and_owner.return_value = dict(_SOURCE)
    bot_copy_repo = MagicMock()
    script_service = MagicMock()
    script_service.get_body.return_value = script_body
    manifest_seam = MagicMock()
    passport = MagicMock()
    passport.apply_agent_passport.return_value = {"token": "tok"}
    space_context = MagicMock()
    space_context.resolve_current.return_value = SimpleNamespace(
        numeric_id=100, kind="personal"
    )
    render_service = MagicMock()
    render_service.list_render_screens.return_value = render_screens
    bot_service = MagicMock()
    skill_set_service = MagicMock()
    skill_set_service.read_apply_snapshot.return_value = snapshot
    collaborators = MagicMock()
    collaborators.get_by_bot_and_user.return_value = None

    submit_copy(
        body=BotCopyRequest(
            source_bot_id=_SOURCE_BOT_ID,
            source_owner_id=_OWNER,
            bot_name="copied",
        ),
        owner_id=_OWNER,
        owner_name="owner",
        bot_repo=bot_repo,
        bot_copy_repo=bot_copy_repo,
        bot_script_service=script_service,
        manifest_seam=manifest_seam,
        passport_plugin=passport,
        space_context=space_context,
        render_screen_service=render_service,
        bot_service=bot_service,
        skill_set_service=skill_set_service,
        collaborator_repository=collaborators,
    )
    return manifest_seam.persist.call_args.kwargs["document"]


def test_copy_document_for_a_fully_configured_source_is_pinned():
    """The whole document, for a source carrying script, screens and skill sets."""
    document = _drive_copy(
        script_body="echo hello",
        render_screens=[
            _record("lib-a", "https://cdn/a.js"),
            _record("lib-b", "https://cdn/b.js"),
        ],
        snapshot=_snapshot(
            sets=(
                SkillSetSnapshot(
                    id=1,
                    name="my-tools",
                    description="team shared",
                    is_default=False,
                    is_active=True,
                    skill_ids=(101,),
                    mcp_codes=("gh",),
                    skill_references=(),
                ),
            ),
            skills=(
                {
                    "id": 101,
                    "name": "repo-tool",
                    "git_path": "git://tools/repo-tool",
                    "skill_uuid": None,
                },
            ),
        ),
    )

    # Compared as parsed YAML (dict equality) rather than raw text: the pinned
    # contract is the document's *value*, and this keeps the expectation
    # readable while still failing on any added, removed or reordered key.
    expected = {
        "schema_version": 1,
        "script": {"body": "echo hello"},
        "sources": {
            "from_bot": {
                "protocol": "bot",
                "bot_id": _SOURCE_BOT_ID,
                "owner_id": _OWNER,
            }
        },
        "manifest": {
            "resources": [{"path": "workspace/", "from": "from_bot"}],
            "bot_config": {
                "task_nav": [
                    {
                        "type": "bot",
                        "source_bot_id": _SOURCE_BOT_ID,
                        "source_owner_id": _OWNER,
                    }
                ],
                "render_screen": [
                    {"name": "lib-a", "cdn_url": "https://cdn/a.js"},
                    {"name": "lib-b", "cdn_url": "https://cdn/b.js"},
                ],
            },
            "skill_sets": [
                {
                    "name": "my-tools",
                    "is_active": True,
                    "skills": [
                        {"name": "repo-tool", "origin": "repo", "repo_path": "tools/repo-tool"}
                    ],
                    "mcp": [{"server_code": "gh"}],
                    "description": "team shared",
                }
            ],
        },
    }
    assert yaml.safe_load(document) == expected


def test_copy_document_for_a_bare_source_is_pinned():
    """A source with nothing configured: the section keys are *absent*, not empty.

    ``render_screen`` and ``skill_sets`` are omitted rather than written as ``[]``
    because a declared-but-empty category clears its whole region on apply.
    ``bot_config`` and ``task_nav`` survive, because ``task_nav`` is always-emit.
    """
    document = _drive_copy(
        script_body="",
        render_screens=[],
        snapshot=_snapshot(sets=()),
    )

    parsed = yaml.safe_load(document)
    assert parsed == {
        "schema_version": 1,
        "script": {"body": ""},
        "sources": {
            "from_bot": {
                "protocol": "bot",
                "bot_id": _SOURCE_BOT_ID,
                "owner_id": _OWNER,
            }
        },
        "manifest": {
            "resources": [{"path": "workspace/", "from": "from_bot"}],
            "bot_config": {
                "task_nav": [
                    {
                        "type": "bot",
                        "source_bot_id": _SOURCE_BOT_ID,
                        "source_owner_id": _OWNER,
                    }
                ],
            },
        },
    }
    # Explicit: absence, not emptiness.
    assert "render_screen" not in parsed["manifest"]["bot_config"]
    assert "skill_sets" not in parsed["manifest"]

def test_copy_and_export_emit_the_same_market_cli_declarations():
    from dataclasses import replace

    import yaml

    from agentclaw.community.core.bot_copy.export import BotManifestExporter

    snapshot = replace(
        _snapshot(sets=(
            SkillSetSnapshot(1, "active", None, False, True, (), (), cli_codes=("set-cli",)),
            SkillSetSnapshot(2, "draft", None, False, False, (), (), cli_codes=("draft-cli",)),
        )),
        installed_cli_codes=frozenset({"direct-cli", "set-cli"}),
        ordinary_cli_claims=frozenset({(1, "set-cli"), (2, "draft-cli")}),
    )
    copied = _drive_copy(script_body="", render_screens=[], snapshot=snapshot)
    exported = BotManifestExporter().render(
        source=_SOURCE, owner_id=_OWNER, script_body="", render_screen_rows=(), skill_snapshot=snapshot,
    ).document
    expected = {
        "clis": [{"cli_code": "direct-cli"}],
        "skill_sets": [
            {"name": "active", "is_active": True, "skills": [], "mcp": [], "clis": [{"cli_code": "set-cli"}]},
            {"name": "draft", "is_active": False, "skills": [], "mcp": [], "clis": [{"cli_code": "draft-cli"}]},
        ],
    }
    for document in (copied, exported):
        manifest = yaml.safe_load(document)["manifest"]
        assert manifest["capabilities"] == expected
        assert "cli_tools" not in manifest
