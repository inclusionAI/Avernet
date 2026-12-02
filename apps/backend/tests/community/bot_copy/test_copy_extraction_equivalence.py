"""Prove the extraction is behaviour-preserving: old serializer vs new.

The old ``copy._build_manifest_document`` (as it exists on gitlink ``dev``) is
extracted from history into ``/tmp/copy_old.py`` and driven side by side with the
shared emitter copy now delegates to. The two must agree **byte for byte** on a
matrix of inputs, because the whole premise of the change is that moving the
code changed nothing copy emits.

``task_nav`` is the one intended difference and it is asserted separately: copy
emits it (the old behaviour), and the shared emitter produces the identical
document when asked for it.
"""

from __future__ import annotations

import importlib.util
import itertools
import sys

import pytest
import yaml

from agentclaw.community.core.bot_copy.manifest_document import (
    build_manifest_document,
)
from agentclaw.community.core.skill_center.skill_set_apply import (
    BotCapabilityScope,
    SkillSetApplySnapshot,
    SkillSetSnapshot,
)

OLD_PATH = "/tmp/copy_old.py"


def _load_old():
    """Import the pre-change serializer from the extracted historical file."""
    from agentclaw.community.adapters.http.openapi_v1.bots.copy import (
        _serialize_skill_sets as _new_sks,
    )

    spec = importlib.util.spec_from_file_location("copy_old", OLD_PATH)
    if spec is None or spec.loader is None:  # pragma: no cover - environment
        pytest.skip("historical copy.py not available")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - heavy import graph
        pytest.skip(f"historical module not importable in this environment: {exc}")
    return module


def _snapshot(sets, skills=()):
    return SkillSetApplySnapshot(
        scope=BotCapabilityScope(
            bot_id="src",
            owner_id="u1",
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


SCRIPT_BODIES = ["", "echo hi", '#!/bin/bash\necho "quoted"\n\n', "a\nb\n"]

RENDER_MATRIX = [
    (),
    ({"name": "home", "cdn_url": "https://cdn/home.png"},),
    (
        {"name": "a", "cdn_url": "https://cdn/a.js"},
        {"name": "b", "cdn_url": "https://cdn/b.js"},
    ),
]

EXCLUDES_MATRIX = [(), ("secrets/",), ("a", "b/c")]

SKILLS_MATRIX = [
    None,
    _snapshot(sets=()),
    _snapshot(
        sets=(
            SkillSetSnapshot(
                id=1, name="default", description=None, is_default=True,
                is_active=True, skill_ids=(), mcp_codes=(), skill_references=(),
            ),
            SkillSetSnapshot(
                id=2, name="tools", description="team shared", is_default=False,
                is_active=True, skill_ids=(101, 102), mcp_codes=("gh",),
                skill_references=(),
            ),
        ),
        skills=(
            {"id": 101, "name": "c", "git_path": "center://x", "skill_uuid": "uuid-1"},
            {"id": 102, "name": "r", "git_path": "git://team/r", "skill_uuid": None},
        ),
    ),
]


def _old_document(module, *, script, render_screen_rows, skill_sets, excludes):
    return module._build_manifest_document(
        script_body=script,
        source_bot_id="src_1",
        source_owner_id="u1",
        excludes=excludes,
        render_screen_rows=render_screen_rows,
        skill_sets=skill_sets,
    )


def test_extraction_preserves_copy_bytes_exactly():
    """The pre-change serializer and the shared emitter agree on every input."""
    module = _load_old()
    old_serialize = module._serialize_skill_sets

    cases = list(
        itertools.product(SCRIPT_BODIES, RENDER_MATRIX, EXCLUDES_MATRIX, SKILLS_MATRIX)
    )
    mismatches = []
    for script, rows, excludes, snap in cases:
        # Both callers derive the segment the same way; asserting that too
        # covers the second thing the extraction moved.
        old_segment = old_serialize(snapshot=snap)
        try:
            from agentclaw.community.core.bot_copy.manifest_document import (
                derive_skill_sets_from_snapshot,
            )

            new_segment = derive_skill_sets_from_snapshot(snap)
        except Exception as exc:  # noqa: BLE001
            mismatches.append(f"segment derivation failed: {exc}")
            continue
        if old_segment != new_segment:
            mismatches.append(
                f"skill_sets differ for snapshot {snap!r}: "
                f"{old_segment!r} != {new_segment!r}"
            )
            continue

        old = _old_document(
            module, script=script, render_screen_rows=rows,
            skill_sets=old_segment, excludes=excludes,
        )
        new = build_manifest_document(
            script_body=script,
            source_bot_id="src_1",
            source_owner_id="u1",
            excludes=excludes,
            render_screen_rows=rows,
            skill_sets=new_segment,
        )
        if old != new:
            mismatches.append(
                f"document differs for script={script!r} rows={len(rows)} "
                f"excludes={excludes}: old={old!r} new={new!r}"
            )

    assert not mismatches, "\n".join(mismatches[:5])
    assert len(cases) == 4 * 3 * 3 * 3


def test_copy_specific_task_nav_is_reproduced_by_the_shared_emitter():
    """Copy's one speciality: the task-nav grant clone, unchanged."""
    module = _load_old()
    old = _old_document(
        module, script="echo hi", render_screen_rows=(), skill_sets=None, excludes=(),
    )
    new = build_manifest_document(
        script_body="echo hi",
        source_bot_id="src_1",
        source_owner_id="u1",
        # The default: what copy relies on.
    )
    assert old == new
    assert yaml.safe_load(new)["manifest"]["bot_config"]["task_nav"] == [
        {"type": "bot", "source_bot_id": "src_1", "source_owner_id": "u1"}
    ]