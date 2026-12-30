"""Import Dima work items into normalized, editable Todo drafts."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Iterable

from injector import inject

from agentclaw.community.core.task.todos.errors import (
    TodoSourceAuthError,
    TodoSourceResponseError,
    TodoSourceUnavailableError,
    TodoSourceWorkItemNotFoundError,
)
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.models import (
    MAX_TITLE_LENGTH,
)
from agentclaw.community.core.task.todos.source_models import (
    MAX_TODO_SOURCE_METADATA_JSON_BYTES,
    MAX_TODO_SOURCE_PARTICIPANTS,
    MAX_TODO_SOURCE_PARTICIPANT_TEXT_LENGTH,
    MAX_TODO_SOURCE_URL_LENGTH,
    TODO_SOURCE_PARTICIPANTS_METADATA_KEY,
    TodoSourceDraft,
    TodoSourceProject,
    TodoSourceWorkItem,
    TodoSourceWorkItemKind,
)
from agentclaw.community.core.task.todos.source_client_protocol import (
    TodoSourceClientProtocol,
)
from agentclaw.community.core.task.todos.source_service_protocol import (
    TodoSourceServiceProtocol,
)
from agentclaw.community.core.task.todos.todo_content import normalize_todo_description
from agentclaw.community.plugin_api.auth import AuthRequestContext



class TodoSourceService(TodoSourceServiceProtocol):
    """Use the authenticated Human's Dima MCP identity for read-only imports."""

    @inject
    def __init__(
        self,
        client: TodoSourceClientProtocol,
        repository: TodoRepositoryProtocol,
        space_access: SpaceAccessServiceProtocol,
    ) -> None:
        self._client = client
        self._repository = repository
        self._space_access = space_access

    def list_projects(
        self,
        *,
        actor_id: str,
        auth_request: AuthRequestContext,
    ) -> tuple[TodoSourceProject, ...]:
        payload = self._call(
            actor_id=actor_id,
            auth_request=auth_request,
            tool_name="queryUserSpaceAndProject",
            parameter={},
        )
        projects = _normalize_projects(payload)
        if not projects and not isinstance(payload, (dict, list)):
            raise TodoSourceResponseError("Dima project response is not recognizable")
        return projects

    def list_work_items(
        self,
        *,
        actor_id: str,
        auth_request: AuthRequestContext,
        project_id: str,
        space_id: int,
        query: str | None = None,
    ) -> tuple[TodoSourceWorkItem, ...]:
        self._space_access.require_space_member(
            space_id=space_id,
            user_id=actor_id,
        )
        payload = self._call(
            actor_id=actor_id,
            auth_request=auth_request,
            tool_name="queryUserWorkItemList",
            parameter={
                "workspaceId" if project_id.upper().startswith("W") else "projectId": (
                    project_id
                )
            },
        )
        items = _normalize_work_items(payload, project_id=project_id)
        normalized_query = (query or "").strip().casefold()
        if normalized_query:
            items = tuple(
                item
                for item in items
                if normalized_query in item.title.casefold()
                or normalized_query in item.id.casefold()
            )
        if not items and not isinstance(payload, (dict, list)):
            raise TodoSourceResponseError("Dima work-item response is not recognizable")
        if not items:
            return items
        imported_ids = self._repository.get_imported_source_item_ids(
            space_id=space_id,
            source_type="dima",
            source_item_ids=tuple(item.id for item in items),
        )
        return tuple(
            replace(item, already_imported=item.id in imported_ids)
            for item in items
        )

    def load_work_item_draft(
        self,
        *,
        actor_id: str,
        auth_request: AuthRequestContext,
        project_id: str,
        work_item_id: str,
    ) -> TodoSourceDraft:
        payload = self._call(
            actor_id=actor_id,
            auth_request=auth_request,
            tool_name="queryWorkItemDetail",
            parameter={"workItemId": work_item_id},
        )
        detail = _select_work_item_detail(payload, work_item_id)
        if detail is None:
            raise TodoSourceWorkItemNotFoundError(work_item_id)
        return _draft_from_detail(
            detail,
            project_id=project_id,
            work_item_id=work_item_id,
        )

    def _call(
        self,
        *,
        actor_id: str,
        auth_request: AuthRequestContext,
        tool_name: str,
        parameter: dict[str, object],
    ) -> object:
        try:
            raw = self._client.call(
                actor_id=actor_id,
                auth_request=auth_request,
                tool_name=tool_name,
                arguments=parameter,
            )
        except (
            TodoSourceAuthError,
            TodoSourceResponseError,
            TodoSourceUnavailableError,
        ):
            raise
        except Exception as exc:  # noqa: BLE001 -- transport errors are normalized
            raise TodoSourceUnavailableError("Dima MCP call failed") from exc
        if raw is None:
            raise TodoSourceUnavailableError("Dima MCP call failed")
        return _decode_tool_result(raw)


