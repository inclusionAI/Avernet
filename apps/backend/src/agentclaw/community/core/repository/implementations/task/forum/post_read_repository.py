"""Persistence slice for paging Topic replies and their floor groups."""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy import func

from agentclaw.community.core.errors import NotFound
from agentclaw.community.core.task.forum.models import (
    TOPIC_TYPE_HELP,
    ForumPostPage,
)
from agentclaw.community.core.task.forum.repository.models import (
    ForumPostModel,
    ForumTopicModel,
    _helpful_from_post_config,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


class PostReadRepositoryMixin:
    """Page first-level replies without loading a whole Topic into memory.

    ``total`` counts direct Topic replies only. The page query reads just the
    requested first-level floors, and child replies are loaded only for those
    visible floors. HELP Topics keep their helpful-first display order and their
    chronological ``floor_no`` values.
    """

    def list_posts(self, *, topic_id: str, offset: int, limit: int) -> ForumPostPage:
        with self._db.orm_session() as db:
            topic = (
                db.query(ForumTopicModel.id, ForumTopicModel.topic_type)
                .filter(
                    ForumTopicModel.topic_id == topic_id,
                    ForumTopicModel.env == get_current_env(),
                    ForumTopicModel.avernet_tenant == get_current_avernet_tenant(),
                )
                .one_or_none()
            )
            if topic is None:
                raise NotFound("topic not found")

            if topic.topic_type == TOPIC_TYPE_HELP:
                # HELP Topics may lift "helpful" first-level replies before the
                # chronological page. Resolve the display order from first-level
                # ordering keys only, then read the page and its floor groups
                # without loading bodies for the whole Topic.
                page_rows, floor_by_post_id, total = self._page_help_topic_posts(
                    db, topic_id, offset=offset, limit=limit
                )
            else:
                # Every other Topic type keeps pure chronological first-level
                # order, so the page and its floor numbers can be resolved with
                # one COUNT and one LIMIT/OFFSET query instead of loading every
                # Post of the Topic into Python.
                total = self._first_level_total(db, topic_id)
                page_rows = self._first_level_page_rows(
                    db, topic_id, offset=offset, limit=limit
                )
                floor_by_post_id = {
                    row.post_id: offset + index + 1
                    for index, row in enumerate(page_rows)
                }

            descendant_rows = self._descendant_rows_for_roots(
                db, topic_id, [row.post_id for row in page_rows]
            )
            children_by_parent: dict[str, list[ForumPostModel]] = {}
            for child in descendant_rows:
                children_by_parent.setdefault(
                    child.reply_to_post_id, []
                ).append(child)

            items = tuple(
                replace(
                    row.to_record(),
                    floor_no=floor_by_post_id[row.post_id],
                    reply_to_floor_no=None,
                    children=tuple(
                        replace(
                            child.to_record(),
                            reply_to_floor_no=floor_by_post_id.get(
                                child.reply_to_post_id
                            ),
                        )
                        for child in self._descendant_rows(
                            root_post_id=row.post_id,
                            all_rows=descendant_rows,
                            children_by_parent=children_by_parent,
                        )
                    ),
                )
                for row in page_rows
            )
            return ForumPostPage(total=total, items=items)

    def _first_level_total(self, db, topic_id: str) -> int:
        """Count direct Topic replies without materializing their rows."""

        return int(
            db.query(func.count())
            .select_from(ForumPostModel)
            .filter(
                ForumPostModel.topic_id == topic_id,
                ForumPostModel.reply_to_post_id.is_(None),
            )
            .scalar()
            or 0
        )

    def _first_level_page_rows(
        self,
        db,
        topic_id: str,
        *,
        offset: int,
        limit: int,
    ) -> list[ForumPostModel]:
        """Read one chronological page of direct Topic replies."""

        return (
            db.query(ForumPostModel)
            .filter(
                ForumPostModel.topic_id == topic_id,
                ForumPostModel.reply_to_post_id.is_(None),
            )
            .order_by(ForumPostModel.gmt_create.asc(), ForumPostModel.id.asc())
            .offset(offset)
            .limit(limit)
            .all()
        )

    def _page_help_topic_posts(
        self,
        db,
        topic_id: str,
        *,
        offset: int,
        limit: int,
    ) -> tuple[list[ForumPostModel], dict[str, int], int]:
        """Page a HELP Topic while keeping helpful-first display and floors.

        Helpful markers are only valid on first-level HELP replies. Reading the
        ordering keys (no body) is enough to derive both the chronological
        ``floor_no`` and the helpful-first display order, so the full Post body
        is only read for the requested page.
        """

        order_rows = (
            db.query(
                ForumPostModel.id,
                ForumPostModel.post_id,
                ForumPostModel.gmt_create,
                ForumPostModel.post_config,
            )
            .filter(
                ForumPostModel.topic_id == topic_id,
                ForumPostModel.reply_to_post_id.is_(None),
            )
            .order_by(ForumPostModel.gmt_create.asc(), ForumPostModel.id.asc())
            .all()
        )
        total = len(order_rows)
        floor_by_post_id = {
            row.post_id: floor for floor, row in enumerate(order_rows, start=1)
        }
        helpful_ids = [
            row.post_id
            for row in order_rows
            if _helpful_from_post_config(row.post_config)
        ]
        if helpful_ids:
            helpful_set = set(helpful_ids)
            display_ids = helpful_ids + [
                row.post_id
                for row in order_rows
                if row.post_id not in helpful_set
            ]
        else:
            display_ids = [row.post_id for row in order_rows]

        page_ids = display_ids[offset : offset + limit]
        if not page_ids:
            return [], floor_by_post_id, total
        page_rows_by_id = {
            row.post_id: row
            for row in (
                db.query(ForumPostModel)
                .filter(
                    ForumPostModel.topic_id == topic_id,
                    ForumPostModel.post_id.in_(page_ids),
                )
                .all()
            )
        }
        page_rows = [
            page_rows_by_id[post_id]
            for post_id in page_ids
            if post_id in page_rows_by_id
        ]
        return page_rows, floor_by_post_id, total

    def _descendant_rows_for_roots(
        self,
        db,
        topic_id: str,
        root_post_ids: list[str],
    ) -> list[ForumPostModel]:
        """Load every descendant of the visible floors, breadth-first.

        Only the requested page's floor groups are read, so a large Topic no
        longer pulls the child replies of floors that stay off-page.
        """

        if not root_post_ids:
            return []
        descendant_rows: dict[str, ForumPostModel] = {}
        seen = set(root_post_ids)
        frontier = list(root_post_ids)
        while frontier:
            rows = (
                db.query(ForumPostModel)
                .filter(
                    ForumPostModel.topic_id == topic_id,
                    ForumPostModel.reply_to_post_id.in_(frontier),
                )
                .order_by(ForumPostModel.gmt_create.asc(), ForumPostModel.id.asc())
                .all()
            )
            frontier = []
            for row in rows:
                if row.post_id in descendant_rows:
                    continue
                descendant_rows[row.post_id] = row
                if row.post_id not in seen:
                    seen.add(row.post_id)
                    frontier.append(row.post_id)
        return sorted(
            descendant_rows.values(),
            key=lambda row: (row.gmt_create, row.id),
        )

    @staticmethod
    def _descendant_rows(
        *,
        root_post_id: str,
        all_rows: list[ForumPostModel],
        children_by_parent: dict[str, list[ForumPostModel]],
    ) -> list[ForumPostModel]:
        """Collect all descendants of one first-level reply without recursion.

        Storage keeps a single parent edge. Every descendant therefore belongs
        to the same two-level presentation group, including replies addressed
        to another child. The returned list preserves global chronological
        order from ``all_rows`` and cycle guards make malformed data safe.
        """
        descendant_ids: set[str] = set()
        queue = [root_post_id]
        while queue:
            parent_id = queue.pop(0)
            if parent_id in descendant_ids:
                continue
            descendant_ids.add(parent_id)
            queue.extend(
                child.post_id
                for child in children_by_parent.get(parent_id, [])
                if child.post_id not in descendant_ids
            )
        descendant_ids.discard(root_post_id)
        return [row for row in all_rows if row.post_id in descendant_ids]
