"""Unified Bot repository (prod OceanBase + local SQLite).

One ORM implementation behind ``BotRepository``. The only
per-environment difference is the injected :class:`DatabasePlugin`:
``orm_session()`` yields a SQLAlchemy ``Session`` in both runtimes,
so this single body runs unchanged on OceanBase (prod) and SQLite
(local), collapsing the previous raw-SQL/ORM twins so CI exercises
the prod path too.

Prod-twin parity (the raw-SQL ``ZdasBotRepository`` is the
reference). Three deliberate adopt-prod behavior changes vs the old
SQLite twin (flagged in the PR):

1. **Env-scoping** — every query / count / exists / update /
   soft-delete filters ``env == get_current_env()`` (and
   ``is_delete == 0`` where prod does). The old SQLite twin did NO
   env filtering.
2. **``update_by_owner`` field allowlist** — only prod's fixed
   allowlist of columns is written; any other field (notably
   ``engine_types``, ``creator_id``) is silently ignored, exactly as
   prod does. The old SQLite twin ``setattr``'d any field.
3. **``get_device_provider_*``** — implements prod's real
   ``ac_bots`` ⟕ ``ac_entity_device_binding`` join (the old SQLite
   twin was a stub returning ``None``); lives in
   :class:`BotDeviceProviderQueries` (``device_provider.py``).

``insert`` is a **plain INSERT** (``db.add`` + ``db.flush``) — the
table has no unique key; never an upsert. ``update_by_owner`` /
``soft_delete_by_owner`` are **single conditional UPDATEs** guarded
by ``is_delete=0 AND env`` with ``rowcount==0 → None/False`` after a Bot aggregate lock and maintenance check; soft-delete is an ``is_delete=1`` UPDATE, never a
DELETE. ``gmt_modified=func.now()`` DB-side on every UPDATE (prod's
literal ``NOW()`` / model ``onupdate``). Return shaping reuses
``BotModel.to_dict()``; ``search_bots`` returns the full ``to_dict()``
(a superset of prod's projected columns — behavior-compatible since
prod consumers only read the projected subset) plus a nested
``publish``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from injector import inject
from agentclaw.community.core.repository.implementations.bot.mutations import (
    BotMutationRepositoryMixin,
    _UPDATE_ALLOWED_FIELDS as _UPDATE_ALLOWED_FIELDS,
    _JSON_FIELDS as _JSON_FIELDS,
)
from sqlalchemy import DateTime, and_, func, or_, select, type_coerce
from sqlalchemy.orm import Query, Session

from agentclaw.community.core.bot_management.errors import BotLookupAmbiguousError
from agentclaw.community.core.repository.implementations.bot.device_provider import (
    BotDeviceProviderQueries,
)
from agentclaw.community.core.repository.implementations.bot.initial_layout import (
    BotInitialLayoutRepositoryMixin,
)
from agentclaw.community.core.repository.implementations.bot.reachability import (
    BotReachabilityQueries,
)
from agentclaw.community.core.repository.implementations.bot.quota import (
    BotQuotaQueries,
)
from agentclaw.community.core.repository.implementations.bot.health_scan import (
    BotHealthScanQueries,
)
from agentclaw.community.core.repository.implementations.bot.explicit_env import (
    BotExplicitEnvQueries,
)
from agentclaw.community.core.repository.implementations.bot.forum_recipient import (
    BotForumRecipientQueries,
)
from agentclaw.community.log import get_logger
from agentclaw.community.utils.runtime_list_timing import mark
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.core.repository.protocols.bot_knowledge_effects import (
    BotKnowledgePersistenceEffects,
)
from agentclaw.community.core.repository.implementations.bot.knowledge_effects import (
    NoBotKnowledgePersistenceEffects,
)
from agentclaw.community.plugin_api.models import BotModel
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.core.repository.protocols.bot import (
    BotRepository as BotRepositoryProtocol,
)

logger = get_logger()

# Prod's exact ``update_by_owner`` allowlist. Any field not here
# (e.g. engine_types, creator_id, entity_id) is silently ignored —
# faithful prod parity.
# Only allowlisted JSON columns are reachable; engine_types is NOT
# in _UPDATE_ALLOWED_FIELDS (prod parity — it is silently dropped).


def _as_naive(dt: datetime) -> datetime:
    """Drop tzinfo so the DB's "now" and a stored ``gmt_modified`` compare."""
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


