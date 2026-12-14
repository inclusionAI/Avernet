from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos.models import (
    TodoMode,
    TodoPage,
    TodoRecord,
    TodoStatus,
)
from agentclaw.community.core.task.todos.services.todo_service import TodoService
from agentclaw.community.core.task.todos.todo_content import (
    normalize_todo_description,
)

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        ("None", ""),
        ("[]", ""),
        ("{}", ""),
        ('{"description":"核心内容。","metadata": []}', "核心内容。"),
        ('{"data":{"content":"嵌套内容"},"metadata": []}', "嵌套内容"),
        (
            '<h3 data-lake-id="heading"><span>需求描述</span></h3>'
            "<p>第一段<br />第二段，<strong>必须完成</strong>，"
            '<a href="https://dima.example/work-item/1">查看来源</a>&#32;</p>'
            '<card type="block" name="hr"></card>'
            "<ul><li>一</li><li>二</li></ul>",
            "### 需求描述\n\n第一段\n第二段，**必须完成**，"
            "[查看来源](https://dima.example/work-item/1)\n\n- 一\n- 二",
        ),
        (
            "# 标题\n\n**重点**和`字段名`\n\n- 一\n- 二\n\n> 引用一下",
            "# 标题\n\n**重点**和`字段名`\n\n- 一\n- 二\n\n> 引用一下",
        ),
        ('```json\n{"content":"代码内说明"}\n```', "代码内说明"),
    ],
)
def test_normalize_todo_description_preserves_safe_markdown_structure(
    value: object, expected: str
) -> None:
    assert normalize_todo_description(value) == expected


def test_normalize_todo_description_preserves_lake_indent_and_ordered_start() -> None:
    value = (
        "<ol><li><strong>来源 Dima</strong></li></ol>"
        '<ul data-lake-indent="1"><li>详情页上出现入口。</li></ul>'
        '<ol start="2"><li><strong>新页面打开</strong></li></ol>'
        '<ul data-lake-indent="1"><li>不替换当前详情页。</li></ul>'
    )

    assert normalize_todo_description(value) == "\n".join(
        (
            "1. **来源 Dima**",
            "   - 详情页上出现入口。",
            "2. **新页面打开**",
            "   - 不替换当前详情页。",
        )
    )


def test_normalize_todo_description_preserves_structurally_nested_lists() -> (
    None
):
    value = (
        "<ul><li>一级"
        '<ul data-lake-indent="2"><li>三级</li></ul>'
        "</li><li>下一项</li></ul>"
    )

    assert normalize_todo_description(value) == "\n".join(
        (
            "- 一级",
            "      - 三级",
            "- 下一项",
        )
    )



def test_normalize_todo_description_is_idempotent() -> None:
    value = "<h3>需求描述</h3><p>**重点**内容</p><ul><li>一</li><li>二</li></ul>"
    normalized = normalize_todo_description(value)

    assert normalize_todo_description(normalized) == normalized


def test_normalize_todo_description_keeps_plain_paragraphs_and_lists() -> None:
    value = "第一段\n\n第二段\n\n- 一\n- 二\n\n1. 三\n2. 四"

    assert normalize_todo_description(value) == value


def test_normalize_todo_description_drops_executable_html_and_unsafe_links() -> None:
    value = (
        '<p data-lake-id="body">安全内容'
        '<script>alert("xss")</script>'
        '<a href="javascript:alert(1)" onclick="attack()">普通文本</a></p>'
    )

    assert normalize_todo_description(value) == "安全内容普通文本"


def test_normalize_todo_description_decodes_encoded_lake_html_before_conversion() -> (
    None
):
    value = "&lt;h3&gt;需求描述&lt;/h3&gt;&lt;p&gt;正文&amp;说明&lt;/p&gt;"

    assert normalize_todo_description(value) == "### 需求描述\n\n正文&说明"


