"""Repository contracts owned by the ``identity`` domain.

Moved here by the ``core/repository`` consolidation. Every member is
``@abstractmethod``: an implementation that omits one fails at construction
naming the missing member, instead of raising ``AttributeError`` at the call
site. Domain imports are ``TYPE_CHECKING``-only — see the module docstring in
``core/repository/README.md`` for why that direction is load-bearing.
"""
from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Mapping
from typing import Any, Protocol, TYPE_CHECKING, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.access.models import AccessControlPolicyRecord, ConfigItemRecord, UserInfoRecord
    from agentclaw.community.core.caller_identity.contracts import CliCallTypeMutationResult, DraftCallTypeCompensationResult, DraftCallTypeMutationResult
    from agentclaw.community.core.caller_identity.models import McpCallType
    from agentclaw.community.core.execution_identity.contracts import (
        ExecutionIdentityBinding,
        ExecutionIdentityType,
    )
    from agentclaw.community.core.user_list.models import UserListEntry


@runtime_checkable
class PolicyRepository(Protocol):
    @abstractmethod
    def get_by_entity(self, *, entity_id: str, entity_type: str) -> AccessControlPolicyRecord | None:
        ...

    @abstractmethod
    def upsert_policy(self, *, entity_id: str, entity_type: str, policy: str) -> None:
        ...

    @abstractmethod
    def get_config_by_key(self, *, config_key: str, category: str, env: str) -> ConfigItemRecord | None:
        ...

    @abstractmethod
    def count_active_devices(self, *, env: str) -> int:
        ...

    # 用户表相关方法
    @abstractmethod
    def get_user_info(self, *, user_id: str, user_type: str) -> UserInfoRecord | None:
        ...

    @abstractmethod
    def list_users(self, *, user_type: str | None = None) -> list[UserInfoRecord]:
        ...

    @abstractmethod
    def upsert_user_info(self, *, user_id: str, user_type: str, status: str) -> None:
        ...

    @abstractmethod
    def count_compete_users_after_time(self, *, start_time: str) -> int:
        ...


@runtime_checkable
class CallerIdentityRepositoryProtocol(Protocol):
    @abstractmethod
    def replace_draft_cli_call_type(
        self,
        *,
        bot_pk: int,
        engine_type: str,
        cli_code: str,
        call_type: McpCallType,
        modifier_id: str,
        lock_key: str,
        lock_holder_user_id: str,
        lock_epoch: int | None,
        effective_server_codes: set[str] | None = None,
        effective_cli_codes: set[str] | None = None,
        collect_effective_cli_codes: Callable[[Mapping[str, Any]], set[str]] | None = None,
        allow_owner_transition: bool = False,
    ) -> CliCallTypeMutationResult:
        """Allow a final Owner aggregate only with trusted service authorization."""
        ...

    @abstractmethod
    def compensate_draft_cli_call_type(
        self,
        *,
        bot_pk: int,
        engine_type: str,
        cli_code: str,
        previous_explicit_call_type: McpCallType | None,
        modifier_id: str,
        expected_revision: int,
        expected_caller_config_revision: int,
        lock_key: str,
        lock_holder_user_id: str,
        lock_epoch: int | None,
        effective_server_codes: set[str] | None = None,
        effective_cli_codes: set[str] | None = None,
        collect_effective_cli_codes: Callable[[Mapping[str, Any]], set[str]] | None = None,
    ) -> bool: ...

    @abstractmethod
    def recompute_draft_call_type(
        self,
        *,
        bot_pk: int,
        collect_effective_codes: Callable[[Mapping[str, Any]], tuple[set[str], set[str]]],
    ) -> tuple[McpCallType, int, str] | None: ...

    @abstractmethod
    def list_draft_cli_call_types(
        self,
        bot_pk: int,
        engine_type: str,
    ) -> Mapping[str, McpCallType]: ...

    @abstractmethod
    def replace_draft_call_type(
        self,
        *,
        bot_pk: int,
        engine_type: str,
        server_code: str,
        call_type: McpCallType,
        modifier_id: str,
        effective_server_codes: set[str],
        effective_cli_codes: set[str] | None = None,
        collect_effective_cli_codes: Callable[[Mapping[str, Any]], set[str]] | None = None,
        lock_key: str,
        lock_holder_user_id: str,
        lock_epoch: int | None,
        allow_owner_transition: bool = False,
    ) -> DraftCallTypeMutationResult:
        """Persist MCP mode; final Caller-to-Owner defaults to denied."""
        ...

    @abstractmethod
    def compensate_draft_call_type(
        self,
        *,
        bot_pk: int,
        engine_type: str,
        server_code: str,
        previous_explicit_call_type: McpCallType | None,
        modifier_id: str,
        effective_server_codes: set[str],
        effective_cli_codes: set[str] | None = None,
        collect_effective_cli_codes: Callable[[Mapping[str, Any]], set[str]] | None = None,
        expected_revision: int,
        lock_key: str,
        lock_holder_user_id: str,
        lock_epoch: int | None,
    ) -> DraftCallTypeCompensationResult: ...

    @abstractmethod
    def list_draft_call_types(
        self,
        bot_pk: int,
        engine_type: str,
    ) -> Mapping[str, McpCallType]: ...


