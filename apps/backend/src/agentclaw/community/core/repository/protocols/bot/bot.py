"""Repository contracts owned by the ``bot`` domain.

Moved here by the ``core/repository`` consolidation. Every member is
``@abstractmethod``: an implementation that omits one fails at construction
naming the missing member, instead of raising ``AttributeError`` at the call
site. Domain imports are ``TYPE_CHECKING``-only — see the module docstring in
``core/repository/README.md`` for why that direction is load-bearing.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.bot_management.render_screen.models import (
        RenderScreenRecord,
    )
    from agentclaw.community.core.bot_management.repository.models import (
        BotRestartLockRecord,
    )
    from agentclaw.community.core.skills_pool.types import InitialSkillLayoutSelection


@runtime_checkable
class BotRepository(Protocol):
    """Protocol for bot repository implementations.

    Implementation: a single unified ORM body
    (plugins.bot_repository.BotRepository) runs on both prod
    OceanBase and local SQLite via the injected DatabasePlugin.
    """

    @abstractmethod
    def list_for_bot_pagination(
        self, user_id: str, *, bot_id: str | None = None,
        owner_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Complete live owner/collaborator metadata in the current tenant/env.

        Deduplicate immutable Bot PK; order creation descending (null last),
        then PK ascending. Optional exact business ID/current owner filters
        restrict the SQL query, not a post-fetch single-Bot filter. No runtime
        enrichment or silent truncation; metadata failures propagate.
        """
        ...

    @abstractmethod
    def insert(self, bot_data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new bot record."""
        ...

    @abstractmethod
    def insert_with_initial_skill_layout(
        self,
        bot_data: Dict[str, Any],
        *,
        layout: InitialSkillLayoutSelection | None,
    ) -> Dict[str, Any]:
        """Create a Bot and its selected initial layout in one transaction."""
        ...

    @abstractmethod
    def get_by_id_and_owner(
        self,
        bot_id: str,
        owner_id: str,
        *,
        execution_options: dict | None = None,
        env: str | None = None,
        include_tenant: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Get bot by bot_id and its current owner_id.

        This method retains its authorization-sensitive historical meaning.
        Boundary code that accepts an old field named ``owner_id`` as either
        an entity locator or current owner must use ``BotAddressResolver``.

        ``execution_options`` is forwarded to the SQLAlchemy query via
        ``Query.execution_options`` so callers can opt out of cross-cutting
        guards (e.g. ``{"skip_avernet_tenant_guard": True}`` for the
        refresh-token callback, which is served under ``/api`` and thus runs
        under the DEFAULT tenant but must resolve an external-tenant bot).
        ``None`` means no override — preserves existing behavior.

        ``env`` optionally overrides the runtime data environment for admin
        cross-env corrections; ``None`` keeps the current-env scoping.
        ``include_tenant`` adds the private tenant locator only for a unique match.
        """
        ...

    @abstractmethod
    def get_live_by_id_owner_and_env(
        self, *, bot_id: str, owner_id: str, env: str
    ) -> list[dict[str, Any]]:
        """Get all live exact matches in an explicitly selected environment."""
        ...

    @abstractmethod
    def update_ext_by_id_owner_and_env(
        self,
        *,
        bot_id: str,
        owner_id: str,
        env: str,
        ext: dict[str, Any],
    ) -> dict[str, Any]:
        """Update ``ext`` only when exactly one live explicit-env row matches."""
        ...

    @abstractmethod
    def get_by_id(self, bot_id: str) -> Optional[Dict[str, Any]]:
        """Get bot by bot_id only (no owner check).

        Used when reading bot metadata (like active_engine) without
        verifying ownership. For permission checks, use get_by_id_and_owner.
        """
        ...

    @abstractmethod
    def classify_forum_recipient(self, bot_id: str) -> tuple[str, str | None]:
        """Classify one bare Bot ID in the current tenant and environment.

        Return live with its owner, deleted without an owner, or missing/ambiguous.
        The classification is a single read snapshot, not a lifecycle lock.
        """
        ...

    @abstractmethod
    def list_live_by_bot_id(self, bot_id: str) -> List[Dict[str, Any]]:
        """List ALL live rows sharing this bot_id in this env (no .first()).

        共享 bot_id(如 ``default``,每用户一行)与启动订正的归属判定
        都依赖看到全部 live 行。
        """
        ...

    @abstractmethod
    def get_by_id_and_entity(
        self, bot_id: str, entity_id: str
    ) -> Optional[Dict[str, Any]]:
        """Get one live Bot by exact bot and entity identifiers in this env."""
        ...

    @abstractmethod
    def get_by_pk(self, bot_pk: int) -> Optional[Dict[str, Any]]:
        """Get one live Bot by its immutable database primary key in this env."""
        ...

    @abstractmethod
    def list_matches_by_current_owner(
        self, bot_id: str, owner_id: str
    ) -> List[Dict[str, Any]]:
        """List at most two live Bots by exact human owner in this tenant/env.

        An entity identifier with the same spelling is not an owner match.
        Callers must reject multiple matches rather than select arbitrarily.
        """
        ...

    @abstractmethod
    def list_matches_by_legacy_locator(
        self, bot_id: str, locator: str
    ) -> List[Dict[str, Any]]:
        """List live Bots whose entity or current owner matches ``locator``.

        This is the compatibility lookup for old API fields named
        ``owner_id``.  Returning every match lets the caller reject ambiguous
        data instead of selecting an arbitrary row with ``first()``.
        """
        ...

    @abstractmethod
    def get_unique_by_id(self, bot_id: str) -> Optional[Dict[str, Any]]:
        """Get one live Bot by id or raise when the caller scope is ambiguous."""
        ...

    @abstractmethod
    def list_by_owner(
        self, owner_id: str, page: int = 1, page_size: int = 20
    ) -> tuple[int, List[Dict[str, Any]]]:
        """List bots by owner_id with pagination.

        Scoped by current env AND tenant (via the ``BotModel`` avernet_tenant
        guard). Callers that key semantics off this — ``is_first_bot``,
        ``delete_bot`` earliest-protection, ``create_bot_for_others`` owner
        lookup — must be aware the result reflects only the current tenant.
        """
        ...

    @abstractmethod
    def list_live_bot_ids_by_owner(self, owner_id: str) -> list[str]:
        """Every live ``bot_id`` this owner has, in one query.

        Unpaginated and id-only on purpose: it exists so a caller holding a set
        of bot ids can drop the dead ones without issuing a lookup per id.
        Returning ids rather than rows keeps that cheap even for an owner with
        many bots.

        Scoped by current env AND tenant, like its siblings, and excludes
        soft-deleted rows — so "in this list" means "live for this owner right
        now".
        """
        ...

    @abstractmethod
    def get_live_bots_by_pks(self, bot_pks: list[int]) -> list[dict[str, Any]]:
        """Read all live Bots for exact primary keys in one query.

        Primary keys are immutable row identities and avoid the shared-``bot_id``
        ambiguity. The query remains environment/tenant scoped, soft-deleted rows
        are excluded, and the result retains the full projection callers need.
        An empty input returns an empty list without a database read.
        """

    @abstractmethod
    def page_live_bots_by_pks(
        self, bot_pks: list[int], *, exclude_owner_id: str, entity_pairs: list[tuple[str, str]] | None,
        page: int, page_size: int, stage: str | None = None,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Page live relation targets by stable PK; optional app scope is exact entity pairs.

        None means a human listing, an empty list means no application scope.
        Historical collaborator owner snapshots are never used to locate Bots.
        Current Owners are excluded from their own collaboration collection.
        Optional stage filters only service Bots before count/pagination, using
        the canonical published-runtime selection. Other kinds are unchanged.
        """
        ...

    @abstractmethod
    def get_live_bot_owners_by_entity(self, pairs: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
        """Current personnel owners for exact stable Bot addresses, in one scoped read."""
        ...

    @abstractmethod
    def filter_live_bots(self, pairs: list[tuple[str, str]]) -> set[tuple[str, str]]:
        """Which of these ``(bot_id, owner_id)`` bots are live, in one query.

        The many-owner sibling of :meth:`list_live_bot_ids_by_owner`, and it
        exists because a caller may hold bots belonging to *several* owners — an
        application's grants, for instance, which cover bots the delegating user
        collaborates on rather than owns. Filtering those against one owner's
        live ids would silently drop every shared one.

        **Keyed on the pair, not the bare id.** ``ac_bots`` has no unique key on
        ``bot_id``: with the legacy ``default`` convention, an id-only query
        reports a soft-deleted bot as live whenever *any* owner still has a
        live bot of that id, so a grant whose bot is gone keeps being advertised
        as reachable. The owner is on every grant record, so there is nothing to
        discover.

        Returns a set for direct membership testing, and never more pairs than
        it was given. An empty input returns an empty set without querying.

        Scoped by current env AND tenant, like its siblings, and excludes
        soft-deleted rows.
        """
        ...

    @abstractmethod
    def list_by_owner_or_collaborator(
        self, owner_id: str, page: int = 1, page_size: int = 20
    ) -> tuple[int, List[Dict[str, Any]]]:
        """List bots owned by the user or collaboratively managed by the user."""
        ...

    @abstractmethod
    def list_by_entity(
        self,
        entity_id: Optional[str] = None,
        entity_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[int, List[Dict[str, Any]]]:
        """List bots by entity with pagination."""
        ...

    @abstractmethod
    def list_by_conditions(
        self,
        public: Optional[str] = None,
        bot_name: Optional[str] = None,
        owner_name: Optional[str] = None,
        bot_id: Optional[str] = None,
        owner_id: Optional[str] = None,
        engine: Optional[str] = None,
        status: Optional[str] = None,
        space_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
        bot_ids: list[str] | None = None,
        stage: str | None = None,
    ) -> tuple[int, List[Dict[str, Any]]]:
        """List bots by conditions with pagination.

        ``bot_ids`` restricts the result to an explicit set. ``None`` means no
        restriction; an **empty list means none**, and the two must stay
        distinguishable — collapsing them would turn "this caller may reach no
        bots" into "show everything".

        ``owner_id`` scopes to a single owner (exact), ``space_id`` to a
        business Space (exact after canonical string persistence), ``engine``
        filters on the active engine (exact), and ``status`` filters on lifecycle
        status (exact). All are optional and additive.
        ``stage`` selects service Bots with that runtime before pagination;
        other Bot kinds retain the existing matching behavior.
        """
        ...

    @abstractmethod
    def list_by_search(
        self,
        public: Optional[str] = None,
        search: Optional[str] = None,
        page: int | None = 1,
        page_size: int | None = 20,
    ) -> tuple[int, List[Dict[str, Any]]]:
        """List bots with pagination and search."""
        ...

    @abstractmethod
    def list_public_bots_by_owner_bot_pairs(
        self, pairs: List[tuple[str, str]]
    ) -> List[Dict[str, Any]]:
        """Live public bots matching any ``(bot_id, owner_id)`` pair, this env."""
        ...

    @abstractmethod
    def list_metadata_locator_candidates(
        self, pairs: List[tuple[str, str]],
    ) -> Dict[tuple[str, str], List[Dict[str, Any]]]:
        """At most two live candidates per metadata pair, this tenant/env.

        At most 100 distinct pairs; empty input returns {}. Owner/entity
        matches (marked by private bool ``_metadata_locator_match``, using
        database comparison semantics) take precedence over bare-ID candidates;
        default never falls back to bare ID. The consumer must reject ambiguity and validate any
        retained BCN reference before accepting a nonmatching locator.
        This is a display lookup, not an authorization grant.
        """
        ...

    @abstractmethod
    def list_bots_by_owner_bot_pairs(
        self,
        pairs: List[tuple[str, str]],
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[int, List[Dict[str, Any]]]:
        """List live Bots matching exact ``(bot_id, owner_id)`` pairs."""
        ...

    @abstractmethod
    def list_catalog_bots_by_owner_bot_pairs(
        self, pairs: List[tuple[str, str]],
    ) -> List[Dict[str, Any]]:
        """Stage-enriched first ``len(pairs)`` matches, without COUNT.

        Same tenant/env/deletion scope and newest-first ordering as
        list_bots_by_owner_bot_pairs(page=1, page_size=len(pairs)). At most
        100 input pairs; empty input returns []. This grants no permissions.
        """
        ...

    @abstractmethod
    def list_bots_by_classification_addresses(
        self, pairs: List[tuple[str, Optional[str]]],
    ) -> List[Dict[str, Any]]:
        """Live Bots for classification-batch addresses, with a stage each.

        ``(bot_id, entity_id)`` matches one row exactly; ``(bot_id, None)``
        resolves only a unique live bot id (ambiguous contributes nothing).
        Items carry the classification allowlist only — ``bot_id``,
        ``entity_id``, ``bot_type`` and the three-way ``stage``. Misses are
        silent; order is not guaranteed. This grants no permissions.
        """
        ...

    @abstractmethod
    def resolve_bot_stages_by_pks(self, bot_pks: List[int]) -> Dict[int, str]:
        """The classification stage per bot primary key (absent → omitted)."""
        ...

    @abstractmethod
    def list_domain_bots(
        self,
        page: int | None = None,
        page_size: int | None = None,
        keyword: str | None = None,
    ) -> tuple[int, List[Dict[str, Any]]]:
        """List domain bots (bots with ext.is_domain_bot=true).

        Domain bots are identified by checking the ext JSON field for is_domain_bot=true.
        Supports optional keyword search on bot_name.
        When page/page_size are omitted, returns all matching results.
        """
        ...

    @abstractmethod
    def update_by_owner(
        self, bot_id: str, owner_id: str, update_data: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """Update bot record by bot_id and owner_id."""
        ...

    @abstractmethod
    def claim_provisioning(
        self,
        bot_id: str,
        owner_id: str,
        *,
        reclaim_after_seconds: Optional[int] = None,
    ) -> bool:
        """Atomically move a PENDING, unbound record to PROVISIONING (W8).

        One conditional update: ``True`` for the caller that flipped it, ``False``
        for every other — the record is bound, already claimed, or gone. The
        durable claim ``provision_bot`` takes before step 2's work begins, so an
        at-least-once re-invocation cannot provision the same bot twice.

        With ``reclaim_after_seconds`` a claim that is still unbound and older
        than that (on the database clock) is taken over instead of refused:
        the holder that died mid-provisioning left nothing to release it. One
        conditional update as well, so of two reclaimers only one wins.
        """
        ...

    @abstractmethod
    def update_space_by_owner(
        self,
        *,
        bot_id: str,
        owner_id: str,
        space_id: int,
        env: str | None = None,
    ) -> Optional[Dict[str, Any]]:
        """Atomically replace the structured Space assignment of an owned Bot.

        ``env`` optionally overrides the runtime data environment for admin
        cross-env corrections; ``None`` keeps the current-env scoping.
        """
        ...

    @abstractmethod
    def compare_and_set_ext(
        self,
        *,
        bot_id: str,
        owner_id: str,
        expected_ext: Optional[Dict[str, Any]],
        ext: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Replace ``ext`` only when the full stored value is unchanged."""
        ...

    @abstractmethod
    def soft_delete_by_owner(self, bot_id: str, owner_id: str) -> bool:
        """Soft delete a bot by bot_id and owner_id."""
        ...

    @abstractmethod
    def get_by_id_including_soft_deleted(self, bot_id: str) -> Optional[Dict[str, Any]]:
        """Read one Bot row regardless of ``is_delete`` (teardown/reconcile only).

        The ordinary lookups all filter ``is_delete == 0``, so post-soft-delete
        readers (accs retire revision — soft delete bumps the row's
        ``gmt_modified`` to the delete moment, and that value must stay
        re-readable for retries/reconcile) would read ``None``. Returns the
        row dict, or ``None`` when no such bot_id exists in this env. Never
        used for user-facing reads: a deleted row must not be treated as live.
        """
        ...

    @abstractmethod
    def count_by_owner(
        self,
        owner_id: str,
        exclude_bot_type: str | None = None,
        *,
        exclude_active_engine: str | None = None,
        exclude_identity_inheriting: bool = False,
    ) -> int:
        """Count bots by owner_id.

        Scoped by current env AND tenant (via the ``BotModel`` avernet_tenant
        guard); see :meth:`list_by_owner`.

        Args:
            owner_id: Owner user ID.
            exclude_bot_type: If provided, exclude bots with this bot_type from the count.
                Used to exclude desktop bots from cloud bot limits.
            exclude_active_engine: Optional case-insensitive engine exclusion for
                quota checks. NULL engines still count. Default counts all engines.
            exclude_identity_inheriting: If provided, exclude bots that inherit
                another bot's identity. Those hold no passport of their own, so
                they consume no identity slot.
        """
        ...

    @abstractmethod
    def count_cloud_bots_in_personal_space(
        self,
        *,
        owner_id: str,
        personal_space_id: int | None,
        env: str | None = None,
    ) -> int:
        """Count an owner's live Bots in their logical Personal Space.

        Legacy rows with ``space_id IS NULL`` belong to that same scope and are
        included alongside the numeric Personal Space id when one exists.
        Desktop and TeClaw Bots do not consume quota and are excluded.
        An explicit ``env`` targets a specific environment for admin
        cross-env corrections.
        """
        ...

    @abstractmethod
    def count_cloud_bots_by_space(
        self,
        *,
        space_id: int,
        env: str | None = None,
    ) -> int:
        """Count live quota-consuming Bots in one Space across owners.

        Desktop and TeClaw Bots are excluded. An explicit ``env`` targets a
        specific environment for admin cross-env corrections.
        """
        ...

    @abstractmethod
    def exists_by_owner_and_bot_id(self, owner_id: str, bot_id: str) -> bool:
        """Check if a bot with specific bot_id exists for the owner."""
        ...

    @abstractmethod
    def count_identity_bot_children(self, bot_id: str, *, owner_id: str) -> int:
        """How many live Bots inherit identity from ``bot_id``.

        Guards deletion of an identity Bot: while any live Bot depends on its
        passport, deleting the source would strand them with no identity and no
        way to be re-pointed. Soft-deleted Bots are not counted.
        """
        ...

    @abstractmethod
    def exists_by_owner_and_bot_type(self, owner_id: str, bot_type: str) -> bool:
        """Check if the owner has a live Bot of the requested type."""
        ...

    @abstractmethod
    def is_soft_deleted(self, bot_id: str, entity_id: str) -> bool:
        """Whether a soft-deleted Bot already exists for this bot and entity.

        Every ordinary lookup filters ``is_delete == 0``, so a caller that
        must tell "already deleted" apart from "never landed" cannot use
        them: both answer ``None``. This is that distinction, scoped to the
        current env like every other query on the table.
        """
        ...

    @abstractmethod
    def exists_by_bot_name(self, bot_name: str) -> bool:
        """Check if a bot with specific bot_name exists globally."""
        ...

    @abstractmethod
    def get_by_bot_name(self, bot_name: str) -> Optional[Dict[str, Any]]:
        """Get bot by bot_name."""
        ...

    @abstractmethod
    def get_by_binding_id(self, binding_id: int) -> Optional[Dict[str, Any]]:
        """Get bot by binding_id."""
        ...

    @abstractmethod
    def get_device_provider_by_bot_id_and_owner(
        self, bot_id: str, owner_id: str
    ) -> Optional[Dict[str, Any]]:
        """Get device_provider info by bot_id and owner_id."""
        ...

    @abstractmethod
    def get_device_provider_by_bot_id(self, bot_id: str) -> Optional[Dict[str, Any]]:
        """Get device_provider info by bot_id (no owner_id required)."""
        ...

    @abstractmethod
    def search_bots(
        self,
        key: Optional[str] = None,
        bot_status: Optional[str] = None,
        public: Optional[str] = None,
        owner_id: Optional[str] = None,
        service_status_list: Optional[List[str]] = None,
        bot_type: Optional[str] = None,
        active_engine: Optional[str] = None,
        collaborator_user_id: Optional[str] = None,
        bot_id: Optional[str] = None,
        provider: Optional[str] = None,
        template_type: Optional[str] = None,
        bot_status_list: Optional[List[str]] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[int, List[Dict[str, Any]]]:
        """
        搜索 bots，关联发布记录。

        Args:
            key: 模糊搜索 bot_name 或 owner_name
            bot_status: ac_bots.status 过滤
            bot_status_list: ac_bots.status IN 过滤（与 bot_status 同时给出时叠加）；避免调用方为多个状态各查一次
            public: ac_bots.public 过滤
            owner_id: ac_bots.owner_id 过滤
            service_status_list: 服务状态列表过滤（不影响 bot 返回）
            bot_type: ac_bots.bot_type 过滤（如 "personal" 或 "service"）
            active_engine: ac_bots.active_engine 过滤（如 "openclaw"、"claude_code"、"aicoding"）
            collaborator_user_id: 协作者用户 ID，用于过滤该用户参与的 bot
            bot_id: ac_bots.bot_id 精确过滤
            provider: device_provider 过滤（如 "arca"、"daas"、"local"、"baas"）
            template_type: ac_bots.template_type 过滤
            page: 页码
            page_size: 每页数量

        Returns:
            (total, items) items 中每条记录包含 bot 和 publish 字段，
            当 collaborator_user_id 存在时，每条记录还包含 user_role 字段
        """
        ...

    @abstractmethod
    def search_bots_for_health_scan(
        self,
        bot_type: str,
        page_size: int = 50,
        exclude_status_list: Optional[List[str]] = None,
        after_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        单表有界 keyset 分页读取指定 bot_type 的 bots（生命周期健康扫描专用）。

        与 :meth:`search_bots` 的刻意差异——那条路径每页都要
        ``ac_bots ⟕ ac_bot_publish`` JOIN + ``COUNT(*)`` + 跨表 ``gmt_create``
        排序，在 OceanBase 上是全表扫描（线上曾因此每轮触发 4012 10s
        查询超时），不能出现在每 2 分钟一轮的后台扫描里：

        - 不 JOIN 发布表、不计算总数（无 ``COUNT(*)``）
        - 状态排除（如 RELEASED）下推到 SQL，而不是取回后在内存过滤
        - keyset 分页（``id > after_id``，按主键 ``id`` 升序）：扫描自身
          会在一轮内把部分 bot 置为 RELEASED，offset 分页会使后续页整体
          左移而漏检，keyset 从上一页末尾精确续读；等值过滤列与 ``id``
          一起组成索引尾部范围扫描，配套操作员索引为
          ``(avernet_tenant, env, bot_type, is_delete, id)``

        Args:
            bot_type: ac_bots.bot_type 过滤（如 "desktop"）
            page_size: 每页数量
            exclude_status_list: ac_bots.status NOT IN 排除列表
            after_id: keyset 续读游标（仅返回 ``id > after_id`` 的行；
                ``None`` 表示从头开始）

        Returns:
            bots 列表（``to_dict()`` 投影，无 publish 字段）
        """
        ...

    @abstractmethod
    def list_active_bots_by_entity(
        self,
        entity_id: str,
        entity_type: Optional[str] = None,
        bot_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """根据 entity_id 查询激活的 bot.

        Args:
            entity_id: 实体 ID（用户 ID）
            entity_type: 实体类型（可选）
            bot_type: bot 类型过滤（可选，如 "personal" 或 "service"）

        Returns:
            激活的 bot 列表，每项包含 bot_id, binding_id, owner_id 等字段
        """
        ...


@runtime_checkable
class BotRestartLockRepositoryProtocol(Protocol):
    """Protocol for the bot restart idempotency lock repository.

    The lock is keyed on ``(env, entity_id, bot_id)`` and backed by a
    UNIQUE constraint on ``ac_bot_restart_lock`` — that constraint is the
    guard. A single unified ORM body
    (``plugins.bot_restart_lock_repository.BotRestartLockRepository``) runs
    on both prod OceanBase and local SQLite via the injected DatabasePlugin.
    """

    @abstractmethod
    def acquire(
        self, env: str, entity_id: str, bot_id: str, holder_user_id: str
    ) -> Optional[BotRestartLockRecord]:
        """Acquire the lock by inserting a row.

        Stamps a random ``lock_token`` (fencing token) on the row and returns
        the inserted record (carrying that token) on success, or ``None`` if a
        row for ``(env, entity_id, bot_id)`` already exists (UNIQUE violation).
        The caller must keep the token and pass it to ``release`` so a delete
        only ever removes the exact row it acquired.
        """
        ...

    @abstractmethod
    def get(
        self, env: str, entity_id: str, bot_id: str
    ) -> Optional[BotRestartLockRecord]:
        """Return the lock row for ``(env, entity_id, bot_id)`` if present."""
        ...

    @abstractmethod
    def get_if_stale(
        self,
        env: str,
        entity_id: str,
        bot_id: str,
        ttl_seconds: int,
        *,
        use_modified: bool = False,
    ) -> Optional[BotRestartLockRecord]:
        """Return the lock row only if it is older than ``ttl_seconds``.

        Staleness is evaluated DB-side (comparing ``gmt_create`` by default, or
        ``gmt_modified`` when ``use_modified=True`` for heartbeat-renewed locks,
        against the database clock) to avoid app/DB clock-skew. Returns ``None``
        when no row exists or the existing row is still fresh.
        """
        ...

    @abstractmethod
    def renew(self, env: str, entity_id: str, bot_id: str, lock_token: str) -> bool:
        """Renew the lock heartbeat by updating ``gmt_modified`` on the DB clock.

        Compare-and-update: sets ``gmt_modified`` to DB ``NOW()`` only when
        ``(env, entity_id, bot_id)`` matches the active ``lock_token``.
        Returns ``True`` if the row is still owned by ``lock_token`` (including
        same-second updates where a driver reports 0 changed rows), or ``False``
        if the lock is absent or owned by a different token.
        """
        ...

    @abstractmethod
    def release_if_stale(
        self,
        env: str,
        entity_id: str,
        bot_id: str,
        lock_token: str,
        ttl_seconds: int,
        *,
        use_modified: bool = False,
    ) -> bool:
        """Atomically delete the lock only if it still matches ``lock_token`` and is stale.

        Prevents a stale-reaper from deleting a heartbeat-renewed lock that was
        refreshed concurrently between ``get_if_stale`` and deletion.
        """
        ...

    @abstractmethod
    def release(self, env: str, entity_id: str, bot_id: str, lock_token: str) -> bool:
        """Release the lock by hard-deleting the row — only if it's still ours.

        Compare-and-delete: ``DELETE WHERE (env, entity_id, bot_id) matches AND
        lock_token = :lock_token``. The token guard prevents deleting a row that
        a different holder acquired after ours was reaped (the stale-reaper and
        late-async-release races). Returns ``True`` if a row was deleted.
        """
        ...


@runtime_checkable
class TemplateRepository(Protocol):
    """Protocol for template repository implementations.

    Implementation: a single unified ORM body
    (plugins.template_repository.TemplateRepository) runs on both prod
    OceanBase and local SQLite via the injected DatabasePlugin.
    """

    @abstractmethod
    def insert(self, template_data: Dict[str, Any]) -> Dict[str, Any]:
        """Create a new template record.

        Args:
            template_data: Dictionary with template fields (bot_id, ext, etc.)

        Returns:
            Created template record as dictionary
        """
        ...

    @abstractmethod
    def get_by_bot_id(self, bot_id: str) -> Optional[Dict[str, Any]]:
        """Get template by bot_id.

        The shared bot_id "default" returns None without accessing the database.
        Other IDs use the existing lookup without engine or owner filtering.

        Args:
            bot_id: Bot ID

        Returns:
            Template record as dictionary, or None if not found
        """
        ...

    @abstractmethod
    def update_by_bot_id(
        self, bot_id: str, update_data: Dict[str, Any], *,
        validator: Callable[[Dict[str, Any]], None] | None = None,
    ) -> Optional[Dict[str, Any]]:
        """Update template by bot_id.

        An optional domain validator runs against the existing ext while holding
        the row lock, before mutation. A refusal rolls back the write.

        Args:
            bot_id: Bot ID
            update_data: Dictionary with fields to update

        Returns:
            Updated template record as dictionary, or None if not found
        """
        ...

    @abstractmethod
    def delete_by_bot_id(self, bot_id: str) -> bool:
        """Delete template by bot_id.

        Args:
            bot_id: Bot ID

        Returns:
            True if deleted, False if not found
        """
        ...

    @abstractmethod
    def exists_by_bot_id(self, bot_id: str) -> bool:
        """Check if a template exists for the given bot_id.

        Args:
            bot_id: Bot ID

        Returns:
            True if template exists, False otherwise
        """
        ...

    @abstractmethod
    def list_by_bot_ids(self, bot_ids: List[str]) -> List[Dict[str, Any]]:
        """List templates by bot IDs.

        Args:
            bot_ids: Bot IDs

        Returns:
            List of template records
        """
        ...

    @abstractmethod
    def list_by_architect_bot_id(self, architect_bot_id: str) -> List[Dict[str, Any]]:
        """List templates whose ext JSON contains the given architect_bot_id.

        Used to find all application coding bots associated with a
        domain architect bot.

        Args:
            architect_bot_id: The architect bot's bot_id

        Returns:
            List of template records
        """
        ...


@runtime_checkable
class RenderScreenRepository(Protocol):
    """Render screen repository interface.

    Implementation: a single unified ORM repository
    ``plugins.render_screen_repository.RenderScreenRepository`` that
    runs on both the corp store (prod) and SQLite (local) — the only difference is
    the injected ``DatabasePlugin`` (``orm_session()``).
    """

    @abstractmethod
    def insert(
        self,
        *,
        bot_id: str,
        owner_id: str,
        name: str,
        cdn_url: str,
        creator_id: str,
    ) -> int:
        """插入一条 CDN 配置，返回新记录 id。"""
        ...

    @abstractmethod
    def list_by_bot_id(
        self,
        *,
        bot_id: str,
        owner_id: str | None = None,
    ) -> list[RenderScreenRecord]:
        """查询某 Bot 下所有未删除的 CDN 配置。"""
        ...

    @abstractmethod
    def get_by_id(self, record_id: int) -> RenderScreenRecord | None:
        """根据 id 查询单条记录。"""
        ...

    @abstractmethod
    def update_by_id(
        self,
        *,
        record_id: int,
        name: str,
        cdn_url: str,
    ) -> None:
        """更新 name 和 cdn_url。"""
        ...

    @abstractmethod
    def delete_by_id(self, *, record_id: int) -> None:
        """软删除（is_delete=1）。"""
        ...

    @abstractmethod
    def list_all_for_backfill(self) -> list[RenderScreenRecord]:
        """启动订正专用:当前 env 全量未删除记录,不带 owner 过滤。"""
        ...

    @abstractmethod
    def update_owner_by_id(self, *, record_id: int, owner_id: str) -> None:
        """启动订正专用:按主键归位记录的 owner scope。"""
        ...
