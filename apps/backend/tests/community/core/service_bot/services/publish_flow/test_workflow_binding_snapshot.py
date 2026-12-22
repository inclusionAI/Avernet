import pytest

from agentclaw.community.core.service_bot.services.publish_flow.workflow_binding_snapshot import (
    WORKFLOW_BINDING_TARGETS,
    snapshot_workflow_binding_targets,
)


def draft():
    return {WORKFLOW_BINDING_TARGETS: {"42": {"permissionId": "42", "workflowId": "invoice",
        "expectedRevision": "9007199254740993", "primaryReleaseId": "903", "targetReleaseId": "904"}}}


def test_snapshot_does_not_change_if_bot_draft_is_edited_after_build():
    source = draft()
    frozen = snapshot_workflow_binding_targets(source)
    source[WORKFLOW_BINDING_TARGETS]["42"]["targetReleaseId"] = "905"
    assert frozen["42"]["targetReleaseId"] == "904"
    assert frozen["42"]["expectedRevision"] == "9007199254740993"


def test_legacy_draft_has_no_selection():
    assert snapshot_workflow_binding_targets({"another_field": "value"}) is None


@pytest.mark.parametrize("key,value", [("permissionId", "43"), ("targetReleaseId", 904),
    ("targetReleaseId", "903"), ("expectedRevision", "9223372036854775808"), ("workflowId", "*")])
def test_invalid_draft_is_not_frozen(key, value):
    source = draft()
    source[WORKFLOW_BINDING_TARGETS]["42"][key] = value
    with pytest.raises(ValueError):
        snapshot_workflow_binding_targets(source)