def _decode_tool_result(raw: object) -> object:
    current = raw
    for _ in range(4):
        if isinstance(current, dict):
            if current.get("isError") is True or current.get("success") is False:
                raise TodoSourceUnavailableError("Dima MCP tool returned an error")
            content = current.get("content")
            if isinstance(content, list):
                texts = [
                    item.get("text")
                    for item in content
                    if isinstance(item, dict) and isinstance(item.get("text"), str)
                ]
                if texts:
                    current = "\n".join(texts)
                    continue
            for key in ("data", "result"):
                if key in current and len(current) == 1:
                    current = current[key]
                    break
            else:
                return current
            continue
        if isinstance(current, str):
            text = current.strip()
            if not text:
                return {}
            try:
                current = json.loads(text)
            except json.JSONDecodeError as exc:
                raise TodoSourceResponseError(
                    "Dima MCP returned non-JSON text"
                ) from exc
            continue
        return current
    return current


def _walk_dicts(value: object) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for nested in value.values():
            yield from _walk_dicts(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _walk_dicts(nested)


def _text(record: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = record.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _normalize_projects(payload: object) -> tuple[TodoSourceProject, ...]:
    projects: dict[str, TodoSourceProject] = {}
    for record in _walk_dicts(payload):
        workspace_id = _text(record, "workspaceId", "workspace_id")
        project_id = _text(
            record,
            "projectId",
            "project_id",
            "projectCode",
            "project_code",
        )
        container_id = project_id or workspace_id
        kind = "workspace" if workspace_id and not project_id else "project"
        name = _text(
            record,
            "projectName",
            "project_name",
            "projectTitle",
            "project_title",
            "workspaceName",
            "workspace_name",
            "name",
            "subject",
            "title",
        )
        generic_id = _text(record, "id")
        has_project_shape = any(
            record.get(key) not in (None, "")
            for key in (
                "projectName",
                "project_name",
                "projectTitle",
                "project_title",
            )
        )
        has_workspace_shape = any(
            record.get(key) not in (None, "")
            for key in ("workspaceName", "workspace_name")
        )
        if container_id is None and generic_id:
            generic_kind = (
                "workspace"
                if has_workspace_shape or generic_id.upper().startswith("W")
                else "project"
            )
            if (
                has_project_shape
                or has_workspace_shape
                or generic_id.upper().startswith(("P", "W"))
            ):
                container_id = generic_id
                kind = generic_kind
        if container_id is None:
            continue
        if name:
            projects[container_id] = TodoSourceProject(
                id=container_id,
                name=name,
                kind=kind,
            )
    return tuple(sorted(projects.values(), key=lambda item: item.name.casefold()))


def _normalize_kind(value: str | None) -> TodoSourceWorkItemKind:
    normalized = (value or "").casefold()
    if "bug" in normalized or "缺陷" in normalized:
        return "bug"
    if "req" in normalized or "需求" in normalized:
        return "req"
    return "task"


def _work_item_from_record(
    record: dict[str, Any],
    *,
    project_id: str,
) -> TodoSourceWorkItem | None:
    item_id = _text(
        record,
        "workItemId",
        "workitemId",
        "work_item_id",
        "itemId",
        "item_id",
    )
    generic_id = _text(record, "id")
    has_work_item_shape = any(
        record.get(key) not in (None, "")
        for key in (
            "workItemTypeName",
            "work_item_type_name",
            "templateTypeName",
            "template_type_name",
            "objectTypeName",
            "object_type_name",
            "workitemCategory",
        )
    )
    if item_id is None and generic_id and (generic_id.isdigit() or has_work_item_shape):
        item_id = generic_id
    title = _text(record, "subject", "title", "name", "workItemName")
    if item_id is None or title is None:
        return None
    category = _normalize_kind(
        _text(
            record,
            "workItemTypeName",
            "work_item_type_name",
            "templateTypeName",
            "template_type_name",
            "objectTypeName",
            "object_type_name",
            "workitemCategory",
            "type",
            "category",
        )
    )
    return TodoSourceWorkItem(
        id=item_id,
        project_id=(
            _text(record, "projectId", "project_id", "workspaceId", "workspace_id")
            or project_id
        ),
        category=category,
        title=title[:MAX_TITLE_LENGTH],
        status=_text(record, "statusName", "status_name", "status"),
        priority_name=_text(
            record,
            "priorityName",
            "priority_name",
            "priority",
        ),
        source_url=(
            (
                source_url[:MAX_TODO_SOURCE_URL_LENGTH]
                if (source_url := _text(record, "url", "webUrl", "web_url", "detailUrl"))
                else None
            )
        ),
        created_at=_text(
            record,
            "gmtCreate",
            "gmt_create",
            "createdAt",
            "created_at",
        ),
        updated_at=_text(
            record,
            "updatedAt",
            "updated_at",
            "gmtModified",
            "gmt_modified",
            "modifiedAt",
        ),
    )


def _normalize_work_items(
    payload: object,
    *,
    project_id: str,
) -> tuple[TodoSourceWorkItem, ...]:
    items: dict[str, TodoSourceWorkItem] = {}
    for record in _walk_dicts(payload):
        item = _work_item_from_record(record, project_id=project_id)
        if item is not None:
            items[item.id] = item
    return tuple(items.values())


def _select_work_item_detail(
    payload: object,
    work_item_id: str,
) -> dict[str, Any] | None:
    candidates: list[tuple[int, dict[str, Any]]] = []
    for record in _walk_dicts(payload):
        record_id = _text(
            record,
            "workItemId",
            "workitemId",
            "work_item_id",
            "itemId",
            "item_id",
            "id",
        )
        if record_id != work_item_id:
            continue
        score = sum(
            1
            for key in (
                "subject",
                "title",
                "content",
                "description",
                "statusName",
                "templateTypeName",
                "url",
            )
            if record.get(key) not in (None, "")
        )
        candidates.append((score, record))
    if not candidates:
        root = payload if isinstance(payload, dict) else None
        if root and _text(root, "subject", "title", "name"):
            return root
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _plain_text(value: object) -> str:
    return normalize_todo_description(value)


def _processor_metadata(detail: dict[str, Any]) -> dict[str, str]:
    """Extract only the Dima processor fields needed by later product flows."""

    processor_id = _text(
        detail,
        "processorId",
        "processor_id",
        "processorNo",
        "processor_no",
        "processorUserId",
        "processor_user_id",
    )
    processor_name = _text(
        detail,
        "processorName",
        "processor_name",
        "processorNick",
        "processor_nick",
    )
    processor = detail.get("processor")
    if isinstance(processor, dict):
        processor_id = processor_id or _text(
            processor,
            "id",
            "userId",
            "user_id",
            "employeeNo",
            "employee_no",
            "workNo",
            "work_no",
            "login",
        )
        processor_name = processor_name or _text(
            processor,
            "name",
            "displayName",
            "display_name",
            "nickName",
            "nick_name",
            "realName",
            "real_name",
        )
    elif processor is not None and str(processor).strip():
        raw_processor = str(processor).strip()
        if raw_processor.isdigit() or raw_processor.upper().startswith("WB"):
            processor_id = processor_id or raw_processor
        else:
            processor_name = processor_name or raw_processor

    metadata: dict[str, str] = {}
    if processor_id:
        metadata["processor_id"] = processor_id
    if processor_name:
        metadata["processor_name"] = processor_name
    return metadata


def _creator_metadata(detail: dict[str, Any]) -> dict[str, str]:
    """Extract the Dima work-item creator for one-time follower seeding.

    The upstream detail shape is an external MCP contract, so candidate keys
    stay tolerant and mirror ``_processor_metadata``. Missing creator fields
    only mean the participant seed still runs.
    """

    creator_id = _text(
        detail,
        "creatorId",
        "creator_id",
        "createdBy",
        "created_by",
        "reporterId",
        "reporter_id",
    )
    creator_name = _text(
        detail,
        "creatorName",
        "creator_name",
        "reporterName",
        "reporter_name",
    )
    creator = detail.get("creator")
    if creator is None:
        creator = detail.get("reporter")
    if isinstance(creator, dict):
        user = creator.get("user")
        record = user if isinstance(user, dict) else creator
        creator_id = creator_id or _text(
            record,
            "userId",
            "user_id",
            "employeeNo",
            "employee_no",
            "workNo",
            "work_no",
            "login",
            "id",
        )
        creator_name = creator_name or _text(
            record,
            "displayName",
            "display_name",
            "name",
            "nickName",
            "nick_name",
            "realName",
            "real_name",
        )
    elif creator is not None and str(creator).strip():
        raw_creator = str(creator).strip()
        if raw_creator.isdigit() or raw_creator.upper().startswith("WB"):
            creator_id = creator_id or raw_creator
        else:
            creator_name = creator_name or raw_creator

    metadata: dict[str, str] = {}
    if creator_id:
        metadata["creator_id"] = creator_id
    if creator_name:
        metadata["creator_name"] = creator_name
    return metadata


def _participants(detail: dict[str, Any]) -> list[object]:
    participants = detail.get("participants")
    if isinstance(participants, dict):
        for key in ("participants", "items", "list", "members"):
            nested = participants.get(key)
            if isinstance(nested, list):
                return nested
        return list(participants.values())
    return participants if isinstance(participants, list) else []


def _participant_snapshot(participant: object) -> dict[str, str] | None:
    if isinstance(participant, dict):
        user = participant.get("user")
        record = user if isinstance(user, dict) else participant
        user_id = _text(
            record,
            "userId",
            "user_id",
            "employeeNo",
            "employee_no",
            "workNo",
            "work_no",
            "login",
        )
        user_name = _text(
            record,
            "displayName",
            "display_name",
            "name",
            "nickName",
            "nick_name",
            "realName",
            "real_name",
        )
    elif isinstance(participant, str) and participant.strip():
        raw_participant = participant.strip()
        user_id = (
            raw_participant
            if raw_participant.isdigit() or raw_participant.upper().startswith("WB")
            else ""
        )
        user_name = raw_participant
    else:
        user_id = ""
        user_name = ""
    if not user_id and not user_name:
        return None
    return {
        "user_id": user_id[:MAX_TODO_SOURCE_PARTICIPANT_TEXT_LENGTH],
        "user_name": user_name[:MAX_TODO_SOURCE_PARTICIPANT_TEXT_LENGTH],
    }


def _source_metadata(detail: dict[str, Any]) -> dict[str, str]:
    """Build the bounded Dima source snapshot used by Todo imports."""

    metadata = {**_creator_metadata(detail), **_processor_metadata(detail)}
    participants: list[dict[str, str]] = []
    for participant in _participants(detail):
        snapshot = _participant_snapshot(participant)
        if snapshot is not None and snapshot not in participants:
            participants.append(snapshot)
        if len(participants) == MAX_TODO_SOURCE_PARTICIPANTS:
            break
    while participants:
        snapshot = dict(metadata)
        snapshot[TODO_SOURCE_PARTICIPANTS_METADATA_KEY] = json.dumps(
            participants,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        encoded = json.dumps(
            snapshot,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(encoded) <= MAX_TODO_SOURCE_METADATA_JSON_BYTES:
            metadata = snapshot
            break
        participants.pop()
    return metadata


def _draft_from_detail(
    detail: dict[str, Any],
    *,
    project_id: str,
    work_item_id: str,
) -> TodoSourceDraft:
    item = _work_item_from_record(detail, project_id=project_id)
    title = _text(detail, "subject", "title", "name", "workItemName")
    if not title:
        raise TodoSourceResponseError("Dima work-item title is missing")
    category = (
        item.category
        if item
        else _normalize_kind(
            _text(
                detail,
                "templateTypeName",
                "workItemTypeName",
                "workitemCategory",
                "type",
                "category",
            )
        )
    )
    content = ""
    for key in (
        "content",
        "description",
        "detail",
        "workItemContent",
        "work_item_content",
        "body",
    ):
        if detail.get(key) not in (None, ""):
            content = _plain_text(detail[key])
            if content:
                break
    return TodoSourceDraft(
        source_type="dima",
        project_id=project_id,
        work_item_id=work_item_id,
        category=category,
        title=title[:MAX_TITLE_LENGTH],
        description=content,
        source_url=_text(detail, "url", "webUrl", "web_url", "detailUrl"),
        source_updated_at=(
            item.updated_at
            if item
            else _text(detail, "updatedAt", "updated_at", "gmtModified")
        ),
        metadata=_source_metadata(detail),
    )