class BotRepository(
    BotForumRecipientQueries,
    BotMutationRepositoryMixin,
    BotInitialLayoutRepositoryMixin,
    BotDeviceProviderQueries,
    BotReachabilityQueries,
    BotQuotaQueries,
    BotHealthScanQueries,
    BotExplicitEnvQueries,
    BotRepositoryProtocol,
):
    """Unified ORM ``BotRepository`` implementation."""

    @inject
    def __init__(
        self,
        db: DatabasePlugin,
        knowledge_effects: BotKnowledgePersistenceEffects = NoBotKnowledgePersistenceEffects(),
    ) -> None:
        self._db = db
        self._knowledge_effects = knowledge_effects
        self.Model = BotModel

    # ── queries (env-scoped — adopt prod) ───────────────────────

    def _env(self, *, env: Optional[str] = None):
        # Optional explicit env keeps admin cross-env corrections on the
        # same single business code path as every other caller.
        return self.Model.env == (env or get_current_env())

    @staticmethod
    def _to_caller_identity_dict(bot: BotModel) -> Dict[str, Any]:
        """Return the private Bot projection required by Caller services."""
        result = bot.to_dict()
        result["call_type"] = bot.call_type
        result["caller_config_revision"] = bot.caller_config_revision
        return result

    def get_by_id_and_owner(
        self,
        bot_id: str,
        owner_id: str,
        *,
        execution_options: Optional[dict] = None,
        env: Optional[str] = None,
        include_tenant: bool = False,
    ) -> Optional[Dict[str, Any]]:
        mark("bot.by_owner")
        with self._db.orm_session() as db:
            q = db.query(self.Model).filter(
                self.Model.bot_id == bot_id,
                self.Model.owner_id == owner_id,
                self.Model.is_delete == 0,
                self._env(env=env),
            )
            if execution_options:
                q = q.execution_options(**execution_options)
            bots = q.limit(2).all() if include_tenant else [q.first()]
            mark("bot.by_owner.fetched")
            if not bots or bots[0] is None:
                return None
            bot = bots[0]
            result = bot.to_dict()
            if include_tenant and len(bots) == 1:
                result["avernet_tenant"] = bot.avernet_tenant
            return result

    def get_by_id(self, bot_id: str) -> Optional[Dict[str, Any]]:
        """Query bot by bot_id only (no owner check).

        Used when we need to read bot metadata (like active_engine) but
        don't need to verify ownership. For permission checks, use
        get_by_id_and_owner instead.
        """
        with self._db.orm_session() as db:
            bot = (
                db.query(self.Model)
                .filter(
                    self.Model.bot_id == bot_id,
                    self.Model.is_delete == 0,
                    self._env(),
                )
                .first()
            )
            return bot.to_dict() if bot else None

    def list_live_by_bot_id(self, bot_id: str) -> list[Dict[str, Any]]:
        """List ALL live rows sharing this bot_id in the current env.

        打破 get_by_id 的 .first() 单行假设:共享 bot_id(如 ``default``,
        每用户一行)与启动订正的归属判定都需要看到全部 live 行。
        """
        with self._db.orm_session() as db:
            rows = (
                db.query(self.Model)
                .filter(
                    self.Model.bot_id == bot_id,
                    self.Model.is_delete == 0,
                    self._env(),
                )
                .all()
            )
            return [row.to_dict() for row in rows]

    def get_by_id_and_entity(
        self, bot_id: str, entity_id: str
    ) -> Optional[Dict[str, Any]]:
        """Query one live Bot by exact bot and entity identifiers in this env."""
        with self._db.orm_session() as db:
            # COSEC: SQLAlchemy binds both identifiers; never interpolate request
            # values into a raw SQL expression.
            bot = (
                db.query(self.Model)
                .filter(
                    self.Model.bot_id == bot_id,
                    self.Model.entity_id == entity_id,
                    self.Model.is_delete == 0,
                    self._env(),
                )
                .first()
            )
            return self._to_caller_identity_dict(bot) if bot else None

    def is_soft_deleted(self, bot_id: str, entity_id: str) -> bool:
        """Whether a soft-deleted Bot already exists for this bot and entity.

        The ordinary lookups all filter ``is_delete == 0``, so "already
        deleted" and "never landed" both read as ``None``. A teardown that
        has to tell them apart asks here.
        """
        with self._db.orm_session() as db:
            # COSEC: SQLAlchemy binds both identifiers; never interpolate
            # request values into a raw SQL expression.
            return (
                db.query(self.Model)
                .filter(
                    self.Model.bot_id == bot_id,
                    self.Model.entity_id == entity_id,
                    self.Model.is_delete == 1,
                    self._env(),
                )
                .first()
                is not None
            )

    def get_by_pk(self, bot_pk: int) -> Optional[Dict[str, Any]]:
        """Query one live Bot by the immutable ``ac_bots.id`` key."""
        with self._db.orm_session() as db:
            bot = (
                db.query(self.Model)
                .filter(
                    self.Model.id == bot_pk,
                    self.Model.is_delete == 0,
                    self._env(),
                )
                .first()
            )
            return self._to_caller_identity_dict(bot) if bot else None

    def list_matches_by_current_owner(
        self, bot_id: str, owner_id: str
    ) -> List[Dict[str, Any]]:
        """Keep explicit account lookups separate from legacy entity aliases."""
        with self._db.orm_session() as db:
            bots = (
                db.query(self.Model)
                .filter(
                    self.Model.bot_id == bot_id,
                    self.Model.owner_id == owner_id,
                    self.Model.is_delete == 0,
                    self._env(),
                )
                .limit(2)
                .all()
            )
            return [self._to_caller_identity_dict(bot) for bot in bots]

    def list_matches_by_legacy_locator(
        self, bot_id: str, locator: str
    ) -> List[Dict[str, Any]]:
        """Return all owner/entity matches so compatibility lookup fails closed."""
        with self._db.orm_session() as db:
            bots = (
                db.query(self.Model)
                .filter(
                    self.Model.bot_id == bot_id,
                    or_(
                        self.Model.entity_id == locator,
                        self.Model.owner_id == locator,
                    ),
                    self.Model.is_delete == 0,
                    self._env(),
                )
                .limit(2)
                .all()
            )
            return [self._to_caller_identity_dict(bot) for bot in bots]

    def get_unique_by_id(self, bot_id: str) -> Optional[Dict[str, Any]]:
        """Return one live Bot by id or fail closed when callers are ambiguous."""
        with self._db.orm_session() as db:
            # COSEC: SQLAlchemy binds the request-derived identifier; never
            # interpolate it into a raw SQL expression.
            bots = (
                db.query(self.Model)
                .filter(
                    self.Model.bot_id == bot_id,
                    self.Model.is_delete == 0,
                    self._env(),
                )
                .limit(2)
                .all()
            )
            if len(bots) > 1:
                raise BotLookupAmbiguousError
            return self._to_caller_identity_dict(bots[0]) if bots else None

    def list_by_owner(
        self, owner_id: str, page: int = 1, page_size: int = 20
    ) -> tuple[int, List[Dict[str, Any]]]:
        with self._db.orm_session() as db:
            query = db.query(self.Model).filter(
                self.Model.is_delete == 0,
                self.Model.owner_id == owner_id,
                self._env(),
            )
            total = query.count()
            bots = (
                query.order_by(self.Model.gmt_create.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )
            return total, [b.to_dict() for b in bots]

    def list_live_bot_ids_by_owner(self, owner_id: str) -> List[str]:
        """Every live ``bot_id`` for this owner, in a single id-only query."""
        with self._db.orm_session() as db:
            rows = (
                db.query(self.Model.bot_id)
                .filter(
                    self.Model.is_delete == 0,
                    self.Model.owner_id == owner_id,
                    self._env(),
                )
                .all()
            )
            return [row[0] for row in rows]

    def list_for_bot_pagination(
        self, user_id: str, *, bot_id: str | None = None,
        owner_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Metadata only; complete scope and deterministic order for new lists."""
        with self._db.orm_session() as db:
            query = self._reachable_by(db, user_id)
            if bot_id is not None:
                query = query.filter(self.Model.bot_id == bot_id)
            if owner_id is not None:
                query = query.filter(self.Model.owner_id == owner_id)
            # Boolean ordering is portable to both SQLite and OceanBase/MySQL.
            rows = query.order_by(
                self.Model.gmt_create.is_(None), self.Model.gmt_create.desc(),
                self.Model.id.asc(),
            ).all()
            return [row.to_dict() for row in rows]

    def list_by_owner_or_collaborator(
        self, owner_id: str, page: int = 1, page_size: int = 20
    ) -> tuple[int, List[Dict[str, Any]]]:
        with self._db.orm_session() as db:
            query = self._reachable_by(db, owner_id)
            total = query.count()
            bots = (
                query.order_by(self.Model.gmt_create.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )
            return total, [b.to_dict() for b in bots]

    def list_by_entity(
        self,
        entity_id: Optional[str] = None,
        entity_type: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[int, List[Dict[str, Any]]]:
        with self._db.orm_session() as db:
            query = db.query(self.Model).filter(self.Model.is_delete == 0, self._env())
            if entity_id:
                query = query.filter(self.Model.entity_id == entity_id)
            if entity_type:
                query = query.filter(self.Model.entity_type == entity_type)
            total = query.count()
            bots = (
                query.order_by(self.Model.gmt_create.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )
            return total, [b.to_dict() for b in bots]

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
        bot_ids: Optional[List[str]] = None,
        stage: str | None = None,
    ) -> tuple[int, List[Dict[str, Any]]]:
        with self._db.orm_session() as db:
            query = db.query(self.Model).filter(self.Model.is_delete == 0, self._env())
            if public:
                query = query.filter(self.Model.public == public)
            if bot_name:
                # autoescape=True escapes the caller's % and _ and emits the
                # matching ESCAPE clause. Interpolating into LIKE directly makes
                # those characters wildcards, so searching for a name containing
                # a literal "%" matched everything and inflated the total.
                query = query.filter(
                    self.Model.bot_name.contains(bot_name, autoescape=True)
                )
            if owner_name:
                query = query.filter(self.Model.owner_name == owner_name)
            if bot_id:
                query = query.filter(self.Model.bot_id == bot_id)
            if bot_ids is not None:
                # An empty list is a real restriction — "none of them" — and must
                # not be read as "no filter". Callers that mean "unrestricted"
                # pass None; the difference is the whole point of the parameter.
                query = query.filter(self.Model.bot_id.in_(bot_ids))
            if owner_id:
                query = query.filter(self.Model.owner_id == owner_id)
            if space_id is not None:
                query = query.filter(self.Model.space_id == space_id)
            if engine:
                query = query.filter(self.Model.active_engine == engine)
            if status:
                query = query.filter(self.Model.status == status)
            if stage is not None:
                from .stage_catalog import apply_stage_filter

                query = apply_stage_filter(db, query, self.Model, stage)
            total = query.count()
            bots = (
                query.order_by(self.Model.gmt_create.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )
            return total, [b.to_dict() for b in bots]

    def list_public_bots_by_owner_bot_pairs(
        self, pairs: List[tuple[str, str]]
    ) -> List[Dict[str, Any]]:
        """Live public bots matching any ``(bot_id, owner_id)`` pair, this env.

        ORM-based replacement for a former raw ``cursor.execute("… FROM
        ac_bots …")`` in ``bot_discover_service`` — raw SQL bypasses the
        ``BotModel`` tenant guard (``do_orm_execute`` only fires for ORM
        statements), so this read now goes through the ORM and is tenant-scoped
        automatically. Returns ``to_dict()`` dicts (the search-interface shape
        the caller wants).
        """
        if not pairs:
            return []
        with self._db.orm_session() as db:
            bots = (
                db.query(self.Model)
                .filter(
                    or_(
                        *[
                            and_(
                                self.Model.bot_id == bot_id,
                                self.Model.owner_id == owner_id,
                            )
                            for bot_id, owner_id in pairs
                        ]
                    ),
                    self.Model.is_delete == 0,
                    self._env(),
                    self.Model.public == "1",
                )
                .all()
            )
            return [b.to_dict() for b in bots]

    def list_metadata_locator_candidates(
        self, pairs: List[tuple[str, str]],
    ) -> Dict[tuple[str, str], List[Dict[str, Any]]]:
        from .metadata_locators import metadata_locator_candidates

        with self._db.orm_session() as db:
            return metadata_locator_candidates(db, pairs)

    def list_bots_by_owner_bot_pairs(
        self,
        pairs: List[tuple[str, str]],
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[int, List[Dict[str, Any]]]:
        """Page exact Bot/owner pairs within the current tenant and environment."""
        if not pairs:
            return 0, []
        with self._db.orm_session() as db:
            query = self._owner_bot_pairs_query(db, pairs)
            total = query.count()
            bots = (
                query.order_by(self.Model.gmt_create.desc(), self.Model.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )
            from .stage_catalog import attach_stage_metadata

            return total, attach_stage_metadata(db, bots)

    def _owner_bot_pairs_query(self, db: Session, pairs: List[tuple[str, str]]) -> Query:
        return db.query(self.Model).filter(
            or_(*[and_(self.Model.bot_id == bot_id, self.Model.owner_id == owner_id)
                  for bot_id, owner_id in pairs]),
            self.Model.is_delete == 0, self._env(),
        )

    def list_catalog_bots_by_owner_bot_pairs(
        self, pairs: List[tuple[str, str]],
    ) -> List[Dict[str, Any]]:
        """The bounded catalog join does not use the repository's COUNT."""
        if len(pairs) > 100:
            raise ValueError("catalog join accepts at most 100 pairs")
        if not pairs:
            return []
        with self._db.orm_session() as db:
            bots = self._owner_bot_pairs_query(db, pairs).order_by(
                self.Model.gmt_create.desc(), self.Model.id.desc(),
            ).limit(len(pairs)).all()
            from .stage_catalog import attach_stage_metadata

            return attach_stage_metadata(db, bots)

    def list_bots_by_classification_addresses(
        self, pairs: List[tuple[str, Optional[str]]],
    ) -> List[Dict[str, Any]]:
        """Live Bots for classification-batch member addresses, with stages.

        Each pair is ``(bot_id, entity_id|None)`` and mirrors the single
        classification lookups exactly: with an entity id it is an exact
        ``ac_bots`` row (``get_by_id_and_entity``); without one the bot id
        must be unique among live rows in this env (``get_unique_by_id``'s
        fail-closed rule — an ambiguous id contributes nothing here rather
        than raising, because a batch's misses are silent). The ambiguity
        count consults every live row of the bot id, never just the ones
        this request also names by entity, so a bot id that is addressable
        by entity in this same request still returns nothing for its bare
        form.

        Results follow the request's de-duplicated pair order, one item per
        hit pair; ``entity_id`` echoes only when the pair carried it. The
        stage is the classification three-way value (``online`` >
        ``verify`` > ``draft``), resolved in the same session and only for
        the ``service`` rows on the page. Nothing beyond the classification
        allowlist is returned, and no publish id, version or binding leaves
        this method.
        """
        ordered_pairs = list(dict.fromkeys(pairs))
        entity_pairs = [(bot_id, entity_id) for bot_id, entity_id in ordered_pairs if entity_id]
        bare_ids = [
            bot_id for bot_id, entity_id in ordered_pairs if not entity_id
        ]
        if not entity_pairs and not bare_ids:
            return []
        with self._db.orm_session() as db:
            entity_rows: Dict[tuple[str, str], BotModel] = {}
            bare_rows: Dict[str, BotModel] = {}
            if entity_pairs:
                # COSEC: SQLAlchemy binds both identifiers; never interpolate
                # request values into a raw SQL expression.
                for row in db.query(self.Model).filter(
                    or_(*[and_(self.Model.bot_id == bot_id, self.Model.entity_id == entity_id)
                          for bot_id, entity_id in entity_pairs]),
                    self.Model.is_delete == 0, self._env(),
                ).all():
                    entity_rows[(row.bot_id, row.entity_id)] = row
            if bare_ids:
                counts = dict(db.query(
                    self.Model.bot_id, func.count(self.Model.id),
                ).filter(
                    self.Model.bot_id.in_(bare_ids),
                    self.Model.is_delete == 0, self._env(),
                ).group_by(self.Model.bot_id).all())
                unique_ids = [bot_id for bot_id, count in counts.items() if count == 1]
                if unique_ids:
                    # COSEC: SQLAlchemy binds the identifier; never interpolate a
                    # request value into a raw SQL expression.
                    for row in db.query(self.Model).filter(
                        self.Model.bot_id.in_(unique_ids),
                        self.Model.is_delete == 0, self._env(),
                    ).all():
                        bare_rows[row.bot_id] = row

            resolved = [
                (bot_id, entity_id, entity_rows.get((bot_id, entity_id))
                 if entity_id else bare_rows.get(bot_id))
                for bot_id, entity_id in ordered_pairs
            ]
            rows = [row for _, _, row in resolved if row is not None]
            from .stage_catalog import resolve_classification_stages

            service_rows = [row for row in rows if row.bot_type == "service"]
            stages = resolve_classification_stages(
                db, [row.id for row in service_rows],
            ) if service_rows else {}
            return [{
                "bot_id": bot_id,
                "entity_id": entity_id,
                "bot_type": row.bot_type or "personal",
                "stage": stages.get(row.id, "draft") if row.bot_type == "service" else None,
            } for bot_id, entity_id, row in resolved if row is not None]

    def resolve_bot_stages_by_pks(self, bot_pks: List[int]) -> Dict[int, str]:
        """The classification stage of each Bot primary key, or nothing for absent ones.

        Single-bot classification uses this to stay on the same resolver as
        the batch endpoint. Pks are filtered to service Bots downstream of the
        caller's allowlist decisions; this method resolves what it is given.
        """
        if not bot_pks:
            return {}
        with self._db.orm_session() as db:
            from .stage_catalog import resolve_classification_stages

            return resolve_classification_stages(db, bot_pks)

    def list_by_search(
        self,
        public: Optional[str] = None,
        search: Optional[str] = None,
        page: int | None = 1,
        page_size: int | None = 20,
    ) -> tuple[int, List[Dict[str, Any]]]:
        with self._db.orm_session() as db:
            query = db.query(self.Model).filter(self.Model.is_delete == 0, self._env())
            if public:
                query = query.filter(self.Model.public == public)
            if search:
                query = query.filter(
                    or_(
                        self.Model.owner_name.like(f"%{search}%"),
                        self.Model.bot_name.like(f"%{search}%"),
                    )
                )
            total = query.count()
            if page is None or page_size is None:
                bots = query.order_by(
                    self.Model.gmt_create.desc(), self.Model.id.desc()
                ).all()
            else:
                bots = (
                    query.order_by(self.Model.gmt_create.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                    .all()
                )
            return total, [b.to_dict() for b in bots]

    # ── updates (single conditional statements) ─────────────────

    def claim_provisioning(
        self,
        bot_id: str,
        owner_id: str,
        *,
        reclaim_after_seconds: Optional[int] = None,
    ) -> bool:
        with self._db.orm_session() as db:
            rowcount = (
                db.query(self.Model)
                .filter(
                    self.Model.bot_id == bot_id,
                    self.Model.owner_id == owner_id,
                    self.Model.is_delete == 0,
                    self.Model.status == "PENDING",
                    self.Model.binding_id.is_(None),
                    self._env(),
                )
                .update(
                    {
                        self.Model.status: "PROVISIONING",
                        self.Model.gmt_modified: func.now(),
                    },
                    synchronize_session=False,
                )
            )
            if rowcount == 1 or reclaim_after_seconds is None:
                return rowcount == 1
            # A claim whose holder died leaves the row at PROVISIONING and
            # unbound with nothing left to release it. Judged on the database
            # clock alone (both "now" and ``gmt_modified`` are the DB's, the
            # way the apply lock judges staleness), and taken by one
            # conditional update: refreshing ``gmt_modified`` is what moves
            # the row past the cutoff, so of two reclaimers only one wins.
            db_now = db.execute(select(type_coerce(func.now(), DateTime))).scalar()
            if db_now is None:
                return False
            cutoff = _as_naive(db_now) - timedelta(seconds=reclaim_after_seconds)
            rowcount = (
                db.query(self.Model)
                .filter(
                    self.Model.bot_id == bot_id,
                    self.Model.owner_id == owner_id,
                    self.Model.is_delete == 0,
                    self.Model.status == "PROVISIONING",
                    self.Model.binding_id.is_(None),
                    self.Model.gmt_modified <= cutoff,
                    self._env(),
                )
                .update(
                    {self.Model.gmt_modified: func.now()}, synchronize_session=False
                )
            )
            if rowcount == 1:
                logger.warning(
                    "[bot_repository.claim_provisioning] reclaimed a stale provisioning "
                    "claim: bot_id=%s, older than %ss",
                    bot_id,
                    reclaim_after_seconds,
                )
        return rowcount == 1

    # ── counts / existence (env-scoped) ─────────────────────────

    def count_by_owner(
        self,
        owner_id: str,
        exclude_bot_type: str | None = None,
        *,
        exclude_active_engine: str | None = None,
        exclude_identity_inheriting: bool = False,
    ) -> int:
        with self._db.orm_session() as db:
            query = db.query(self.Model).filter(
                self.Model.is_delete == 0,
                self.Model.owner_id == owner_id,
                self._env(),
            )
            if exclude_identity_inheriting:
                query = query.filter(self.Model.identity_bot_id.is_(None))
            if exclude_bot_type:
                query = query.filter(self.Model.bot_type != exclude_bot_type)
            if exclude_active_engine:
                query = query.filter(
                    or_(
                        self.Model.active_engine.is_(None),
                        func.lower(func.trim(self.Model.active_engine))
                        != exclude_active_engine.strip().lower(),
                    )
                )
            return query.count()

    def count_identity_bot_children(self, bot_id: str, *, owner_id: str) -> int:
        """How many live Bots inherit identity from ``bot_id``.

        Owner-scoped like every other Bot query. Soft-deleted rows do not count:
        they no longer run, so the source's deletion cannot strand them.
        """
        with self._db.orm_session() as db:
            return (
                db.query(self.Model)
                .filter(
                    self.Model.is_delete == 0,
                    self.Model.owner_id == owner_id,
                    self.Model.identity_bot_id == bot_id,
                    self._env(),
                )
                .count()
            )

    def exists_by_owner_and_bot_id(self, owner_id: str, bot_id: str) -> bool:
        with self._db.orm_session() as db:
            return (
                db.query(self.Model)
                .filter(
                    self.Model.is_delete == 0,
                    self.Model.owner_id == owner_id,
                    self.Model.bot_id == bot_id,
                    self._env(),
                )
                .count()
                > 0
            )

    def exists_by_owner_and_bot_type(self, owner_id: str, bot_type: str) -> bool:
        with self._db.orm_session() as db:
            return (
                db.query(self.Model)
                .filter(
                    self.Model.is_delete == 0,
                    self.Model.owner_id == owner_id,
                    self.Model.bot_type == bot_type,
                    self._env(),
                )
                .count()
                > 0
            )

    def exists_by_bot_name(self, bot_name: str) -> bool:
        with self._db.orm_session() as db:
            return (
                db.query(self.Model)
                .filter(
                    self.Model.is_delete == 0,
                    self.Model.bot_name == bot_name,
                    self._env(),
                )
                .count()
                > 0
            )

    def get_by_bot_name(self, bot_name: str) -> Optional[Dict[str, Any]]:
        with self._db.orm_session() as db:
            bot = (
                db.query(self.Model)
                .filter(
                    self.Model.bot_name == bot_name,
                    self.Model.is_delete == 0,
                    self._env(),
                )
                .first()
            )
            return bot.to_dict() if bot else None

    def get_by_binding_id(self, binding_id: int) -> Optional[Dict[str, Any]]:
        mark("bot.by_binding")
        with self._db.orm_session() as db:
            bot = (
                db.query(self.Model)
                .filter(
                    self.Model.binding_id == binding_id,
                    self.Model.is_delete == 0,
                    self._env(),
                )
                .first()
            )
            mark("bot.by_binding.fetched")
            return bot.to_dict() if bot else None

    # ── search / active (env-scoped JOIN to bot_publish) ────────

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
        from agentclaw.community.core.bot_collaborator.models import (
            BotCollaboratorModel,
        )
        from agentclaw.community.core.service_bot.repository.models import (
            BotPublishModel,
        )
        from agentclaw.community.core.devices.repository.models import (
            EntityDeviceBinding,
        )

        env = get_current_env()
        with self._db.orm_session() as db:
            # 构造查询：根据是否传入 collaborator_user_id 决定是否 JOIN 协作者表
            if collaborator_user_id:
                query = (
                    db.query(
                        self.Model,
                        BotPublishModel,
                        BotCollaboratorModel.role.label("user_role"),
                    )
                    .outerjoin(
                        BotPublishModel,
                        (BotPublishModel.source_bot_pk == self.Model.id)
                        & (BotPublishModel.env == env),
                    )
                    .outerjoin(
                        BotCollaboratorModel,
                        (BotCollaboratorModel.bot_pk == self.Model.id)
                        & (BotCollaboratorModel.env == env)
                        & (BotCollaboratorModel.user_id == collaborator_user_id),
                    )
                )
            else:
                query = db.query(self.Model, BotPublishModel).outerjoin(
                    BotPublishModel,
                    (BotPublishModel.source_bot_pk == self.Model.id)
                    & (BotPublishModel.env == env),
                )

            # 基础过滤
            query = query.filter(
                self.Model.is_delete == 0,
                self.Model.env == env,
            )

            # key 搜索（仅搜索 bot_name）
            if key:
                query = query.filter(self.Model.bot_name.like(f"%{key}%"))

            # bot_status 过滤
            if bot_status:
                query = query.filter(self.Model.status == bot_status)
            if bot_status_list:
                query = query.filter(self.Model.status.in_(bot_status_list))

            # public 过滤
            if public:
                query = query.filter(self.Model.public == public)

            # owner_id + collaborator_user_id 组合过滤
            if owner_id and collaborator_user_id:
                # 场景1: owner_id 匹配 或 协作者匹配
                query = query.filter(
                    or_(
                        self.Model.owner_id == owner_id,
                        BotCollaboratorModel.id.isnot(None),
                    )
                )
            elif owner_id:
                # 场景2: 仅 owner_id
                query = query.filter(self.Model.owner_id == owner_id)
            elif collaborator_user_id:
                # 场景3: 仅 collaborator_user_id
                query = query.filter(BotCollaboratorModel.id.isnot(None))

            # bot_type 过滤
            if bot_type:
                query = query.filter(self.Model.bot_type == bot_type)

            # active_engine 过滤
            if active_engine:
                query = query.filter(self.Model.active_engine == active_engine)

            # bot_id 过滤
            if bot_id:
                query = query.filter(self.Model.bot_id == bot_id)

            # template_type 过滤
            if template_type:
                query = query.filter(self.Model.template_type == template_type)

            # provider 过滤（按需 JOIN 设备绑定表，避免影响其它路径行数）
            if provider:
                query = (
                    query.outerjoin(
                        EntityDeviceBinding,
                        (self.Model.device_id == EntityDeviceBinding.device_id)
                        & (EntityDeviceBinding.env == env),
                    )
                    .filter(EntityDeviceBinding.device_provider == provider)
                    .distinct()
                )

            # service_status_list 过滤
            if service_status_list:
                query = query.filter(BotPublishModel.status.in_(service_status_list))

            # 去重（仅在 collaborator 查询时需要）
            if collaborator_user_id:
                query = query.distinct()

            total = query.count()
            if total == 0:
                return 0, []

            results = (
                query.order_by(
                    self.Model.gmt_create.desc(),
                    BotPublishModel.gmt_create.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
                .all()
            )

            # 组装结果
            items: List[Dict[str, Any]] = []
            if collaborator_user_id:
                # 结果为 (bot, publish, user_role) 三元组
                for bot, publish, user_role in results:
                    item = bot.to_dict()
                    item["publish"] = publish.to_dict() if publish else None
                    item["user_role"] = user_role
                    items.append(item)
            else:
                # 现有逻辑：结果为 (bot, publish) 二元组
                for bot, publish in results:
                    item = bot.to_dict()
                    item["publish"] = publish.to_dict() if publish else None
                    items.append(item)
            return total, items

    def list_active_bots_by_entity(
        self,
        entity_id: str,
        entity_type: Optional[str] = None,
        bot_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._db.orm_session() as db:
            query = db.query(self.Model).filter(
                self.Model.is_delete == 0,
                self.Model.status == "ACTIVE",
                self.Model.binding_id.isnot(None),
                self._env(),
                or_(
                    self.Model.owner_id == entity_id,
                    self.Model.entity_id == entity_id,
                ),
            )
            if entity_type:
                query = query.filter(self.Model.entity_type == entity_type)
            if bot_type:
                query = query.filter(self.Model.bot_type == bot_type)
            return [b.to_dict() for b in query.all()]

    def list_domain_bots(
        self,
        page: int | None = None,
        page_size: int | None = None,
        keyword: str | None = None,
    ) -> tuple[int, List[Dict[str, Any]]]:
        """List domain bots (bots with ext.is_domain_bot=true).

        Domain bots are identified by checking the ext JSON field for
        is_domain_bot=true. Supports optional keyword search on bot_name.
        When page/page_size are omitted, returns all matching results.
        """
        env = get_current_env()
        with self._db.orm_session() as db:
            query = db.query(self.Model).filter(
                self.Model.is_delete == 0,
                self.Model.env == env,
                self.Model.ext.isnot(None),
                func.json_extract(self.Model.ext, "$.is_domain_bot").is_(True),
            )

            if keyword:
                query = query.filter(self.Model.bot_name.ilike(f"%{keyword}%"))

            total = query.count()
            if total == 0:
                return 0, []

            query = query.order_by(self.Model.gmt_create.desc())

            if page is not None and page_size is not None:
                query = query.offset((page - 1) * page_size).limit(page_size)

            return total, [b.to_dict() for b in query.all()]
