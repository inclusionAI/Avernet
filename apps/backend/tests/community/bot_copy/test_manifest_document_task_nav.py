"""The shared emitter's ``task_nav`` switch.

One emitter serves two callers with opposite needs: a copy's destination is a
clone under the same operator and converges its workflow-permission grants from
the source, while an export produces a document meant to be reused by a bot that
is not a clone. That difference is this parameter alone, so each branch is
pinned here rather than left to the callers to get right.
"""

from __future__ import annotations

import yaml

from agentclaw.community.core.bot_copy.manifest_document import (
    build_manifest_document,
)


def _emit(**over):
    kwargs = {
        "script_body": "echo hi",
        "source_bot_id": "src_1",
        "source_owner_id": "u1",
    }
    kwargs.update(over)
    return yaml.safe_load(build_manifest_document(**kwargs))


def test_task_nav_is_emitted_by_default_referencing_the_source_bot():
    """Copy's behaviour: one ``type: bot`` row naming the source and its owner."""
    parsed = _emit()
    assert parsed["manifest"]["bot_config"]["task_nav"] == [
        {
            "type": "bot",
            "source_bot_id": "src_1",
            "source_owner_id": "u1",
        }
    ]


def test_task_nav_false_omits_the_key_entirely():
    """Export's behaviour: no ``task_nav`` key, not an empty list.

    An empty list is still a declaration of the kind, which would clear the
    destination's region on apply; absence leaves it untouched. The difference
    is the whole reason this is a parameter rather than a deletion.
    """
    parsed = _emit(task_nav=False)
    assert "task_nav" not in parsed["manifest"]["bot_config"]


def test_task_nav_false_still_emits_the_other_bot_config_kinds():
    """Turning off task navigation must not suppress render screens."""
    parsed = _emit(
        task_nav=False,
        render_screen_rows=({"name": "home", "cdn_url": "https://cdn/home.png"},),
    )
    bot_config = parsed["manifest"]["bot_config"]
    assert "task_nav" not in bot_config
    assert bot_config["render_screen"] == [
        {"name": "home", "cdn_url": "https://cdn/home.png"}
    ]


def test_the_rest_of_the_document_is_unchanged_by_the_switch():
    """Only ``bot_config.task_nav`` differs between the two branches."""
    with_nav = _emit()
    without_nav = _emit(task_nav=False)
    del with_nav["manifest"]["bot_config"]["task_nav"]
    assert with_nav == without_nav