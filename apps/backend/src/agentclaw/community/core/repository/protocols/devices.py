"""Repository contracts owned by the ``devices`` domain.

Moved here by the ``core/repository`` consolidation. Every member is
``@abstractmethod``: an implementation that omits one fails at construction
naming the missing member, instead of raising ``AttributeError`` at the call
site. Domain imports are ``TYPE_CHECKING``-only — see the module docstring in
``core/repository/README.md`` for why that direction is load-bearing.
"""
from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable
from typing import Any, Protocol, TYPE_CHECKING, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.devices.repository.record import (
        DataInitTriggerClaim,
        DataInitExecutionClaim,
        DeviceBindingRecord,
    )


@runtime_checkable
class DeviceBindingRepository(Protocol):
    """设备绑定仓库接口 Protocol.

    定义设备绑定记录的 CRUD 操作，支持设备生命周期管理。
    实现类必须提供完整的方法实现。
    """

    @abstractmethod
    def insert_binding(
        self,
        *,
        entity_id: str,
        entity_type: str,
        device_id: str,
        device_provider: str,
        env: str,
        device_props: dict[str, Any],
        status: str,
        apply_reason: str | None,
        applied_by: str,
    ) -> int:
        """插入新的设备绑定记录.

        Args:
            entity_id: 实体ID（用户工号或团队ID）
            entity_type: 实体类型（staff/team/proj）
            device_id: 设备唯一标识
            device_provider: 设备提供商（local/daas/arca）
            env: 环境标识（dev/pre/prod）
            device_props: 设备属性字典
            status: 初始状态（PENDING/ACTIVE/FAILED/RELEASED）
            apply_reason: 申请原因
            applied_by: 申请人ID

        Returns:
            新记录的绑定ID
        """
        ...

    @abstractmethod
    def get_by_id(self, binding_id: int) -> DeviceBindingRecord | None:
        """根据绑定ID获取设备绑定记录."""
        ...

    @abstractmethod
    def get_active_by_bot_and_owner(
        self, bot_id: str, owner_id: str
    ) -> "DeviceBindingRecord | None":
        """Return the Bot's current binding using an owner/entity locator.

        Resolve within the server tenant/environment. Missing Bot or binding
        returns None; multiple matching Bots raise BotLookupAmbiguousError,
        including a match without a binding. Does not authorize the caller.
        """
        ...

    @abstractmethod
    def get_by_device_id(self, device_id: str) -> DeviceBindingRecord | None:
        """根据设备ID获取最新的设备绑定记录."""
        ...

    @abstractmethod
    def release_binding(
        self,
        *,
        binding_id: int,
        release_reason: str | None,
        released_by: str,
    ) -> None:
        """释放设备，标记绑定记录为 RELEASED 状态."""
        ...

    @abstractmethod
    def release_arca_binding_if_current(
        self, *, binding_id: int, sandbox_id: str, release_reason: str | None, released_by: str,
    ) -> bool:
        """Release only the current active ARCA binding for the exact sandbox."""
        ...

    @abstractmethod
    def update_status(self, *, binding_id: int, status: str) -> None:
        """更新设备绑定状态."""
        ...

    @abstractmethod
    def update_status_and_alive_at(self, *, binding_id: int, status: str) -> None:
        """更新设备状态并刷新 alive 时间戳."""
        ...

    @abstractmethod
    def mutate_device_property(
        self, *, binding_id: int, device_id: str, key: str,
        mutate: Callable[[Any], Any],
    ) -> None:
        # Update one property under the write lock of the expected binding.
        ...

    @abstractmethod
    def read_clock_seconds(self) -> float:
        """Read binding storage's Unix clock for persisted probe intervals."""
        ...

    @abstractmethod
    def compare_and_set_device_property(
        self, *, binding_id: int, device_id: str, device_provider: str, status: str,
        key: str, expected: Any, value: Any, identity_props: dict[str, Any] | None = None,
        entity_id: str | None = None,
    ) -> bool:
        """Update one property under a row lock when its scoped identity still matches.

        A missing property compares equal to None. The provider, status,
        optional entity and identity properties are checked in the same
        transaction as the merge. Bindings have no tenant column: authorizing
        the owning Bot in its trusted tenant is the caller's responsibility.
        """
        ...

    @abstractmethod
    def has_exclusive_active_device_binding(
        self, *, binding_id: int, env: str, device_id: str, sandbox_id: str,
    ) -> bool:
        """Check environment-wide live binding and Bot aliases before restart.

        This deliberately checks all tenants for competing references. Provider
        inventory and its restart scope must also be verified by the caller.
        """
        ...

    @abstractmethod
    def update_device_props(self, *, binding_id: int, props: dict[str, Any]) -> None:
        """合并 ``props`` 到绑定的 device_props（保留其它键）。

        仅传入本次修改的 key（如 ``{"publish_id": ...}``），由仓储保留其它 key。
        用于刷新 teclaw 绑定上的 baas ``publish_id`` 状态读取句柄，以及
        singlebox 回填 adapter_port 等 BaaS 解析到的值。绑定不存在时静默忽略。
        """
        ...

    @abstractmethod
    def adopt_baas_restart_publish_if_matches(
        self,
        *,
        binding_id: int,
        request_id: str,
        workflow_baseline: int,
        publish_id: int,
    ) -> bool:
        """Persist an adopted workflow only for the unchanged restart intent."""
        ...

    @abstractmethod
    def transition_teclaw_publish_terminal(
        self,
        *,
        binding_id: int,
        bot_id: str,
        owner_id: str,
        publish_id: int,
        status: str,
    ) -> bool:
        """Atomically persist a guarded Teclaw terminal transition.

        The implementation reloads and locks ``binding_id`` in one
        transaction. It returns ``False`` without writes unless the binding is
        still PENDING, owned by Teclaw, and references ``publish_id``. On a
        match it updates the expected live bot first, then the binding. A bot
        update that does not match exactly one row raises and rolls back the
        transaction.
        """
        ...

    @abstractmethod
    def transition_baas_restart_terminal(
        self,
        *,
        binding_id: int,
        bot_id: str,
        owner_id: str,
        publish_id: int | str | None,
        request_id: str | None,
        status: str,
        expected_bot_ext: dict[str, Any] | None,
        bot_ext: dict[str, Any],
    ) -> bool:
        """Atomically persist a guarded BaaS restart terminal transition.

        Returns ``False`` without writes when the current Binding restart
        identity or Bot ext snapshot no longer matches this task. On a match,
        the Bot status/ext and Binding status advance in one transaction.
        """
        ...

    @abstractmethod
    def clear_baas_restart_intent_if_matches(
        self,
        *,
        binding_id: int,
        publish_id: int | None,
        request_id: str | None,
        keys: tuple[str, ...],
    ) -> bool:
        """Clear restart intent keys only while the task identity is current."""
        ...

    @abstractmethod
    def prepare_baas_desktop_restart(
        self,
        *,
        binding_id: int,
        bot_id: str,
        owner_id: str,
        expected_publish_id: str | None,
        bot_ext_patch: dict[str, Any],
        binding_props_patch: dict[str, Any],
    ) -> bool:
        """Persist an accepted Desktop restart while prior identity is current.

        An explicit user restart may move a ``PENDING``, ``ACTIVE``, or
        ``FAILED`` BaaS binding to ``PENDING``. Released or stopped bindings
        remain terminal and must not be revived.
        """
        ...

    @abstractmethod
    def list_bindings(
        self,
        *,
        env: str,
        entity_id: str | None,
        entity_type: str | None,
        status: str | None,
        page: int,
        page_size: int,
    ) -> tuple[int, list[DeviceBindingRecord]]:
        """查询设备绑定记录列表（分页）.

        ``env`` 必传 —— ac_bots / ac_entity_device_binding 表在 pre / prod
        共享同一 DB，仅靠 env 字段区分；不传 env 会跨环境串数据。caller
        通常传 ``get_current_env()``；如需扫全环境（admin / 迁移工具），
        显式分别传 "pre" / "prod" 两次。
        """
        ...

    @abstractmethod
    def list_active_caller_instance_bindings(
        self,
        *,
        bot_id: str,
        owner_id: str,
        env: str,
    ) -> list[DeviceBindingRecord]:
        """列出服务 Bot 在指定环境中的 ACTIVE caller 实例 binding。

        caller 实例由 ``apply_reason=caller_instance:{bot_id}`` 标识，且
        binding 的 ``entity_id`` 始终是服务 Bot owner；``applied_by`` 才是
        caller。这里只返回 BaaS staff binding，并按 ``device_id`` 去重。
        """
        ...

    @abstractmethod
    def list_active_caller_refresh_bindings(
        self, *, bot_id: str, entity_id: str, env: str,
    ) -> list[DeviceBindingRecord]:
        """List ACTIVE BaaS/ARCA Caller bindings for an exact stable Bot address.

        ``applied_by`` identifies the Caller. Return the latest binding for
        each device identity; BaaS Owner-token fanout retains its separate query.
        """
        ...

    @abstractmethod
    def count_non_released_bindings(
        self,
        *,
        entity_id: str,
        entity_type: str,
        env: str,
    ) -> int:
        """统计非释放状态的设备数量（用于配额检查）."""
        ...

    @abstractmethod
    def exists_device_id(self, *, device_id: str) -> bool:
        """检查设备ID是否已存在."""
        ...

    @abstractmethod
    def get_released_binding(self, *, device_id: str) -> DeviceBindingRecord | None:
        """获取已释放状态的设备绑定记录（用于重新申请时复用）."""
        ...

    @abstractmethod
    def reuse_binding(
        self,
        *,
        binding_id: int,
        device_props: dict[str, Any],
        apply_reason: str | None,
        applied_by: str,
        status: str = "PENDING",
    ) -> None:
        """重用已释放的设备绑定记录."""
        ...

    @abstractmethod
    def recover_baas_creation_binding_if_matches(
        self,
        *,
        bot_id: str,
        owner_id: str,
        device_id: str,
        entity_id: str,
        entity_type: str,
        env: str,
        device_props: dict[str, Any],
        apply_reason: str | None,
        applied_by: str,
    ) -> int | None:
        """Atomically link an unbound retained Bot to its matching BaaS binding."""
        ...

    @abstractmethod
    def detach_released_baas_desktop_binding_if_matches(
        self,
        *,
        binding_id: int,
        bot_id: str,
        owner_id: str,
        device_id: str,
        entity_id: str,
        env: str,
        expected_client_id: str,
        expected_callback_token: str,
    ) -> bool:
        """Detach one retained Bot from its matching released Desktop binding."""
        ...

    @abstractmethod
    def recover_baas_desktop_creation_binding_if_matches(
        self,
        *,
        binding_id: int,
        bot_id: str,
        owner_id: str,
        device_id: str,
        entity_id: str,
        env: str,
        expected_client_id: str,
        expected_callback_token: str,
        device_props: dict[str, Any],
        apply_reason: str | None,
        applied_by: str,
    ) -> bool:
        """Recover a released or pending orphan from this Desktop create.

        The claimed Bot, ownership scope, environment, provider, status, current
        links, and persisted Desktop callback credentials are checked atomically.
        """
        ...

    @abstractmethod
    def claim_pool_data_init_trigger_if_ready(
        self,
        *,
        binding_id: int,
        device_id: str,
        startup_identity: str,
    ) -> DataInitTriggerClaim | None:
        """Return a fenced dispatch lease once Binding and Bot are ready."""
        ...

    @abstractmethod
    def release_pool_data_init_trigger_if_matches(
        self,
        *,
        binding_id: int,
        device_id: str,
        startup_identity: str,
        claim_token: str,
    ) -> bool:
        """Release the matching Pool trigger lease after dispatch failure."""
        ...

    @abstractmethod
    def update_pool_data_init_ext_if_claim_matches(
        self, *, bot_id: str, owner_id: str, claim: DataInitExecutionClaim,
        updates: dict[str, Any],
    ) -> bool:
        """Atomically validate the worker claim, merge Bot.ext and renew its lease.

        Empty updates only validate/renew. False means the worker was superseded;
        persistence errors must propagate.
        """
        ...

    @abstractmethod
    def get_active_engine_by_device_id(self, *, device_id: str) -> str:
        """通过设备ID获取Bot的 active_engine."""
        ...

    @abstractmethod
    def batch_update_env(self, *, binding_ids: list[int], env: str) -> int:
        """批量更新环境字段."""
        ...

    @abstractmethod
    def get_by_ids(self, binding_ids: list[int]) -> list[DeviceBindingRecord]:
        """根据ID列表批量获取绑定记录."""
        ...

    @abstractmethod
    def update_bot_start_status(self, *, binding_id: int, status: str, message: str | None) -> None:
        """更新 ac_bots 表 ext 字段中的启动状态."""
        ...

    @abstractmethod
    def transition_layout_startup_status_if_matches(
        self,
        *,
        binding_id: int,
        startup_identity: str,
        status: str,
        message: str | None,
    ) -> bool:
        """Persist a layout callback only while its startup is current."""
        ...

    @abstractmethod
    def update_bot_status_on_device_active(self, *, binding_id: int) -> None:
        """设备变 ACTIVE 时将 PENDING/PROVISIONING Bot 更新为 ACTIVE."""
        ...

    @abstractmethod
    def update_bot_status_on_device_failed(self, *, binding_id: int) -> None:
        """设备变 FAILED 时更新关联 Bot 状态为 FAILED."""
        ...


