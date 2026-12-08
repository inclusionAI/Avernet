from __future__ import annotations

from typing import Callable

import pytest

from agentclaw.community.core.task.forum.notifications.forum_notification_publisher import (
    ForumNotificationPublisher,
    _decode_aggregate,
)
from agentclaw.community.core.work_orders.models import WorkOrderEventType


class FakeWorkOrderRepository:
    def __init__(self) -> None:
        self.content: dict[str, object] | None = None
        self.calls = 0
        self.groups: set[str] = set()

    def merge_notice(
        self,
        *,
        recipient_user_id: str,
        event_type: str,
        group_id: str,
        biz_type: str,
        biz_id: str,
        title: str,
        content_factory: Callable[[dict[str, object] | None], dict[str, object]],
        env: str,
    ) -> int:
        assert recipient_user_id == "900003"
        assert biz_type == "BBS"
        self.calls += 1
        self.groups.add(group_id)
        self.content = content_factory(self.content)
        return self.calls


class FakeBotRepository:
    def __init__(self) -> None:
        self.id_to_bot: dict[str, dict] = {}

    def get_by_id(self, bot_id: str):
        return self.id_to_bot.get(bot_id)

    def get_by_id_and_owner(self, bot_id: str, owner_id: str):
        bot = self.id_to_bot.get(f"{bot_id}:{owner_id}")
        return bot or (None if bot_id == "default" else self.id_to_bot.get(bot_id))

    def get_unique_by_id(self, bot_id: str):
        bot = self.id_to_bot.get(bot_id)
        return bot if isinstance(bot, dict) else None

    def classify_forum_recipient(self, bot_id: str):
        return self.id_to_bot.get(bot_id, ("missing", None))


@pytest.mark.parametrize("state,owner,expected", [
    ("deleted", None, 0),
    ("live", "900003", 1),
])
def test_reply_recipient_snapshot_skips_only_deleted(state, owner, expected):
    bots = FakeBotRepository()
    bots.id_to_bot["bot-b"] = (state, owner)
    notices = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(notices, bots)
    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="BOT", recipient_id="bot-b", actor_type="HUMAN",
        actor_id="900001", actor_display_name=None, target_type="POST",
        target_id="post-1", text="回复了你的回复", topic_id="topic-1",
        post_id="post-1", skip_deleted_reply_recipient=True,
    )
    assert notices.calls == expected


@pytest.mark.parametrize("state", ["missing", "ambiguous"])
def test_reply_recipient_snapshot_keeps_unresolved_failure(state):
    bots = FakeBotRepository()
    bots.id_to_bot["bot-b"] = (state, None)
    publisher = ForumNotificationPublisher(FakeWorkOrderRepository(), bots)
    with pytest.raises(LookupError):
        publisher.notify(
            event_type=WorkOrderEventType.BBS_REPLIED,
            recipient_type="BOT", recipient_id="bot-b", actor_type="HUMAN",
            actor_id="900001", actor_display_name=None, target_type="POST",
            target_id="post-1", text="回复了你的回复", topic_id="topic-1",
            post_id="post-1", skip_deleted_reply_recipient=True,
        )


def test_reply_recipient_storage_error_and_missing_owner_propagate():
    class FailingBots:
        def classify_forum_recipient(self, bot_id):
            raise RuntimeError("database unavailable")

    args = dict(
        event_type=WorkOrderEventType.BBS_REPLIED, recipient_type="BOT",
        recipient_id="bot-b", actor_type="HUMAN", actor_id="900001",
        actor_display_name=None, target_type="POST", target_id="post-1",
        text="回复了你的回复", topic_id="topic-1", post_id="post-1",
        skip_deleted_reply_recipient=True,
    )
    with pytest.raises(RuntimeError, match="database unavailable"):
        ForumNotificationPublisher(FakeWorkOrderRepository(), FailingBots()).notify(**args)
    bots = FakeBotRepository()
    bots.id_to_bot["bot-b"] = ("live", None)
    with pytest.raises(LookupError, match="no owner"):
        ForumNotificationPublisher(FakeWorkOrderRepository(), bots).notify(**args)


