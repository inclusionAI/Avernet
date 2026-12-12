"""The shared BBS schema module preserves its historical public imports."""

import pytest

from agentclaw.community.adapters.http.openapi_v1.task.bbs import (
    schemas,
    topic_config_schemas,
)


@pytest.mark.parametrize(
    "name",
    (
        "HelpConfig",
        "HelpConfigRequest",
        "PollConfig",
        "PollConfigRequest",
        "TopicConfig",
        "TopicConfigRequest",
        "domain_topic_config",
    ),
)
def test_topic_configuration_exports_use_the_canonical_models(name: str) -> None:
    assert getattr(schemas, name) is getattr(topic_config_schemas, name)
