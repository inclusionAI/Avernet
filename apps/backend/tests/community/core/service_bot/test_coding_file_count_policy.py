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
        Mock(return_value=None),
    )


@pytest.mark.asyncio
async def test_coding_policy_uses_build_defaults_and_declared_repositories():
    bot = {
        "active_engine": "aicoding",
        "ext": {"build_rsync_excludes": ["workspace/generated/"]},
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
    assert policy.build_policy.additional_excludes == ("workspace/generated/", "workspace/source")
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
    "echo", [False, True, "mismatch", "missing_revision", "not_applied"]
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
        )
    if echo == "mismatch":
        data["build_policy_revision"] = "b" * 64
    elif echo == "missing_revision":
        del data["build_policy_revision"]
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


@pytest.mark.asyncio
@pytest.mark.parametrize('reply', ['installed', 'offline', 'stale', 'malformed'])
async def test_editor_defaults_opt_in_uses_only_current_draft_and_tolerates_old_runtime(reply):
    from unittest.mock import AsyncMock
    from agentclaw.community.core.service_bot.services.build_ignore_service import BuildIgnoreService
    from agentclaw.community.kernel.build_ignore import BuildIgnoreQuery

    counter = service(AICodingSandboxProvider(Mock()))
    counter.bots.get_by_id_and_entity.return_value = dict(
        bot_id='bot', owner_id='owner', active_engine='aicoding', bot_type='service',
    )
    counter.runtime_bindings.resolve.return_value = SimpleNamespace(binding_id=1)
    counter.bindings.get_by_id.return_value = SimpleNamespace(id=1, device_provider='arca', device_id='draft')
    http = Mock()
    def post(url, *, json, **kwargs):
        assert json['count_mode'] == 'defaults'
        assert json['paths'] == []
        if reply == 'offline':
            return httpx.Response(404, json={'error': 'not found'})
        return httpx.Response(200, json={'success': True, 'data': {
            'build_policy_revision': 'stale' if reply == 'stale' else json['build_policy']['revision'],
            'default_excludes': [42] if reply == 'malformed' else ['/workspace/.runtime-home/'],
        }})
    http.post.side_effect = post
    counter.runtime = HttpFileCountRuntime(
        Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(conn_info={'url': 'http://engine'}))),
        AsyncMock(), http,
    )
    editor = BuildIgnoreService(counter.bots, Mock(), counter.rules, counter.sandbox_registry, 'dev',
                                counter.load_template, counter.draft_defaults)
    plain = await editor.query(BuildIgnoreQuery('bot', 'entity', 'r'), 'owner', is_admin=True)
    http.post.assert_not_called()
    result = await editor.query(BuildIgnoreQuery('bot', 'entity', 'r', include_runtime_defaults=True),
                                'owner', is_admin=True)
    http.post.assert_called_once()
    assert counter.runtime_bindings.resolve.call_args.args[0].stage == 'draft'
    assert result['paths'] == plain['paths'] == ['workspace/private']
    assert result['default_excludes'] == (['/workspace/.runtime-home/'] if reply == 'installed' else plain['default_excludes'])
    counter.rules.change.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("standard_route_missing", [False, True])
async def test_legacy_count_route_is_unsupported_without_transport_special_case(standard_route_missing):
    from unittest.mock import AsyncMock
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterEndpointNotFoundError

    invoke = AsyncMock(side_effect=DeviceAdapterEndpointNotFoundError(
        '{"error":"not found"}', standard_route_missing=standard_route_missing,
    ))
    resolver = Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(conn_info={})))
    runtime = HttpFileCountRuntime(Mock(), resolver, SimpleNamespace(invoke=invoke), Mock())
    query = FileCountQuery("bot", "entity", "draft", "workspace", "r", "effective")
    policy = await service(AICodingSandboxProvider(Mock()))._policy(query, {"active_engine": "aicoding"})
    result = await runtime.query(FileCountBinding(1, "baas", "device"), "replica", query, "actor", policy)
    assert result["error_code"] == "unsupported"
    assert result["file_count"] is None
    invoke.assert_awaited_once()
    assert invoke.await_args.args[1] == "POST"
