"""Coding previews apply build defaults without changing OpenClaw's contract."""

from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from agentclaw.community.core.service_bot.services.file_count_service import (
    FileCountService,
)
from agentclaw.community.core.workspace.engines.aicoding import AICodingSandboxProvider
from agentclaw.community.core.workspace.engines.openclaw import OpenClawSandboxProvider
from agentclaw.community.kernel.build_ignore import BuildIgnoreConfig
from agentclaw.community.kernel.file_count import FileCountBinding, FileCountQuery
from agentclaw.community.plugins.community.file_count_runtime import (
    HttpFileCountRuntime,
)


def service(provider):
    return FileCountService(
        Mock(),
        Mock(),
        Mock(),
        Mock(),
        Mock(),
        "dev",
        Mock(get=Mock(return_value=BuildIgnoreConfig(("workspace/private",), 3))),
        Mock(resolve=Mock(return_value=provider)),
    )


@pytest.mark.asyncio
async def test_coding_policy_uses_build_defaults_and_declared_repositories():
    bot = {
        "active_engine": "aicoding",
        "template_config": {
            "backend_repo": [{"repo_url": "https://example.test/team/source.git"}]
        },
    }
    policy = await service(AICodingSandboxProvider(Mock()))._policy(
        FileCountQuery("bot", "entity", "draft", "workspace", "r", "effective"), bot
    )
    assert policy.paths == ("workspace/private",)
    assert policy.ignore_revision == 3
    assert policy.build_policy.engine_type == "aicoding"
    assert "workspace/source" in policy.build_policy.default_excludes
    assert "workspace/source" in policy.build_policy.additional_excludes
    assert (
        "workspace/????????-????-????-????-????????????/"
        in policy.build_policy.default_excludes
    )


@pytest.mark.asyncio
async def test_openclaw_has_no_new_build_policy_or_changed_metadata():
    policy = await service(OpenClawSandboxProvider(Mock()))._policy(
        FileCountQuery("bot", "entity", "draft", "workspace", "r", "effective"),
        {"active_engine": "openclaw"},
    )
    assert policy.build_policy is None
    assert policy.metadata() == {
        "count_mode": "effective",
        "rule_source": "build_ignore",
        "ignore_revision": 3,
        "exclude_local_skills": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "echo", [False, True, "mismatch", "invalid_digest", "not_applied"]
)
async def test_coding_requires_matching_build_policy_receipt(echo):
    policy = await service(AICodingSandboxProvider(Mock()))._policy(
        FileCountQuery("bot", "entity", "draft", "workspace", "r", "effective"),
        {"active_engine": "aicoding"},
    )
    data = {
        "path": "workspace",
        "file_count": 2,
        "skills_local_file_count": 0,
        "elapsed_ms": 1,
        "timeout_seconds": 2.0,
        "complete": True,
        "timed_out": False,
        "count_mode": "effective",
        "rule_source": "build_ignore",
        "ignore_revision": 3,
        "exclude_local_skills": False,
    }
    if echo:
        data.update(
            build_policy_revision=policy.build_policy.revision,
            default_excludes_applied=True,
            effective_default_policy_revision="a" * 64,
        )
    if echo == "mismatch":
        data["build_policy_revision"] = "b" * 64
    elif echo == "invalid_digest":
        data["effective_default_policy_revision"] = "G" * 64
    elif echo == "not_applied":
        data["default_excludes_applied"] = False
    http = Mock(
        post=Mock(
            return_value=httpx.Response(200, json={"success": True, "data": data})
        )
    )
    runtime = HttpFileCountRuntime(
        Mock(),
        Mock(
            resolve_for_binding_invoke=Mock(
                return_value=SimpleNamespace(conn_info={"url": "http://engine"})
            )
        ),
        Mock(),
        http,
    )
    result = await runtime.query(
        FileCountBinding(1, "arca", "device"),
        "device",
        FileCountQuery("bot", "entity", "draft", "workspace", "r", "effective"),
        "actor",
        policy,
    )
    assert (
        http.post.call_args.kwargs["json"]["build_policy"]
        == policy.build_policy.payload()
    )
    assert result["status"] == ("success" if echo is True else "failed")
    assert result["file_count"] == (2 if echo is True else None)
