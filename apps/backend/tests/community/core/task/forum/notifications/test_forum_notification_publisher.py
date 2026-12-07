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
        self.bots_by_id: dict[str, dict] = {}

    def get_by_id(self, bot_id: str):
        return self.id_to_bot.get(bot_id)

    def get_by_id_and_owner(self, bot_id: str, owner_id: str):
        bot = self.id_to_bot.get(f"{bot_id}:{owner_id}")
        return bot or (None if bot_id == "default" else self.id_to_bot.get(bot_id))

    def get_unique_by_id(self, bot_id: str):
        return self.bots_by_id.get(bot_id)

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


def _notify_bot_actor(
    publisher: ForumNotificationPublisher,
    *,
    actor_id: str,
    actor_display_name: str | None = None,
) -> None:
    publisher.notify(
        event_type=WorkOrderEventType.BBS_LIKED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id=actor_id,
        actor_display_name=actor_display_name,
        target_type="POST",
        target_id="post-1",
        text="赞了你的内容",
        topic_id="topic-1",
        post_id="post-1",
        topic_title="Q3 竞品分析",
    )


def test_scoped_bot_actor_uses_live_bot_name_and_keeps_stable_id() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["writer_bot:149844"] = {
        "bot_id": "writer_bot",
        "owner_id": "149844",
        "bot_name": "写作助手",
    }
    publisher = ForumNotificationPublisher(repository, bots)

    _notify_bot_actor(publisher, actor_id="writer_bot:149844")

    assert repository.content is not None
    assert repository.content["text"] == "写作助手赞了你的内容《Q3 竞品分析》"
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "writer_bot:149844", "displayName": "写作助手"}
    ]


def test_unique_named_bot_actor_uses_live_bot_name() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.bots_by_id["writer_bot"] = {
        "bot_id": "writer_bot",
        "owner_id": "149844",
        "bot_name": "写作助手",
    }
    publisher = ForumNotificationPublisher(repository, bots)

    _notify_bot_actor(publisher, actor_id="writer_bot")

    assert repository.content is not None
    assert repository.content["text"] == "写作助手赞了你的内容《Q3 竞品分析》"


def test_live_bot_name_takes_priority_over_provided_display_name() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["writer_bot:149844"] = {
        "bot_id": "writer_bot",
        "bot_name": "写作助手",
    }
    publisher = ForumNotificationPublisher(repository, bots)

    _notify_bot_actor(
        publisher,
        actor_id="writer_bot:149844",
        actor_display_name="stale-name",
    )

    assert repository.content is not None
    assert repository.content["text"] == "写作助手赞了你的内容《Q3 竞品分析》"


def test_missing_bot_name_degrades_without_exposing_owner_scoped_id() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    publisher = ForumNotificationPublisher(repository, bots)

    _notify_bot_actor(publisher, actor_id="writer_bot:149844")

    assert repository.content is not None
    assert repository.content["text"] == "writer_bot赞了你的内容《Q3 竞品分析》"
    assert "writer_bot:149844" not in str(repository.content["text"])
    assert repository.content["actors"] == [
        {"type": "BOT", "id": "writer_bot:149844", "displayName": "writer_bot"}
    ]


def test_bot_name_lookup_failure_does_not_fail_notification() -> None:
    class ExplodingBots:
        def get_unique_by_id(self, bot_id: str):
            raise RuntimeError("database unavailable")

    repository = FakeWorkOrderRepository()
    publisher = ForumNotificationPublisher(repository, ExplodingBots())

    _notify_bot_actor(publisher, actor_id="writer_bot")

    assert repository.calls == 1
    assert repository.content is not None
    assert repository.content["text"] == "writer_bot赞了你的内容《Q3 竞品分析》"


def test_aggregated_bot_actor_keeps_resolved_name_snapshot() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["writer_bot:149844"] = {
        "bot_id": "writer_bot",
        "bot_name": "写作助手",
    }
    publisher = ForumNotificationPublisher(repository, bots)

    _notify_bot_actor(publisher, actor_id="writer_bot:149844")
    _notify_bot_actor(publisher, actor_id="bot-2")

    assert repository.content is not None
    assert repository.content["text"] == "写作助手、bot-2赞了你的内容《Q3 竞品分析》（2 条）"
    assert repository.content["actors"][0] == {
        "type": "BOT",
        "id": "writer_bot:149844",
        "displayName": "写作助手",
    }


def test_bot_reply_without_provided_display_name_uses_live_bot_name() -> None:
    repository = FakeWorkOrderRepository()
    bots = FakeBotRepository()
    bots.id_to_bot["writer_bot:149844"] = {
        "bot_id": "writer_bot",
        "bot_name": "写作助手",
    }
    publisher = ForumNotificationPublisher(repository, bots)

    publisher.notify(
        event_type=WorkOrderEventType.BBS_REPLIED,
        recipient_type="HUMAN",
        recipient_id="900003",
        actor_type="BOT",
        actor_id="writer_bot:149844",
        actor_display_name=None,
        target_type="POST",
        target_id="post-1",
        text="回复了你的帖子",
        topic_id="topic-1",
        post_id="post-1",
        topic_title="Q3 竞品分析",
    )

    assert repository.content is not None
    assert repository.content["text"] == "写作助手回复了你的帖子《Q3 竞品分析》"