@runtime_checkable
class OssToNasRecordRepository(Protocol):
    """OSS → NAS 迁移记录仓库接口."""

    @abstractmethod
    def get_record(
        self,
        staff_no: str,
        bot_id: str,
        env: str | None = None,
    ) -> Any | None:
        """按 staff_no + bot_id 查询单条迁移记录.

        Args:
            env: 环境标 (pre/prod)，若不传则自动获取当前环境.
        """
        ...

    @abstractmethod
    def query_records_by_batch(
        self,
        env: str,
        batch_no: str,
        sub_batch_no: str,
        status_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        """按批次查询迁移记录，可按 storage_status 过滤."""
        ...

    @abstractmethod
    def update_status(
        self,
        staff_no: str,
        bot_id: str,
        new_status: str,
        env: str | None = None,
    ) -> None:
        """更新单条记录的 storage_status."""
        ...

    @abstractmethod
    def insert_record(
        self,
        staff_no: str,
        bot_id: str,
        env: str,
        batch_no: str,
        sub_batch_no: str,
        bot_info: dict[str, Any] | None = None,
        storage_status: str = "oss",
    ) -> dict[str, Any]:
        """插入一条迁移记录."""
        ...

    @abstractmethod
    def update_record(
        self,
        staff_no: str,
        bot_id: str,
        updates: dict[str, Any],
        env: str | None = None,
    ) -> dict[str, Any]:
        """更新单条记录的指定字段，返回更新后的记录."""
        ...

    @abstractmethod
    def delete_record(
        self,
        staff_no: str,
        bot_id: str,
        env: str | None = None,
    ) -> bool:
        """删除单条迁移记录，返回是否删除成功."""
        ...

    @abstractmethod
    def batch_update_status(
        self,
        env: str,
        batch_no: str,
        sub_batch_no: str,
        new_status: str,
    ) -> int:
        """批量更新批次记录的 storage_status，返回影响行数."""
        ...
