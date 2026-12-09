from __future__ import annotations

import unittest

from agentclaw.community.core.task.domain.identity import compose_bot_identity
from agentclaw.community.core.task.task_harness.relay_session_recovery import (
    RelaySessionPreconditionError,
    RelaySessionRecovery,
    RELAY_HARNESS_RESUME_PROMPT,
    relay_harness_resume_prompt,
)
from agentclaw.community.core.task.task_harness.runtime_probe import (
    _last_message_cursor,
)


class _FakeOpenApiBot:
    def __init__(self):
        self.calls = []
        self.run_calls = []
        self.cancel_calls = []
        self.events = []
        self.runs = {"old-run": {"status": "RUNNING"}}
        self.messages = [
            {"id": "new", "created_at": "2026-10-20T18:17:26Z", "content": "new"},
            {
                "id": "old",
                "created_at": "2026-10-20T18:02:42Z",
                "content": "production APIs can be newest first",
            },
        ]

    async def get_session_messages(
        self, session_id, limit=20, bot_id=None, lifecycle_stage=None
    ):
        return list(self.messages)

    async def get_run(self, run_id):
        self.run_calls.append(run_id)
        return self.runs[run_id]

    async def send_message(self, *, bot_id, message, metadata, message_id=None):
        self.calls.append({"bot_id": bot_id, "message": message, "metadata": metadata})
        self.events.append(("send", message))
        from agentclaw.community.core.task.task_runner.client.ports import BotSendResult

        return BotSendResult(run_id="resume-run", session_id=metadata["session_id"])

    async def cancel_run(self, run_id):
        self.cancel_calls.append(run_id)
        self.events.append(("abort", run_id))


class _FakeBcs:
    def __init__(self):
        self.session_calls = []

    async def get_group(self, group_id):
        assert group_id == "g1"
        return {"driver_bot": "bot-bcs-uuid"}

    async def send_session_chat(
        self, session_id, *, message, caller_bearer=None, idempotency_key=None
    ):
        self.session_calls.append(
            {
                "session_id": session_id,
                "message": message,
                "caller_bearer": caller_bearer,
            }
        )
        return {"delivered": True, "session_id": session_id, "run_id": "resume-run"}


class _FakeTokens:
    def get_token(self, bot_uuid):
        assert bot_uuid == "bot-bcs-uuid"
        return "bearer-token"


class _Node:
    def __init__(
        self, *, assignee=None, owner_id=None, group_id=None, session_id=None,
        lifecycle_stage=None, task_id="t1", node_id="n1", relay_token="relay-token",
        relay_token_present=True,
    ):
        self.task_id = task_id
        self.node_id = node_id
        from agentclaw.community.core.task.domain.models import RuntimeInfo

        props = {}
        if group_id:
            props["group_id"] = group_id
        if session_id:
            props["session_id"] = session_id
        if owner_id:
            props["assignee_owner_id"] = owner_id
        if lifecycle_stage:
            props["lifecycle_stage"] = lifecycle_stage
        if relay_token_present:
            props["relay_token"] = relay_token
        self.run_info = RuntimeInfo(assignee=assignee, extend_props=props)


class RelaySessionRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_openapi_resume_reuses_existing_session_and_composed_identity(self):
        bot = _FakeOpenApiBot()
        recovery = RelaySessionRecovery(bot=bot, backend_url="http://localhost:8888")
        node = _Node(assignee="bot1", owner_id="146836", session_id="engine-session")

        result = await recovery.resume(node)

        self.assertEqual(result.channel, "openapi_bot_session")
        self.assertEqual(result.session_id, "engine-session")
        self.assertTrue(bot.calls[0]["message"].startswith(RELAY_HARNESS_RESUME_PROMPT))

        self.assertEqual(
            bot.calls,
            [
                {
                    "bot_id": compose_bot_identity("bot1", "146836"),
                    "message": relay_harness_resume_prompt(
                        task_id="t1",
                        node_id="n1",
                        relay_token="relay-token",
                        backend_url="http://localhost:8888",
                    ),
                    "metadata": {"session_id": "engine-session"},
                }
            ],
        )

    async def test_openapi_resume_aborts_stale_run_before_sending_resume(self):
        bot = _FakeOpenApiBot()
        recovery = RelaySessionRecovery(bot=bot, backend_url="http://localhost:8888")
        node = _Node(assignee="bot1", owner_id="146836", session_id="engine-session")

        await recovery.resume(
            node, abort_before_resume_run_id="old-run"
        )

        self.assertEqual(bot.run_calls, ["old-run"])
        self.assertEqual(bot.cancel_calls, ["old-run"])
        self.assertEqual(len(bot.calls), 1)
        self.assertEqual(bot.events[0], ("abort", "old-run"))
        self.assertEqual(bot.events[1][0], "send")

    async def test_openapi_resume_skips_abort_when_persisted_run_is_terminal(self):
        bot = _FakeOpenApiBot()
        bot.runs = {"old-run": {"status": "COMPLETED"}}
        recovery = RelaySessionRecovery(bot=bot, backend_url="http://localhost:8888")
        node = _Node(assignee="bot1", owner_id="146836", session_id="engine-session")

        result = await recovery.resume(
            node, abort_before_resume_run_id="old-run"
        )

        self.assertEqual(bot.run_calls, ["old-run"])
        self.assertEqual(bot.cancel_calls, [])
        self.assertEqual(result.dispatch_handle, "resume-run")

    async def test_openapi_resume_continues_when_pre_abort_run_cannot_be_found(self):
        class _RunNotFound(_FakeOpenApiBot):
            async def get_run(self, run_id):
                self.run_calls.append(run_id)
                raise RuntimeError("run not found")

        bot = _RunNotFound()
        recovery = RelaySessionRecovery(bot=bot, backend_url="http://localhost:8888")
        node = _Node(assignee="bot1", owner_id="146836", session_id="engine-session")

        with self.assertLogs("task.harness.relay", level="ERROR") as captured:
            result = await recovery.resume(
                node, abort_before_resume_run_id="old-run"
            )

        self.assertEqual(bot.run_calls, ["old-run"])
        self.assertEqual(bot.cancel_calls, [])
        self.assertEqual(len(bot.calls), 1)
        self.assertEqual(result.dispatch_handle, "resume-run")
        self.assertTrue(any(
            "pre-abort failed; continue resume" in line for line in captured.output
        ))

    async def test_openapi_resume_continues_after_pre_abort_failure(self):
        class _AbortFailed(_FakeOpenApiBot):
            async def cancel_run(self, run_id):
                self.cancel_calls.append(run_id)
                self.events.append(("abort", run_id))
                raise RuntimeError("engine unreachable")

        bot = _AbortFailed()
        recovery = RelaySessionRecovery(bot=bot, backend_url="http://localhost:8888")
        node = _Node(assignee="bot1", owner_id="146836", session_id="engine-session")

        with self.assertLogs("task.harness.relay", level="ERROR") as captured:
            result = await recovery.resume(
                node, abort_before_resume_run_id="old-run"
            )

        self.assertEqual(bot.cancel_calls, ["old-run"])
        self.assertEqual(bot.events[0], ("abort", "old-run"))
        self.assertEqual(len(bot.calls), 1)
        self.assertEqual(result.dispatch_handle, "resume-run")
        self.assertTrue(any(
            "pre-abort failed; continue resume" in line for line in captured.output
        ))

    async def test_openapi_resume_preserves_draft_lifecycle_stage(self):
        bot = _FakeOpenApiBot()
        recovery = RelaySessionRecovery(bot=bot, backend_url="http://localhost:8888")
        node = _Node(
            assignee="bot1",
            owner_id="146836",
            session_id="engine-session",
            lifecycle_stage="draft",
        )

        await recovery.resume(node)

        self.assertEqual(
            bot.calls[0]["metadata"],
            {
                "session_id": "engine-session",
                "bot_options": {"lifecycle_stage": "draft"},
            },
        )

    async def test_bcs_resume_posts_to_existing_group_session(self):
        bcs = _FakeBcs()
        recovery = RelaySessionRecovery(bot=object(), bcs=bcs, bot_tokens=_FakeTokens(), backend_url="http://localhost:8888")
        node = _Node(assignee="g1", group_id="g1", session_id="group-session")

        result = await recovery.resume(node)

        self.assertEqual(result.channel, "bcs_session")
        self.assertEqual(result.dispatch_handle, "resume-run")
        self.assertEqual(
            bcs.session_calls,
            [
                {
                    "session_id": "group-session",
                    "message": relay_harness_resume_prompt(
                        task_id="t1",
                        node_id="n1",
                        relay_token="relay-token",
                        backend_url="http://localhost:8888",
                    ),
                    "caller_bearer": "bearer-token",
                }
            ],
        )

    async def test_group_resume_rejects_pre_resume_abort(self):
        bcs = _FakeBcs()
        recovery = RelaySessionRecovery(
            bcs=bcs, bot_tokens=_FakeTokens(), backend_url="http://localhost:8888"
        )
        node = _Node(assignee="g1", group_id="g1", session_id="group-session")

        with self.assertRaisesRegex(
            RelaySessionPreconditionError, "only supported by the OpenAPI Bot session"
        ):
            await recovery.resume(node, abort_before_resume_run_id="old-run")

        self.assertEqual(bcs.session_calls, [])

    async def test_resume_prompt_carries_strong_identity_without_backend_step_hint(self):
        bot = _FakeOpenApiBot()
        recovery = RelaySessionRecovery(bot=bot, backend_url="http://localhost:8888")
        node = _Node(assignee="bot1", owner_id="146836", session_id="engine-session")

        await recovery.resume(node)

        message = bot.calls[0]["message"]
        self.assertTrue(message.startswith(RELAY_HARNESS_RESUME_PROMPT))
        self.assertIn("[harness-resume]", message)
        self.assertIn("task_id=t1", message)
        self.assertIn("node_id=n1", message)
        self.assertIn("relay_token=relay-token", message)
        self.assertIn("backend_url=http://localhost:8888", message)
        self.assertNotIn("后端恢复范围", message)
        self.assertNotIn("resume_step", message)
        self.assertIn("accepted_execution_patch", RELAY_HARNESS_RESUME_PROMPT)
        self.assertIn("accepted_plan_report", RELAY_HARNESS_RESUME_PROMPT)
        self.assertIn("幂等继续", RELAY_HARNESS_RESUME_PROMPT)

    async def test_resume_fails_closed_when_identity_is_missing(self):
        recovery = RelaySessionRecovery(
            bot=_FakeOpenApiBot(), backend_url="http://localhost:8888"
        )

        for node in (
            _Node(assignee="bot1", session_id="engine-session", relay_token_present=False),
            _Node(assignee="bot1", session_id="engine-session", node_id=""),
            _Node(assignee="bot1", session_id="engine-session", task_id=""),
        ):
            with self.subTest(task_id=node.task_id, node_id=node.node_id):
                with self.assertRaisesRegex(
                    RelaySessionPreconditionError,
                    "requires task_id, node_id, relay_token and backend_url",
                ):
                    await recovery.resume(node)

    async def test_resume_fails_closed_when_backend_url_is_missing_or_invalid(self):
        bot = _FakeOpenApiBot()
        node = _Node(assignee="bot1", owner_id="146836", session_id="engine-session")

        for backend_url in ("", "ftp://localhost"):
            with self.subTest(backend_url=backend_url):
                recovery = RelaySessionRecovery(bot=bot, backend_url=backend_url)
                with self.assertRaisesRegex(
                    RelaySessionPreconditionError,
                    "(requires task_id|http/https origin)",
                ):
                    await recovery.resume(node)

        self.assertEqual(bot.calls, [])

    async def test_missing_session_is_a_precondition_error(self):
        recovery = RelaySessionRecovery(bot=_FakeOpenApiBot(), backend_url="http://localhost:8888")
        with self.assertRaisesRegex(RelaySessionPreconditionError, "no existing session_id"):
            await recovery.resume(_Node(assignee="bot1"))

    async def test_placeholder_assignee_is_a_precondition_error(self):
        recovery = RelaySessionRecovery(bot=_FakeOpenApiBot(), backend_url="http://localhost:8888")
        with self.assertRaisesRegex(RelaySessionPreconditionError, "no valid assignee"):
            await recovery.resume(
                _Node(assignee="NOT_DECIDED", session_id="engine-session")
            )

    async def test_group_without_session_is_a_precondition_error(self):
        recovery = RelaySessionRecovery(
            bot=object(), bcs=_FakeBcs(), bot_tokens=_FakeTokens(),
            backend_url="http://localhost:8888",
        )
        with self.assertRaisesRegex(
            RelaySessionPreconditionError, "group node has no existing session_id"
        ):
            await recovery.resume(_Node(assignee="g1", group_id="g1"))