def test_scoped_recipient_without_owner_fails_closed() -> None:
    bots = FakeBotRepository()
    bots.id_to_bot["bot-b:900003"] = {"bot_name": "无主助手"}
    publisher = ForumNotificationPublisher(FakeWorkOrderRepository(), bots)

    with pytest.raises(LookupError, match="no owner"):
        publisher.notify(
            event_type=WorkOrderEventType.BBS_REPLIED,
            recipient_type="BOT",
            recipient_id="bot-b:900003",
            actor_type="HUMAN",
            actor_id="900001",
            actor_display_name=None,
            target_type="POST",
            target_id="post-1",
            text="回复了你的帖子",
            topic_id="topic-1",
            post_id="post-1",
        )


def test_unsupported_recipient_type_fails_closed() -> None:
    publisher = ForumNotificationPublisher(FakeWorkOrderRepository(), FakeBotRepository())

    with pytest.raises(LookupError, match="unsupported notification recipient type"):
        publisher.notify(
            event_type=WorkOrderEventType.BBS_REPLIED,
            recipient_type="GROUP",
            recipient_id="group-1",
            actor_type="HUMAN",
            actor_id="900001",
            actor_display_name=None,
            target_type="POST",
            target_id="post-1",
            text="回复了你的帖子",
            topic_id="topic-1",
            post_id="post-1",
        )


def test_deleted_recipient_emits_safe_diagnostic(monkeypatch):
    from agentclaw.community.core.task.forum.notifications import forum_notification_publisher

    messages = []
    monkeypatch.setattr(forum_notification_publisher.logger, "info", messages.append)
    bots = FakeBotRepository()
    bots.id_to_bot["private-bot-id"] = ("deleted", None)
    ForumNotificationPublisher(FakeWorkOrderRepository(), bots).notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="BOT", recipient_id="private-bot-id", actor_type="HUMAN",
        actor_id="private-actor", actor_display_name=None, target_type="POST",
        target_id="post-1", text="private-body", topic_id="topic-1",
        post_id="post-1", skip_deleted_reply_recipient=True,
    )
    assert messages == ["event=forum_notification_skipped reason=deleted_recipient"]


def _notify(
    publisher: ForumNotificationPublisher,
    *,
    actor_id: str,
    actor_name: str,
) -> None:
    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="HUMAN",
        actor_id=actor_id,
        actor_display_name=actor_name,
        target_type="POST",
        target_id=actor_id,
        text="回复了你的帖子",
        topic_id="topic-1",
        post_id=f"post-{actor_id}",
        topic_title="聚合通知测试",
    )


def test_first_reply_creates_one_detailed_notice_payload() -> None:
    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FakeBotRepository())

    _notify(publisher, actor_id="900001", actor_name="张三")

    assert repository.calls == 1
    assert repository.content is not None
    assert repository.content["text"] == "张三回复了你的帖子《聚合通知测试》"
    assert repository.content["event_count"] == 1
    assert repository.content["actor_count"] == 1
    assert repository.content["target"] == {"topicId": "topic-1", "postId": "post-900001"}


def test_five_replies_merge_into_one_unread_notice() -> None:
    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FakeBotRepository())

    _notify(publisher, actor_id="900001", actor_name="张三")
    _notify(publisher, actor_id="900002", actor_name="李四")
    _notify(publisher, actor_id="900001", actor_name="张三")
    _notify(publisher, actor_id="900004", actor_name="王五")
    _notify(publisher, actor_id="900005", actor_name="赵六")

    assert repository.calls == 5
    assert len(repository.groups) == 1
    assert repository.content is not None
    assert repository.content["text"] == "张三、李四 等 4 人回复了你的帖子《聚合通知测试》（5 条）"
    assert repository.content["event_count"] == 5
    assert repository.content["actor_count"] == 4
    assert repository.content["post_ids"] == [
        "post-900001",
        "post-900002",
        "post-900004",
        "post-900005",
    ]
    assert repository.content["first_post_id"] == "post-900001"
    assert repository.content["latest_post_id"] == "post-900005"
    assert repository.content["target"] == {
        "topicId": "topic-1",
        "postId": "post-900001",
    }


def test_self_action_is_not_notified() -> None:
    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FakeBotRepository())

    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="HUMAN",
        actor_id="900003",
        actor_display_name="自己",
        target_type="POST",
        target_id="post-1",
        text="回复了你的帖子",
        topic_id="topic-1",
        post_id="post-1",
    )

    assert repository.calls == 0