@runtime_checkable
class ExecutionIdentityRepositoryProtocol(Protocol):
    @abstractmethod
    def get_active(self, *, bot_pk: int, env: str | None = None) -> ExecutionIdentityBinding | None:
        """Read an ACTIVE binding in the server's env, or an explicit maintenance target env."""
        ...

    @abstractmethod
    def get_pending(self, *, bot_pk: int) -> ExecutionIdentityBinding | None: ...

    @abstractmethod
    def begin_pending(
        self,
        *,
        bot_pk: int,
        execution_workno: str,
        identity_type: ExecutionIdentityType,
        modifier_id: str,
    ) -> ExecutionIdentityBinding: ...

    @abstractmethod
    def record_credential_result(
        self,
        *,
        binding_id: int,
        authorization_id: str | None,
        credential_id: str | None,
        agent_id: str | None,
        credential_status: str | None,
        modifier_id: str,
    ) -> ExecutionIdentityBinding: ...

    @abstractmethod
    def activate_pending(
        self, *, binding_id: int, modifier_id: str
    ) -> ExecutionIdentityBinding: ...

    @abstractmethod
    def mark_failed(
        self, *, binding_id: int, failure_reason: str, modifier_id: str
    ) -> None: ...


@runtime_checkable
class UserListRepositoryProtocol(Protocol):
    """Read the current environment's exact membership record."""

    @abstractmethod
    def exists(
        self,
        *,
        entity_id: str,
        user_list_type: str,
        env: str | None = None,
        subject_type: str = "user",
        bot_type: str = "all",
    ) -> bool: ...

    @abstractmethod
    def get_entry(
        self,
        *,
        entity_id: str,
        user_list_type: str,
        env: str | None = None,
        subject_type: str = "user",
        bot_types: tuple[str, ...] = ("all",),
    ) -> UserListEntry | None: ...

    @abstractmethod
    def set_membership(
        self,
        *,
        entity_id: str,
        user_list_type: str,
        in_whitelist: bool,
        env: str | None = None,
        subject_type: str = "user",
        bot_type: str = "all",
        business_ext: str | None = None,
    ) -> None: ...


    @abstractmethod
    def has_rules(
        self, *, subject_type: str, user_list_type: str, env: str,
        bot_types: tuple[str, ...],
    ) -> bool: ...

    @abstractmethod
    def exists_any(
        self, *, entity_ids: tuple[str, ...], subject_type: str,
        user_list_type: str, env: str, bot_types: tuple[str, ...],
    ) -> bool: ...
