"""Recording host capabilities shared by real five-table runtime tests."""

import json
from unittest.mock import AsyncMock
from uuid import uuid4

from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    BotSendResult,
    BotSessionRuntimeStatus,
)


class LiveBots:
    def classify_forum_recipient(self, bot_id):
        assert bot_id in {"worker", "todo-planner"}
        return ("live", "planner-owner" if bot_id == "todo-planner" else "creator")


class FakeBot:
    def __init__(self, rerun="build", stages=("build",), action="OPTIMIZE"):
        self._rerun = rerun
        self.runs = {}
        self.planning_requests = []
        self.keyed = {}
        self.get_session_runtime_status = AsyncMock(side_effect=self._observe)
        self.cancel_run = AsyncMock()
        self.get_session_messages = AsyncMock(return_value=[])
        descriptions = {
            "DO_NOTHING": "",
            "OPTIMIZE": "repair the failed step",
            "RE_DO": "retry under unchanged instructions after the transient failure",
            "SHUTDOWN": "stop the workflow as explicitly requested by the user",
        }
        self.send_message = AsyncMock(side_effect=self._send_message)
        self.get_run = AsyncMock(
            return_value={
                "status": "COMPLETED",
                "result": {
                    "content": json.dumps(
                        {
                            "schema_version": "todo-replan@1",
                            "action": action,
                            "reason": "retry after feedback",
                            "adjustment": "resolve the reported failure before rerunning"
                            if action != "DO_NOTHING"
                            else "",
                            "stages": [
                                {
                                    "stage": name,
                                    "action": action
                                    if name == self._rerun
                                    else "DO_NOTHING",
                                    "adjustment": descriptions[action]
                                    if name == self._rerun
                                    else "",
                                }
                                for name in stages
                            ],
                        }
                    )
                }
            }
        )

    async def _send_message(self, *, bot_id, message, metadata, message_id=None):
        if metadata.get("product_capability") == "stage-improvement-agent@1":
            self.planning_requests.append(
                dict(
                    bot_id=bot_id,
                    message=message,
                    metadata=metadata,
                    message_id=message_id,
                )
            )
        else:
            assert message_id is None
        if message_id is not None and message_id in self.keyed:
            return self.keyed[message_id]
        run_id = message_id or str(uuid4())
        session_id = metadata.get("session_id") or f"session-{run_id}"
        self.runs[session_id] = run_id
        sent = BotSendResult(run_id, session_id)
        if message_id is not None:
            self.keyed[message_id] = sent
        return sent

    async def _observe(self, session_id, **kwargs):
        return BotSessionRuntimeStatus(
            session_id=session_id,
            found=True,
            run_id=self.runs[session_id],
            state="final",
            started_at=1,
            last_event_seq=1,
        )

    api_key_prefix = "prefix"


class FakeSender:
    channels = frozenset({"markdown"})

    def send(self, message, *, channel="markdown"):
        return "message-id"