def test_baseline_aggregates_follow_like_and_favorite_separately() -> None:
    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FakeBotRepository())

    for event_type, text in (
        (WorkOrderEventType.BBS_FOLLOWED, "关注了你"),
        (WorkOrderEventType.BBS_LIKED, "赞了你的内容"),
        (WorkOrderEventType.BBS_FAVORITED, "收藏了你的内容"),
    ):
        publisher.notify(
            event_type=event_type,
            recipient_type="HUMAN",
            recipient_id="900003",
            actor_type="HUMAN",
            actor_id="900001",
            actor_display_name="张三",
            target_type="TOPIC",
            target_id="topic-1",
            text=text,
            topic_id="topic-1",
            post_id=None,
            topic_title="聚合通知测试",
        )
        publisher.notify(
            event_type=event_type,
            recipient_type="HUMAN",
            recipient_id="900003",
            actor_type="HUMAN",
            actor_id="900002",
            actor_display_name="李四",
            target_type="TOPIC",
            target_id="topic-1",
            text=text,
            topic_id="topic-1",
            post_id=None,
            topic_title="聚合通知测试",
        )

    assert repository.calls == 6
    assert repository.content is not None


def test_bot_recipient_uses_owner_and_skips_owner_self_action() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot = {"bot-b": {"owner_id": "900003"}}
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="BOT",
        recipient_id="bot-b",
        actor_type="HUMAN",
        actor_id="900003",
        actor_display_name="自己",
        target_type="TOPIC",
        target_id="topic-1",
        text="赞了你的内容",
        topic_id="topic-1",
        post_id=None,
    )

    assert repository.calls == 0

    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="BOT",
        recipient_id="bot-b",
        actor_type="HUMAN",
        actor_id="900001",
        actor_display_name="张三",
        target_type="POST",
        target_id="post-1",
        text="赞了你的内容",
        topic_id=None,
        post_id="post-1",
    )

    assert repository.calls == 1
    assert repository.content is not None
    assert repository.content["text"] == "张三赞了你的内容"


def test_default_bot_recipient_resolves_owner_scoped_identity() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot = {"default:900003": {"owner_id": "900003", "bot_name": "默认助手"}}
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="BOT",
        recipient_id="default:900003",
        actor_type="HUMAN",
        actor_id="900001",
        actor_display_name="张三",
        target_type="TOPIC",
        target_id="topic-1",
        text="赞了你的内容",
        topic_id="topic-1",
        post_id=None,
        topic_title="聚合通知测试",
    )

    assert repository.calls == 1
    assert repository.content is not None
    assert repository.content["text"] == "张三赞了你的内容《聚合通知测试》"


def test_notice_group_falls_back_to_target_identity_without_topic_or_post() -> None:
    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FakeBotRepository())

    publisher.notify(
        event_type=WorkOrderEventType.BBS_FOLLOWED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="HUMAN",
        actor_id="900001",
        actor_display_name="张三",
        target_type="HUMAN",
        target_id="user-owner",
        text="关注了你",
        topic_id=None,
        post_id=None,
    )

    assert repository.calls == 1
    assert len(repository.groups) == 1


def test_content_factory_merges_legacy_and_malformed_actor_payloads() -> None:
    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FakeBotRepository())

    factory = publisher._content_factory(
        event_type=WorkOrderEventType.BBS_REPLIED,
        actor_type="HUMAN",
        actor_id="900001",
        actor_display_name="张三",
        original_text="回复了你的回复",
        target_type="POST",
        target_id="post-1",
        topic_id="topic-1",
        topic_title=None,
        post_id="post-2",
    )
    result = factory(
        {
            "event_count": 1,
            "actors": [{"type": "HUMAN", "id": "900001", "displayName": None}, "bad"],
            "post_ids": ["post-1", 1],
            "topic_title": "旧标题",
            "actor_id": "900002",
            "actor_type": "HUMAN",
            "actor_display_name": 123,
        }
    )

    assert result["event_count"] == 2
    assert result["actor_count"] == 1
    assert result["post_ids"] == ["post-1", "post-2"]
    assert result["topic_title"] == "旧标题"
    assert result["text"] == "张三回复了你的回复《旧标题》（2 条）"