def _todo(**overrides: Any) -> TodoRecord:
    values: dict[str, Any] = {
        "todo_id": "todo_1",
        "space_id": 7,
        "title": "历史待办",
        "description": "legacy",
        "bot_id": "",
        "bot_name": "平台代理",
        "status": TodoStatus.NOT_STARTED,
        "collab_context_id": None,
        "created_by": "user_1",
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    return TodoRecord(**values)


@dataclass
class _Repository:
    def __init__(self, rows: tuple[TodoRecord, ...] = ()) -> None:
        self.rows = {row.todo_id: row for row in rows}
        self.created: dict[str, Any] | None = None

    def create_todo(self, **kwargs: Any) -> TodoRecord:
        self.created = kwargs
        todo = _todo(
            todo_id="todo-created",
            title=kwargs["title"],
            description=kwargs["description"],
            bot_id=kwargs["bot_id"],
            bot_name=kwargs["bot_name"],
            created_by=kwargs["created_by"],
        )
        self.rows[todo.todo_id] = todo
        return todo

    def get_todo(self, *, todo_id: str) -> TodoRecord:
        return self.rows[todo_id]

    def list_todos(self, **kwargs: Any) -> TodoPage:
        return TodoPage(total=len(self.rows), items=tuple(self.rows.values()))

    def get_source_binding(self, *, todo_id: str) -> None:
        return None

    def get_source_bindings(self, *, todo_ids: tuple[str, ...]) -> dict[str, object]:
        return {}

    def get_completed_at_by_todo_ids(
        self, *, todo_ids: tuple[str, ...]
    ) -> dict[str, datetime]:
        return {}

    def list_stages(self, *, todo_id: str) -> tuple[()]:
        return ()


class _SpaceAccess:
    def require_space_member(self, **kwargs: Any):
        return (
            SimpleNamespace(id=kwargs["space_id"], env=""),
            SimpleNamespace(
                user_id=kwargs["user_id"],
                user_name="测试用户",
            ),
        )


class _Unused:
    pass


def _service(repository: _Repository) -> TodoService:
    return TodoService(
        repository=repository,
        space_access=_SpaceAccess(),
        bot_repository=_Unused(),
        collaboration=_Unused(),
        execution=_Unused(),
    )


def test_create_todo_stores_normalized_description_before_persistence() -> None:
    repository = _Repository()
    service = _service(repository)
    raw = '{"description":"# 需求\\n\\n**重点**"}'
    expected = "# 需求\n\n**重点**"

    created = service.create_todo(
        space_id=7,
        actor_id="user_1",
        title="新待办",
        description=raw,
        bot_id=None,
        mode=TodoMode.PLATFORM_AUTO,
    )

    assert repository.created is not None
    assert repository.created["description"] == expected
    assert created.description == expected


def test_create_todo_checks_size_after_transport_normalization() -> None:
    repository = _Repository()
    service = _service(repository)
    raw = "<p>" + ("<b></b>" * 5_000) + "<span>核心内容</span></p>"

    created = service.create_todo(
        space_id=7,
        actor_id="user_1",
        title="新待办",
        description=raw,
        bot_id=None,
        mode=TodoMode.PLATFORM_AUTO,
    )

    assert repository.created is not None
    assert repository.created["description"] == "核心内容"
    assert created.description == "核心内容"


def test_create_todo_still_rejects_non_string_description() -> None:
    repository = _Repository()
    service = _service(repository)

    with pytest.raises(ValidationError, match="description must be a string"):
        service.create_todo(
            space_id=7,
            actor_id="user_1",
            title="新待办",
            description=3,
            bot_id=None,
            mode=TodoMode.PLATFORM_AUTO,
        )

    assert repository.created is None


def test_todo_reads_project_legacy_description_without_backfilling_storage() -> None:
    raw = "<h3>需求描述</h3><p>第一段</p><ul><li>一</li><li>二</li></ul>"
    repository = _Repository(rows=(_todo(todo_id="todo-legacy", description=raw),))
    service = _service(repository)
    expected = "### 需求描述\n\n第一段\n\n- 一\n- 二"

    detail = service.get_todo(todo_id="todo-legacy", actor_id="user_1")
    page = service.list_todos(
        space_id=7,
        actor_id="user_1",
        keyword=None,
        status=None,
        page=1,
        page_size=10,
    )

    assert detail.description == expected
    assert [item.description for item in page.items] == [expected]
    assert repository.rows["todo-legacy"].description == raw
