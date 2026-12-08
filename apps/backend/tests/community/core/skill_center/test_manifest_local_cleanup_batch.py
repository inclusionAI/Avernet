"""Batch cleanup keeps transport and database failures distinct from absence."""

from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import event

from agentclaw.community.core.devices.services.baas_invoke_transport import BaasInvokeTransport
from agentclaw.community.core.devices.services.teclaw_device_filesystem import TeclawDeviceFileSystem
from agentclaw.community.core.models.skill import SkillSet, SkillSetSkill
from agentclaw.community.core.repository.implementations.skill_center.skill import SkillRepository
from agentclaw.community.core.skill_center.factories import SkillServiceFactory
from .test_local_skill_delete_service import _service
from .test_local_skill_package_batch import _Binding, _bound_database


@pytest.mark.asyncio
async def test_batch_reuses_lease_context_transport_and_rechecks_references(test_injector):
    service, _, _, guard = _service(provider="teclaw")
    binding = _Binding("teclaw")
    db = _bound_database(binding)
    skills = service._skill_repo = SkillRepository(db)
    root = Path("/workspace/skills-local")
    names = ("one", "two", "absent", "blocked-raw", "blocked-uuid", "race", "network", "auth", "server")
    ids = {
        name: int(skills.create(dict(
            name=name, git_path=f"local://skills-local/{name}", user_id="owner", bolt_id="bot",
            skill_uuid=f"uuid-{name}",
        ))["id"])
        for name in names
    }
    with db.transactional_orm_session() as session:
        # A Set of another Bot, including a legacy UUID reference to a different raw ID.
        group = SkillSet(name="retained", user_id="other", bolt_id="other-bot", is_active=False, env="dev")
        session.add(group)
        session.flush()
        group_id = group.id
        session.add_all([
            SkillSetSkill(skill_set_id=group_id, skill_id=ids["blocked-raw"], env="dev"),
            SkillSetSkill(skill_set_id=group_id, skill_id=ids["blocked-raw"] + 10_000,
                          skill_uuid="uuid-blocked-uuid", env="dev"),
        ])

    checks = []
    removes = []

    def invoke(*, path, json, **_kwargs):
        target = json.get("dir_path") or json["target_path"]
        request = httpx.Request("POST", f"http://device.test{path}")
        name = Path(target).name
        if path.endswith("/list"):
            checks.append(name)
            if name == "network":
                raise httpx.ConnectError("unreachable", request=request)
            if name == "auth":
                return httpx.Response(401, request=request)
            if name == "server":
                return httpx.Response(503, request=request)
            if name == "absent":
                return httpx.Response(404, request=request)
            return httpx.Response(200, request=request, json={"code": 0, "data": {"files": []}})
        removes.append(name)
        return httpx.Response(200, request=request)

    baas = Mock()
    baas.get_http_info.side_effect = lambda **_: object()
    baas.invoke_http.side_effect = invoke
    transport = BaasInvokeTransport(bind_id=4, engine_port=3000, tenant="test", baas_service=baas)
    filesystem = TeclawDeviceFileSystem(
        transport=transport, conn_info={"paas_device_id": "bot"}, path_mapper=lambda path: "/" + path.lstrip("/"),
    )
    real_delete_tree = filesystem.delete_tree

    async def delete_and_reference(path):
        deleted = await real_delete_tree(path)
        if path.endswith("/race"):
            with db.transactional_orm_session() as session:
                session.add(SkillSetSkill(skill_set_id=group_id, skill_id=ids["race"], env="dev"))
        return deleted

    filesystem.delete_tree = delete_and_reference
    resolver = Mock(wraps=binding.resolve_for_bot)
    service._device_context_resolver_provider = lambda: SimpleNamespace(resolve_for_bot=resolver)
    factory = test_injector.get(SkillServiceFactory)
    factory._pool_layout_paths = Mock(return_value=None)
    factory._path_factory.get_bot_skills_local_dir = Mock(return_value=root)
    factory._device_fs_dispatcher.dispatch = Mock(return_value=filesystem)
    service._skill_service_factory = factory
    observer = Mock()
    service._security_hook_provider = lambda: observer
    service._security_observation_enabled = True
    statements = []

    @event.listens_for(db.engine, "before_cursor_execute")
    def sql(_conn, _cursor, statement, _params, _ctx, _many):
        statements.append(statement.lower())

    result = await service.delete_local_skills_batch(
        bot_id="bot", owner_id="owner", user_id="owner", skill_ids=frozenset(ids.values()),
    )

    assert len([sql for sql in statements if sql.startswith("delete from ac_skill ")]) == 1
    assert len([sql for sql in statements if "from ac_skill_version" in sql]) == 2
    assert result.deleted == {ids[name]: name for name in ("one", "two", "absent")}
    assert result.failed == {ids[name] for name in ("race", "network", "auth", "server")}
    for name, skill_id in ids.items():
        assert (skills.get_by_id(str(skill_id)) is None) == (name in result.deleted.values())
    assert guard.events == [("dev", "owner", "bot"), "release"]
    resolver.assert_called_once_with("bot", "owner")
    factory._device_fs_dispatcher.dispatch.assert_called_once()
    assert Counter(removes) == Counter(["one", "two", "race"])
    assert Counter(checks) == Counter(["one", "two", "absent", "skills-local", "race", "network", "auth", "auth", "server"])
    assert Counter(call.kwargs["path"] for call in baas.get_http_info.call_args_list) == {
        "/api/v1/file/list": 2,  # one cached lookup and one refresh after 401
        "/api/v1/file/remove": 1,
    }
    observer.record_deletions.assert_called_once_with(
        bot_id="bot", owner_id="owner", actor_id="owner",
        skill_ids=frozenset(result.deleted),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entries", "error", "delete"),
    [
        ([], None, False),
        (None, "could not confirm", False),
        ([{"name": "old", "is_dir": True}], None, True),
        ([{"name": "old", "is_dir": False}], "not a directory", False),
    ],
)
async def test_legacy_filesystem_requires_a_successful_parent_listing(entries, error, delete):
    from unittest.mock import AsyncMock
    from agentclaw.community.core.skill_center.factories import LocalSkillPackageStorage

    filesystem = SimpleNamespace(
        missing_directory_is_authoritative=False,
        list_dir=AsyncMock(return_value=entries),
        delete_tree=AsyncMock(return_value=True),
    )
    package = LocalSkillPackageStorage(filesystem, "/workspace/skills-local/old")

    if error:
        with pytest.raises(OSError, match=error):
            await package.delete_checked()
    else:
        assert await package.delete_checked()

    filesystem.list_dir.assert_awaited_once_with("/workspace/skills-local")
    if delete:
        filesystem.delete_tree.assert_awaited_once_with("/workspace/skills-local/old")
    else:
        filesystem.delete_tree.assert_not_awaited()
