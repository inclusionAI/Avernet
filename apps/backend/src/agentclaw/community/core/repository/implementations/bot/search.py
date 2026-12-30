"""Optimized ``search_bots`` query mixin for :class:`BotRepository`.

Split out of ``bot.py`` (same mixin pattern as ``health_scan.py``) to keep
``bot.py`` well under the repository's 1,000-line file-size cap while
isolating the multi-table search query builder and its two-phase narrow-key
pagination.

Design invariants (zero contract change):

1. ``ac_bot_publish`` is **1:N** with ``ac_bots`` on ``(source_bot_pk, env)``
   (the only unique key is ``uk_oi_p_b_v(owner_id, publish_bot_id, version)``).
   Every service-Bot version produces its own publish row, so the general
   search path (``bot_type`` unset, ``"service"``, or ``"personal"``) keeps
   the ``ac_bot_publish`` join for both row multiplicity and ``total``
   equivalence, as well as the ``(ac_bots.gmt_create DESC,
   ac_bot_publish.gmt_create DESC)`` sort order.
2. Only ``bot_type == "desktop"`` without ``service_status_list`` skips the
   ``ac_bot_publish`` join and cross-table secondary sort key: desktop Bots
   cannot be published and ``update_bot_type`` only allows ``personal`` /
   ``service``.
3. ``provider`` filtering uses a correlated ``EXISTS`` semi-join instead of
   ``OUTER JOIN + DISTINCT`` over 45+ wide columns (which include ``TEXT``
   and ``VARCHAR(60000)`` payloads).
4. ``collaborator_user_id`` omits the redundant ``DISTINCT`` because
   ``ac_bot_collaborator`` enforces ``uk_bot_pk_user_env(bot_pk, user_id,
   env)`` (at most one row per ``ac_bots.id``). When ``owner_id`` is absent,
   it uses an explicit ``INNER JOIN`` so the optimizer can drive from
   ``idx_user_env_botpk``; similarly, ``service_status_list`` uses an
   explicit ``INNER JOIN`` on ``ac_bot_publish``.
5. Pagination uses **two-phase narrow-key lookup (Deferred Join)** plus
   **``LIMIT page_size + 1`` count avoidance**:
   - Phase 1 sorts and slices only ``(ac_bots.id[, ac_bot_publish.id][,
     ac_bot_collaborator.role])`` instead of carrying wide ``ext`` /
     ``description`` columns through the sort buffer.
   - When Phase 1 returns ``<= page_size`` rows on page 1 (including 0) or
     ``1..page_size`` rows on any later page, ``total`` is already known
     exactly (``offset + len(page_keys)``) with zero ``COUNT(*)`` round trip.
   - When a count is required (more pages exist, or an out-of-range page
     ``page > 1`` returned 0 rows), a flat ``SELECT COUNT(*)`` runs directly
     on the filtered ``FROM``/``JOIN`` graph without SQLAlchemy's legacy
     ``Query.count()`` wide-column subquery wrapper.
   - Phase 2 hydrates only the winning page's PKs via ``WHERE id IN (...)``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Query, Session

from agentclaw.community.utils.env_utils import get_current_env


class BotSearchQueries:
    """User-facing paginated Bot search with narrow-key pagination and flat count."""

    def _apply_search_bots_joins_and_filters(
        self,
        query: Query,
        *,
        env: str,
        skip_publish: bool,
        bot_publish_model: Any,
        bot_collaborator_model: Any,
        device_binding_model: Any,
        key: Optional[str],
        bot_status: Optional[str],
        public: Optional[str],
        owner_id: Optional[str],
        service_status_list: Optional[List[str]],
        bot_type: Optional[str],
        active_engine: Optional[str],
        collaborator_user_id: Optional[str],
        bot_id: Optional[str],
        provider: Optional[str],
        template_type: Optional[str],
        bot_status_list: Optional[List[str]],
    ) -> Query:
        """Attach the shared JOINs and WHERE filters to a key or count query."""
        if not skip_publish:
            publish_on = (bot_publish_model.source_bot_pk == self.Model.id) & (
                bot_publish_model.env == env
            )
            if service_status_list:
                query = query.join(bot_publish_model, publish_on).filter(
                    bot_publish_model.status.in_(service_status_list)
                )
            else:
                query = query.outerjoin(bot_publish_model, publish_on)

        if collaborator_user_id:
            collab_on = (
                (bot_collaborator_model.bot_pk == self.Model.id)
                & (bot_collaborator_model.env == env)
                & (bot_collaborator_model.user_id == collaborator_user_id)
            )
            if owner_id:
                query = query.outerjoin(bot_collaborator_model, collab_on).filter(
                    or_(
                        self.Model.owner_id == owner_id,
                        bot_collaborator_model.id.isnot(None),
                    )
                )
            else:
                query = query.join(bot_collaborator_model, collab_on)
        elif owner_id:
            query = query.filter(self.Model.owner_id == owner_id)

        query = query.filter(
            self.Model.is_delete == 0,
            self.Model.env == env,
        )

        if key:
            query = query.filter(self.Model.bot_name.like(f"%{key}%"))
        if bot_status:
            query = query.filter(self.Model.status == bot_status)
        if bot_status_list:
            query = query.filter(self.Model.status.in_(bot_status_list))
        if public:
            query = query.filter(self.Model.public == public)
        if bot_type:
            query = query.filter(self.Model.bot_type == bot_type)
        if active_engine:
            query = query.filter(self.Model.active_engine == active_engine)
        if bot_id:
            query = query.filter(self.Model.bot_id == bot_id)
        if template_type:
            query = query.filter(self.Model.template_type == template_type)

        if provider:
            query = query.filter(
                exists(
                    select(1)
                    .where(
                        device_binding_model.device_id == self.Model.device_id,
                        device_binding_model.env == env,
                        device_binding_model.device_provider == provider,
                    )
                    .correlate(self.Model)
                )
            )

        return query

    def _run_search_bots_count(
        self,
        db: Session,
        *,
        filter_kwargs: Dict[str, Any],
    ) -> int:
        """Execute a flat ``SELECT COUNT(*)`` without wide-column subquery wrapping."""
        count_query = self._apply_search_bots_joins_and_filters(
            db.query(func.count()).select_from(self.Model),
            **filter_kwargs,
        )
        return int(count_query.scalar() or 0)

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
        from agentclaw.community.core.devices.repository.models import (
            EntityDeviceBinding,
        )
        from agentclaw.community.core.service_bot.repository.models import (
            BotPublishModel,
        )

        env = get_current_env()
        skip_publish = bot_type == "desktop" and not service_status_list
        filter_kwargs: Dict[str, Any] = {
            "env": env,
            "skip_publish": skip_publish,
            "bot_publish_model": BotPublishModel,
            "bot_collaborator_model": BotCollaboratorModel,
            "device_binding_model": EntityDeviceBinding,
            "key": key,
            "bot_status": bot_status,
            "public": public,
            "owner_id": owner_id,
            "service_status_list": service_status_list,
            "bot_type": bot_type,
            "active_engine": active_engine,
            "collaborator_user_id": collaborator_user_id,
            "bot_id": bot_id,
            "provider": provider,
            "template_type": template_type,
            "bot_status_list": bot_status_list,
        }

        with self._db.orm_session() as db:
            if page_size <= 0:
                total = self._run_search_bots_count(db, filter_kwargs=filter_kwargs)
                return total, []

            offset = max((page - 1) * page_size, 0)

            key_columns: list[Any] = [self.Model.id.label("bot_pk")]
            if not skip_publish:
                key_columns.append(BotPublishModel.id.label("publish_pk"))
            if collaborator_user_id:
                key_columns.append(BotCollaboratorModel.role.label("user_role"))

            key_query = self._apply_search_bots_joins_and_filters(
                db.query(*key_columns).select_from(self.Model),
                **filter_kwargs,
            )

            if skip_publish:
                key_query = key_query.order_by(self.Model.gmt_create.desc())
            else:
                key_query = key_query.order_by(
                    self.Model.gmt_create.desc(),
                    BotPublishModel.gmt_create.desc(),
                )

            raw_keys = key_query.offset(offset).limit(page_size + 1).all()
            has_more = len(raw_keys) > page_size
            page_keys = raw_keys[:page_size]

            if has_more:
                total = self._run_search_bots_count(db, filter_kwargs=filter_kwargs)
            elif page_keys:
                total = offset + len(page_keys)
            elif offset == 0:
                return 0, []
            else:
                total = self._run_search_bots_count(db, filter_kwargs=filter_kwargs)
                return total, []

            # Phase 2: hydrate only the winning page's PKs.
            bot_pks = list(dict.fromkeys(row.bot_pk for row in page_keys))
            bots_by_pk = {
                bot.id: bot
                for bot in db.query(self.Model)
                .filter(self.Model.id.in_(bot_pks))
                .all()
            }

            pubs_by_pk: Dict[int, Any] = {}
            if not skip_publish:
                pub_pks = list(
                    dict.fromkeys(
                        row.publish_pk
                        for row in page_keys
                        if row.publish_pk is not None
                    )
                )
                if pub_pks:
                    pubs_by_pk = {
                        pub.id: pub
                        for pub in db.query(BotPublishModel)
                        .filter(BotPublishModel.id.in_(pub_pks))
                        .all()
                    }

            items: List[Dict[str, Any]] = []
            for row in page_keys:
                bot = bots_by_pk.get(row.bot_pk)
                if bot is None:
                    continue
                item = bot.to_dict()
                if skip_publish:
                    item["publish"] = None
                else:
                    pub = (
                        pubs_by_pk.get(row.publish_pk)
                        if row.publish_pk is not None
                        else None
                    )
                    item["publish"] = pub.to_dict() if pub is not None else None
                if collaborator_user_id:
                    item["user_role"] = row.user_role
                items.append(item)

            return total, items


__all__ = ["BotSearchQueries"]
