import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_mode import (
    CollabModeHandOff,
    CollabModeOpen,
    CollabModeReact,
    CollabModeWorkflow,
    standard_mode,
)


@pytest.mark.parametrize(
    ("name", "mode_type", "template_id", "template_version"),
    [
        ("CollabModeWorkflow", CollabModeWorkflow, "workflow", "2"),
        ("CollabModeReact", CollabModeReact, "relay_central", "2"),
        ("CollabModeHandOff", CollabModeHandOff, "relay_distributed", "2"),
        ("CollabModeOpen", CollabModeOpen, "open_discuss", "1"),
    ],
)
def test_standard_mode_resolves_a_distinct_domain_object(
    name, mode_type, template_id, template_version
):
    mode = standard_mode(name)

    assert type(mode) is mode_type
    assert mode == mode_type()
    assert mode.name == name
    assert mode.template_id == template_id
    assert mode.template_version == template_version
    assert mode.internal_selection({"width": 1}) == {
        "kind": "template",
        "origin": "system",
        "template_id": template_id,
        "template_version": template_version,
        "parameters": {"width": 1},
    }


def test_invalid_mode_is_rejected():
    with pytest.raises(Invalid, match="invalid standard collaboration mode"):
        standard_mode("template")
