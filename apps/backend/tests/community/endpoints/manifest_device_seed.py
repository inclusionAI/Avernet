"""Device reads for Manifest endpoint cases with an unprovisioned test bot."""

from agentclaw.community.core.devices.services.device_context import DeviceContext
from agentclaw.community.core.devices.services.device_filesystem import (
    DeviceFileSystem,
)
from agentclaw.community.core.services.identity import IdentityService
from agentclaw.community.core.services.resource_file_service import ResourceFileService
from tests.community.framework import bind_overrides


class _EmptyWorkspace(DeviceFileSystem):
    """The workspace exists and lists successfully with no entries."""

    async def list_dir(self, _path: str, *, recursive: bool = False) -> list[dict]:
        return []


async def _empty_identity_contents(_self, *_args, **_kwargs) -> dict[str, str]:
    return {}


def seed_empty_identity(world) -> None:
    bind_overrides(
        world, IdentityService, {"read_bot_file_contents": _empty_identity_contents}
    )


def seed_empty_manifest_device(world) -> None:
    seed_empty_identity(world)
    workspace = _EmptyWorkspace()

    def resolve_workspace_io(
        _service,
        *,
        entity_id: str,
        bot_id: str,
        **_kwargs,
    ) -> tuple[DeviceContext, DeviceFileSystem]:
        context = DeviceContext(
            provider="local",
            conn_info={},
            binding_id=0,
            bot_id=bot_id,
            user_id=entity_id,
        )
        return context, workspace

    async def list_entries(service, **kwargs):
        kwargs.setdefault("device_fs", workspace)
        return await ResourceFileService.list_entries(service, **kwargs)

    bind_overrides(
        world,
        ResourceFileService,
        {"list_entries": list_entries, "resolve_workspace_io": resolve_workspace_io},
    )


def seed_empty_default_scope(world, engine_type: str) -> None:
    """Seed the real platform Default scope required to record policy exclusions."""
    from agentclaw.community.core.models.skill import SkillSet
    from agentclaw.community.plugin_api.database import DatabasePlugin
    from agentclaw.community.utils.env_utils import get_current_env

    with world.get(DatabasePlugin).orm_session() as session:
        if (
            session.query(SkillSet)
            .filter_by(
                is_default=True,
                engine_type=engine_type,
                bolt_id="",
                env=get_current_env(),
            )
            .first()
            is None
        ):
            session.add(
                SkillSet(
                    name="default",
                    user_id="",
                    bolt_id="",
                    engine_type=engine_type,
                    is_default=True,
                    is_active=True,
                    env=get_current_env(),
                )
            )