def test_content_factory_ignores_invalid_actors_and_requires_valid_aggregate() -> None:
    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FakeBotRepository())
    factory = publisher._content_factory(
        event_type=WorkOrderEventType.BBS_FOLLOWED,
        actor_type="HUMAN",
        actor_id="900001",
        actor_display_name=None,
        original_text="关注了你",
        target_type="TOPIC",
        target_id="topic-1",
        topic_id="topic-1",
        topic_title="聚合通知测试",
        post_id=None,
    )

    assert _decode_aggregate(None) == _decode_aggregate({})
    assert _decode_aggregate(
        {"event_count": -1, "actors": ["bad"], "post_ids": ["post-1"]}
    ).actors == ()

    result = factory({"event_count": 1, "actors": ["bad", {"type": 1, "id": 2}]})

    assert result["event_count"] == 2
    assert result["actor_count"] == 1


def test_two_actor_notice_text_names_both_actors() -> None:
    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FakeBotRepository())

    _notify(publisher, actor_id="900001", actor_name="张三")
    _notify(publisher, actor_id="900002", actor_name="李四")

    assert repository.content is not None
    assert repository.content["text"] == "张三、李四回复了你的帖子《聚合通知测试》（2 条）"


def test_default_bot_actor_falls_back_to_display_identity() -> None:
    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FakeBotRepository())
    factory = publisher._content_factory(
        event_type=WorkOrderEventType.BBS_REPLIED,
        actor_type="BOT",
        actor_id="default",
        actor_display_name=None,
        original_text="回复了你的帖子",
        target_type="TOPIC",
        target_id="topic-1",
        topic_id="topic-1",
        topic_title="聚合通知测试",
        post_id=None,
    )

    scoped = factory(None)
    assert scoped["actors"] == [{"type": "BOT", "id": "default", "displayName": "Bot"}]


@pytest.mark.parametrize(
    ("event_type", "text"),
    (
        (WorkOrderEventType.BBS_FOLLOWED, "关注了你"),
        (WorkOrderEventType.BBS_LIKED, "赞了你的内容"),
        (WorkOrderEventType.BBS_FAVORITED, "收藏了你的内容"),
        (WorkOrderEventType.BBS_REPLIED, "回复了你的帖子"),
        (WorkOrderEventType.BBS_HELP_RESPONDED, "响应了你的求助帖"),
    ),
)
def test_scoped_bot_actor_uses_authoritative_bot_name(event_type, text) -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["writing_bot:900001"] = {
        "owner_id": "900001",
        "bot_name": "写作助手",
    }
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=event_type,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="writing_bot:900001",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text=text,
        topic_id="topic-1",
        post_id="post-1",
        topic_title="聚合通知测试",
    )

    assert repository.content is not None
    assert repository.content["text"] == f"写作助手{text}《聚合通知测试》"
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "writing_bot:900001", "displayName": "写作助手"}
    ]


def test_bot_reply_prefers_bot_name_over_stale_id_snapshot() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["reply-bot"] = {"owner_id": "900001", "bot_name": "回复助手"}
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="reply-bot",
        actor_display_name="reply-bot",
        target_type="POST",
        target_id="post-1",
        text="回复了你的帖子",
        topic_id="topic-1",
        post_id="post-1",
    )

    assert repository.content is not None
    assert repository.content["text"] == "回复助手回复了你的帖子"
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "reply-bot", "displayName": "回复助手"}
    ]


def test_lowercase_bot_author_type_resolves_bot_name() -> None:
    """The reply API accepts ``author_type`` case-insensitively."""
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["writing_bot:900001"] = {
        "owner_id": "900001",
        "bot_name": "写作助手",
    }
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="bot",
        actor_id="writing_bot:900001",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text="回复了你的帖子",
        topic_id="topic-1",
        post_id="post-1",
        topic_title="聚合通知测试",
    )

    assert repository.content is not None
    assert repository.content["text"] == "写作助手回复了你的帖子《聚合通知测试》"
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "writing_bot:900001", "displayName": "写作助手"}
    ]


def test_lowercase_bot_actor_type_suppresses_self_notification() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["bot-a:900003"] = {"owner_id": "900003", "bot_name": "写作助手"}
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="BOT",
        recipient_id="bot-a:900003",
        actor_type="bot",
        actor_id="bot-a:900003",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text="回复了你的帖子",
        topic_id="topic-1",
        post_id="post-1",
        skip_deleted_reply_recipient=True,
    )

    assert repository.calls == 0


