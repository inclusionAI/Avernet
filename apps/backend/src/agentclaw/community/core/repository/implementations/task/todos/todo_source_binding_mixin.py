"""Source-binding persistence operations shared by the Todo repository."""

from __future__ import annotations

import json

from agentclaw.community.core.repository.implementations.task.todos.models import (
    TodoSourceBindingModel,
)
from agentclaw.community.core.task.todos.errors import (
    TodoSourceAlreadyImportedError,
)
from agentclaw.community.core.task.todos.source_models import (
    TODO_SOURCE_IMPORT_MODE_METADATA_KEY,
    TodoSourceImportMode,
    TodoSourceInput,
)
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from agentclaw.community.plugin_api.database import DatabasePlugin


class TodoSourceBindingMixin:
    """Persist and read the external-source bindings attached to Todos."""

    _db: DatabasePlugin

    @classmethod
    def _source_binding_query(
        cls,
        db,
        *,
        space_id: int,
        source_type: str,
        source_item_id: str,
    ):
        return db.query(TodoSourceBindingModel).filter(
            TodoSourceBindingModel.space_id == space_id,
            TodoSourceBindingModel.source_type == source_type,
            TodoSourceBindingModel.source_item_id == source_item_id,
            TodoSourceBindingModel.env == get_current_env(),
            TodoSourceBindingModel.avernet_tenant == get_current_avernet_tenant(),
        )

    def _find_source_todo_id(
        self,
        *,
        space_id: int,
        source_type: str,
        source_item_id: str,
    ) -> str | None:
        with self._db.orm_session() as db:
            row = self._source_binding_query(
                db,
                space_id=space_id,
                source_type=source_type,
                source_item_id=source_item_id,
            ).one_or_none()
            return None if row is None else str(row.todo_id)

    @staticmethod
    def _source_binding_model(
        *,
        todo_id: str,
        space_id: int,
        source: TodoSourceInput,
        imported_by: str,
    ) -> TodoSourceBindingModel:
        return TodoSourceBindingModel(
            todo_id=todo_id,
            space_id=space_id,
            source_type=source.source_type,
            source_container_id=source.container_id,
            source_item_id=source.item_id,
            source_url=source.url,
            source_updated_at=source.updated_at,
            source_metadata_json=TodoSourceBindingMixin._source_metadata_json(source),
            imported_by=imported_by,
            env=get_current_env(),
            avernet_tenant=get_current_avernet_tenant(),
        )

    @staticmethod
    def _source_input(row: TodoSourceBindingModel) -> TodoSourceInput:
        metadata = json.loads(row.source_metadata_json or "{}")
        raw_import_mode = metadata.pop(
            TODO_SOURCE_IMPORT_MODE_METADATA_KEY,
            "manual",
        )
        import_mode: TodoSourceImportMode = (
            "automatic" if raw_import_mode == "automatic" else "manual"
        )
        return TodoSourceInput(
            source_type=row.source_type,
            container_id=row.source_container_id,
            item_id=row.source_item_id,
            url=row.source_url,
            updated_at=row.source_updated_at,
            metadata=metadata,
            import_mode=import_mode,
        )

    @staticmethod
    def _source_metadata_json(source: TodoSourceInput) -> str:
        metadata = dict(source.metadata)
        metadata[TODO_SOURCE_IMPORT_MODE_METADATA_KEY] = source.import_mode
        return json.dumps(
            metadata,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    def get_source_binding(self, *, todo_id: str) -> TodoSourceInput | None:
        with self._db.orm_session() as db:
            row = (
                db.query(TodoSourceBindingModel)
                .filter(
                    TodoSourceBindingModel.todo_id == todo_id,
                    TodoSourceBindingModel.env == get_current_env(),
                    TodoSourceBindingModel.avernet_tenant
                    == get_current_avernet_tenant(),
                )
                .one_or_none()
            )
            return None if row is None else self._source_input(row)

    def get_source_bindings(
        self, *, todo_ids: tuple[str, ...]
    ) -> dict[str, TodoSourceInput]:
        if not todo_ids:
            return {}
        with self._db.orm_session() as db:
            rows = (
                db.query(TodoSourceBindingModel)
                .filter(
                    TodoSourceBindingModel.todo_id.in_(todo_ids),
                    TodoSourceBindingModel.env == get_current_env(),
                    TodoSourceBindingModel.avernet_tenant
                    == get_current_avernet_tenant(),
                )
                .all()
            )
            return {row.todo_id: self._source_input(row) for row in rows}

    def get_imported_source_item_ids(
        self,
        *,
        space_id: int,
        source_type: str,
        source_item_ids: tuple[str, ...],
    ) -> set[str]:
        if not source_item_ids:
            return set()
        with self._db.orm_session() as db:
            rows = (
                db.query(TodoSourceBindingModel.source_item_id)
                .filter(
                    TodoSourceBindingModel.space_id == space_id,
                    TodoSourceBindingModel.source_type == source_type,
                    TodoSourceBindingModel.source_item_id.in_(source_item_ids),
                    TodoSourceBindingModel.env == get_current_env(),
                    TodoSourceBindingModel.avernet_tenant
                    == get_current_avernet_tenant(),
                )
                .all()
            )
            return {str(item_id) for item_id, in rows}
