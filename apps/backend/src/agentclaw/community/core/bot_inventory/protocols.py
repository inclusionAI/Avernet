"""Replaceable seams consumed by the Bot inventory core."""

from __future__ import annotations

from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_inventory.types import (
    BotAction,
    BusinessSpaceRef,
    DisplayState,
    ServiceEditLockState,
    ServiceLifecycleCard,
)


@runtime_checkable
class BotInventoryBotPort(Protocol):
    """Core-side port for Bot management data consumed by inventory.

    Defined inside the consuming core module so core does not depend on the
    outward Service API package. DI binds the concrete BotService here.
    """

    def get_bot(self, bot_id: str, user_id: str) -> Mapping[str, Any]: ...

    def list_bots_by_conditions(
        self,
        public: str | None = None,
        bot_name: str | None = None,
        owner_name: str | None = None,
        bot_id: str | None = None,
        owner_id: str | None = None,
        engine: str | None = None,
        status: str | None = None,
        space_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
        bot_ids: list[str] | None = None,
        # Inventory cards never surface template_config, so inventory pulls
        # opt out of the batched template read.
        attach_templates: bool = True,
    ) -> Mapping[str, Any]: ...


@runtime_checkable
class DesktopBotInventoryPort(Protocol):
    """Core-side port for local desktop Bot data and lifecycle commands."""

    def list_user_bots(self, user_id: str) -> list[dict[str, Any]]: ...

    def verify_ownership(self, *, bot_id: str, user_id: str) -> None: ...

    def list_directory(
        self,
        *,
        machine_id: str,
        dir: str = "",
    ) -> dict[str, Any]: ...

    def list_devices(
        self,
        *,
        user_id: str,
        page: int = 1,
        page_size: int = 20,
        status: str | None = None,
    ) -> tuple[int, list[dict[str, Any]]]: ...

    def apply_passport_before_create(
        self,
        bot: dict[str, Any],
        user_id: str,
        machine_id: str,
        mount_path: str | None = None,
        avatar_url: str | None = None,
        engine_type: str | None = None,
    ) -> dict[str, Any]: ...

    def create_after_authorization(
        self,
        bot: dict[str, Any],
        user_id: str,
        machine_id: str,
        migration_path: str | None = None,
        mount_path: str | None = None,
        engine_type: str | None = None,
    ) -> dict[str, Any]: ...

    def read_owner_relationship_repair_state(
        self, *, bot_id: str, user_id: str
    ) -> dict[str, Any] | None:
        """Return the persisted owner-relationship repair marker, if any."""
        ...

    def write_owner_relationship_repair_state(
        self, *, bot_id: str, user_id: str, state: dict[str, Any]
    ) -> None:
        """Persist the owner-relationship repair marker on the Bot."""
        ...

    def restart(self, bot_id: str, user_id: str) -> dict[str, Any]:
        """Restart the Bot; raise DesktopBotServiceError on upstream failure."""
        ...

    def delete(self, bot_id: str, user_id: str) -> dict[str, Any]: ...

    def open_folder(
        self, *, bot_id: str, user_id: str, folder_path: str | None = None
    ) -> dict[str, Any]: ...


@runtime_checkable
class BotInventoryAccessPort(Protocol):
    """Batch Bot permission projection consumed by the inventory read model."""

    def get_operable_permission_levels(
        self,
        *,
        bots: Sequence[Mapping[str, Any]],
        user_id: str,
        env: str | None = None,
    ) -> dict[int, PermissionLevel]: ...

    def has_explicit_membership(
        self,
        *,
        bots: Sequence[Mapping[str, Any]],
        user_id: str,
        env: str | None = None,
    ) -> frozenset[int]:
        """Bot pks whose standing rests on an explicit collaborator row or ownership.

        The complement of the Space-synthesized answer in
        :meth:`get_operable_permission_levels`: a member of the Bot's Space
        reads cards at MEMBER there, but the edit/operations actions stay
        with the editors the Owner granted or approved (the product rule of
        迭代11 编辑权限申请审批策略 §3.1), and the inventory needs to tell
        the two origins apart to honour that. Owners are always in the set —
        ownership is the most explicit relation there is.
        """
        ...


@runtime_checkable
class BotInventoryTemplatePort(Protocol):
    """Page-slice template-config reader for the inventory read model.

    The listing fan-out deliberately skips template attachment (cost); this
    port is called with ONLY the returned page's template-backed bot ids and
    answers with the stored ``ac_templates.ext`` snapshot per bot.
    """

    def list_template_configs_by_bot_ids(
        self, bot_ids: list[str]
    ) -> dict[str, dict[str, Any]]: ...


@runtime_checkable
class BusinessSpaceContextProtocol(Protocol):
    """Minimal consumer-side business-space context API.

    Bot inventory is not the business-space owner.  Implementations may delegate
    to the owning module's official service API; the local fallback only models
    the personal space.
    """

    def resolve_current(
        self, *, owner_id: str, header_space_id: str | None
    ) -> BusinessSpaceRef: ...

    def bot_space(
        self,
        *,
        bot: Mapping[str, Any],
        owner_id: str,
        current_space: BusinessSpaceRef | None = None,
    ) -> BusinessSpaceRef | None: ...

    def assert_bot_visible_in_current_space(
        self, *, bot: Mapping[str, Any], owner_id: str, current_space: BusinessSpaceRef
    ) -> None: ...


@runtime_checkable
class ServiceLifecyclePort(Protocol):
    """Service-bot lifecycle seam; real implementation belongs to service line."""

    def display_state(self, *, bot: Mapping[str, Any]) -> DisplayState: ...

    def allowed_actions(self, *, bot: Mapping[str, Any]) -> Sequence[BotAction]: ...

    def cards_for_bots(
        self, *, bots: Sequence[Mapping[str, Any]]
    ) -> Mapping[str, Sequence[ServiceLifecycleCard]]: ...


@runtime_checkable
class ServiceEditLockPort(Protocol):
    """Batch service-Bot edit-lock projection consumed by inventory."""

    def states_for_bots(
        self, *, bots: Sequence[Mapping[str, Any]]
    ) -> Mapping[tuple[str, str], ServiceEditLockState]: ...