class RuntimeProbeMessageCursorTest(unittest.IsolatedAsyncioTestCase):
    async def test_latest_message_is_selected_from_newest_first_payload(self):
        bot = _FakeOpenApiBot()
        first = _last_message_cursor(bot.messages)
        second = _last_message_cursor(list(reversed(bot.messages)))
        self.assertEqual(first, second)

    async def test_new_timestamp_progresses_even_if_messages_are_newest_first(self):
        bot = _FakeOpenApiBot()
        first = _last_message_cursor(bot.messages)

        bot.messages = [
            {
                "id": "newest",
                "created_at": "2026-10-20T18:20:00Z",
                "content": "continued",
            },
            {
                "id": "old",
                "created_at": "2026-10-20T18:02:42Z",
                "content": "old",
            },
        ]
        second = _last_message_cursor(bot.messages)
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()


def test_resume_instruction_uses_minimal_same_session_identity():
    prompt = relay_harness_resume_prompt(
        task_id="t1",
        node_id="n1",
        relay_token="relay-token",
        backend_url="http://localhost:8888",
    )
    assert "同会话恢复" in prompt
    assert "[harness-resume]" in prompt
    assert "task_id=t1" in prompt
    assert "node_id=n1" in prompt
    assert "relay_token=relay-token" in prompt
    assert "backend_url=http://localhost:8888" in prompt
    assert "accepted_execution_patch" in prompt
    assert "accepted_plan_report" in prompt
    assert "不要重放结果未知" in prompt
    assert "[task-execute]" not in prompt
    assert "relay-execution-ledger" not in prompt
    assert "S1" not in prompt
    assert "账本" not in prompt


class GroupDeliveryRejectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_undelivered_resume_is_not_success(self):
        from agentclaw.community.core.task.task_harness.relay_session_recovery import RelaySessionRecoveryError

        class Undelivered(_FakeBcs):
            async def send_session_chat(self, *args, **kwargs):
                return {"delivered": False, "session_id": "s1"}

        recovery = RelaySessionRecovery(
            bcs=Undelivered(), bot_tokens=_FakeTokens(), backend_url="http://localhost:8888"
        )
        with self.assertRaises(RelaySessionRecoveryError):
            await recovery.resume(_Node(group_id="g1", session_id="s1"))