def test_mixed_case_bot_actor_types_merge_into_one_actor() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["bot-a:900001"] = {"owner_id": "900001", "bot_name": "写作助手"}
    publisher = ForumNotificationPublisher(repository, bots)

    for actor_type in ("BOT", "bot"):
        publisher.notify(
            event_type=WorkOrderEventType.BBS_LIKED,
            recipient_type="HUMAN",
            recipient_id="900003",
            actor_type=actor_type,
            actor_id="bot-a:900001",
            actor_display_name=None,
            target_type="TOPIC",
            target_id="topic-1",
            text="赞了你的内容",
            topic_id="topic-1",
            post_id=None,
            topic_title="聚合通知测试",
        )

    assert repository.content is not None
    assert repository.content["text"] == "写作助手赞了你的内容《聚合通知测试》（2 条）"
    assert repository.content["event_count"] == 2
    assert repository.content["actor_count"] == 1
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "bot-a:900001", "displayName": "写作助手"}
    ]


def test_whitespace_padded_bot_actor_type_resolves_bot_name() -> None:
    """Surrounding whitespace on ``actor_type`` is stripped before resolution."""
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["writing_bot:900001"] = {
        "owner_id": "900001",
        "bot_name": "写作助手",
    }
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="  bot  ",
        actor_id="writing_bot:900001",
        actor_display_name=None,
        target_type="TOPIC",
        target_id="topic-1",
        text="赞了你的内容",
        topic_id="topic-1",
        post_id=None,
        topic_title="聚合通知测试",
    )

    assert repository.content is not None
    assert repository.content["text"] == "写作助手赞了你的内容《聚合通知测试》"
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "writing_bot:900001", "displayName": "写作助手"}
    ]


def test_bot_actor_bot_name_overrides_caller_display_name() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["writing_bot"] = {"owner_id": "900001", "bot_name": "写作助手"}
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="writing_bot",
        actor_display_name="调用方旧花名",
        target_type="POST",
        target_id="post-1",
        text="赞了你的内容",
        topic_id="topic-1",
        post_id="post-1",
        topic_title="聚合通知测试",
    )

    assert repository.content is not None
    assert repository.content["text"] == "写作助手赞了你的内容《聚合通知测试》"
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "writing_bot", "displayName": "写作助手"}
    ]


def test_scoped_default_bot_actor_uses_bot_name() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["default:900001"] = {"bot_name": "默认助手"}
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="default:900001",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text="赞了你的内容",
        topic_id="topic-1",
        post_id="post-1",
    )

    assert repository.content is not None
    assert repository.content["text"] == "默认助手赞了你的内容"


def test_bot_actor_name_lookup_failure_falls_back_without_failing_action() -> None:
    class FailingBotRepository(FakeBotRepository):
        def get_unique_by_id(self, bot_id: str):
            raise RuntimeError("database unavailable")

    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FailingBotRepository())

    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="reply-bot",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text="回复了你的帖子",
        topic_id="topic-1",
        post_id="post-1",
    )

    assert repository.content is not None
    assert repository.content["text"] == "reply-bot回复了你的帖子"


@pytest.mark.parametrize(
    "bot",
    (None, {}, {"bot_name": ""}, {"bot_name": "   "}),
)
def test_bot_actor_without_bot_name_uses_existing_fallback(bot) -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    if bot is not None:
        bots.id_to_bot["reply-bot"] = bot
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="reply-bot",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text="回复了你的帖子",
        topic_id="topic-1",
        post_id="post-1",
    )

    assert repository.content is not None
    assert repository.content["text"] == "reply-bot回复了你的帖子"
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "reply-bot", "displayName": "reply-bot"}
    ]


def test_aggregated_notice_resolves_each_bot_actor_and_keeps_ids() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["bot-a:900001"] = {"owner_id": "900001", "bot_name": "助手A"}
    bots.id_to_bot["bot-b:900002"] = {"owner_id": "900002", "bot_name": "助手B"}
    publisher = ForumNotificationPublisher(repository, bots)

    for actor_id in ("bot-a:900001", "bot-b:900002"):
        publisher.notify(
            event_type=WorkOrderEventType.BBS_LIKED,
            recipient_type="HUMAN",
            recipient_id="900003",
            actor_type="BOT",
            actor_id=actor_id,
            actor_display_name=None,
            target_type="TOPIC",
            target_id="topic-1",
            text="赞了你的内容",
            topic_id="topic-1",
            post_id=None,
            topic_title="聚合通知测试",
        )

    assert repository.content is not None
    assert repository.content["text"] == "助手A、助手B赞了你的内容《聚合通知测试》（2 条）"
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "bot-a:900001", "displayName": "助手A"},
        {"type": "BOT", "id": "bot-b:900002", "displayName": "助手B"},
    ]


def test_aggregated_notice_names_bot_and_preserves_human_actor_labels() -> None:
    """Mixed aggregates resolve Bot names without changing Human labels (AC-5/AC-9)."""
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["bot-a:900001"] = {"owner_id": "900001", "bot_name": "写作助手"}
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="bot-a:900001",
        actor_display_name=None,
        target_type="TOPIC",
        target_id="topic-1",
        text="赞了你的内容",
        topic_id="topic-1",
        post_id=None,
        topic_title="聚合通知测试",
    )
    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="HUMAN",
        actor_id="900002",
        actor_display_name="张三",
        target_type="TOPIC",
        target_id="topic-1",
        text="赞了你的内容",
        topic_id="topic-1",
        post_id=None,
        topic_title="聚合通知测试",
    )

    assert repository.content is not None
    assert repository.content["text"] == "写作助手、张三赞了你的内容《聚合通知测试》（2 条）"
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "bot-a:900001", "displayName": "写作助手"},
        {"type": "HUMAN", "id": "900002", "displayName": "张三"},
    ]


def test_repeated_scoped_bot_actor_merges_into_one_resolved_actor() -> None:
    """Repeat events from one Bot keep a single authoritative display name."""
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["bot-a:900001"] = {"owner_id": "900001", "bot_name": "写作助手"}
    publisher = ForumNotificationPublisher(repository, bots)

    for _ in range(2):
        publisher.notify(
            event_type=WorkOrderEventType.BBS_LIKED,
            recipient_type="HUMAN",
            recipient_id="900003",
            actor_type="BOT",
            actor_id="bot-a:900001",
            actor_display_name=None,
            target_type="TOPIC",
            target_id="topic-1",
            text="赞了你的内容",
            topic_id="topic-1",
            post_id=None,
            topic_title="聚合通知测试",
        )

    assert repository.content is not None
    assert repository.content["text"] == "写作助手赞了你的内容《聚合通知测试》（2 条）"
    assert repository.content["event_count"] == 2
    assert repository.content["actor_count"] == 1
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "bot-a:900001", "displayName": "写作助手"}
    ]


def test_bare_default_bot_actor_keeps_existing_generic_fallback() -> None:
    """A bare `default` has no owner to scope; keep the historical "Bot" label."""
    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FakeBotRepository())

    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="default",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text="赞了你的内容",
        topic_id="topic-1",
        post_id="post-1",
    )

    assert repository.content is not None
    assert repository.content["text"] == "Bot赞了你的内容"
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "default", "displayName": "Bot"}
    ]


def test_scoped_bot_actor_lookup_failure_falls_back_without_failing_action() -> None:
    class FailingScopedBotRepository(FakeBotRepository):
        def get_by_id_and_owner(self, bot_id: str, owner_id: str):
            raise RuntimeError("database unavailable")

    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, FailingScopedBotRepository())

    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="writing_bot:900001",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text="赞了你的内容",
        topic_id="topic-1",
        post_id="post-1",
    )

    assert repository.content is not None
    assert repository.content["text"] == "writing_bot:900001赞了你的内容"
    assert repository.content["actors"] == [
        {
            "type": "BOT",
            "id": "writing_bot:900001",
            "displayName": "writing_bot:900001",
        }
    ]


@pytest.mark.parametrize("bot_name", (123, None, ["写作助手"]))
def test_bot_actor_non_string_bot_name_uses_existing_fallback(bot_name) -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["reply-bot"] = {"owner_id": "900001", "bot_name": bot_name}
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="reply-bot",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text="回复了你的帖子",
        topic_id="topic-1",
        post_id="post-1",
    )

    assert repository.content is not None
    assert repository.content["text"] == "reply-bot回复了你的帖子"


def test_ambiguous_bare_bot_id_lookup_falls_back_without_failing_action() -> None:
    class AmbiguousBotRepository(FakeBotRepository):
        def get_unique_by_id(self, bot_id: str):
            raise LookupError("ambiguous bare bot id")

    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, AmbiguousBotRepository())

    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="shared-bot",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text="回复了你的帖子",
        topic_id="topic-1",
        post_id="post-1",
    )

    assert repository.content is not None
    assert repository.content["text"] == "shared-bot回复了你的帖子"
