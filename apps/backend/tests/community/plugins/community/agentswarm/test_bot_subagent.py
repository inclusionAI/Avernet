"""Tests for the AvernetSubagent plugin (bot-platform-backed subagent, D24).

Covers: create/poll/lifecycle against an in-file BotPlatform fake
(no network, no sockets — the seam is in-process), manifest/idempotency
key shape, terminal-failure handling, chat output parsing, teardown
guarantees, and poll-deadline expiry. Factory dispatch
(no platform -> fail clear; platform present -> AvernetSubagent) is pinned
in test_coverage_gaps.

Conventions follow test_orchestrator.py: sync test defs driving async code
through asyncio.run, hand-written fakes (no MagicMock).
"""
from __future__ import annotations

import asyncio
import threading
import time

import pytest

from agentclaw.community.core.agentswarm.domain import models as dm
from agentclaw.community.core.agentswarm.domain.models import (
    AgentId, AgentSpec, EpochMillis, NonRetryableProvisioningError,
    ProviderKind, RequestMetadata, Run, RunId, RunStatus, TaskEnvelope,
    TenantId,
)
from agentclaw.community.plugins.community.agentswarm.bot_subagent import (
    AvernetSubagent, EvalExhausted, EvalTimedOut,
)


def _now_ms():
    return int(time.time() * 1000)


_AGENT_ID = dm.AgentId("agent-1")


def _mk_run(run_id="run-42") -> Run:
    return Run(
        run_id=RunId(run_id),
        tenant=TenantId("tenant-a"),
        goal="goal",
        agent_catalog=(),
        provider=ProviderKind("avernet"),
        request_metadata=RequestMetadata(),
        status=RunStatus.RUNNING,
        started_at=EpochMillis(_now_ms()),
    )


def _mk_spec(name="scout") -> AgentSpec:
    return AgentSpec(name=name, role="worker")


def _mk_envelope(objective="survey the logs", boundaries="stay read-only"):
    return TaskEnvelope(
        name="scout", objective=objective, output_schema={},
        boundaries=boundaries, parent_goal="root goal",
    )


class FakePlatform:
    """Hand-fake BotPlatform: scripted statuses (last one holds),
    one-shot failures, every call recorded. Signatures carry the seam's
    optional widening (owner_id/session_key/cancel_event) exactly as the
    real platform reads them."""

    def __init__(self, statuses=None, chat_reply='{"result": 42}',
                 fail_create=False, fail_chat=False, fail_delete=False,
                 bot_id="bot-42"):
        self.statuses = list(statuses or ["READY"])
        self.chat_reply = chat_reply
        self.fail_create = fail_create
        self.fail_chat = fail_chat
        self.fail_delete = fail_delete
        self.bot_id = bot_id
        self.created: list[tuple] = []
        self.status_queries: list[str] = []
        self.chats: list[tuple[str, str]] = []
        self.session_keys: list[str | None] = []
        self.cancel_events: list[threading.Event | None] = []
        self.continues: list[bool] = []
        self.timeouts: list[float | None] = []
        self.deletes: list[str] = []

    def create_bot(self, *, spec, idempotency_key, owner_id=""):
        if self.fail_create:
            raise RuntimeError("platform refused")
        self.created.append((spec, idempotency_key))
        return self.bot_id

    def bot_status(self, bot_id, owner_id=""):
        self.status_queries.append(bot_id)
        if len(self.statuses) > 1:
            return self.statuses.pop(0)
        return self.statuses[0]

    def chat(self, bot_id, message, owner_id="", session_key=None,
             cancel_event=None, timeout_seconds=None, tenant="",
             continue_session=False, model=None):
        if self.fail_chat:
            raise RuntimeError("bot unreachable")
        self.chats.append((bot_id, message))
        self.session_keys.append(session_key)
        self.cancel_events.append(cancel_event)
        self.continues.append(continue_session)
        self.timeouts.append(timeout_seconds)
        return self.chat_reply

    def delete_bot(self, bot_id, owner_id=""):
        if self.fail_delete:
            raise RuntimeError("platform gone")
        self.deletes.append(bot_id)
        return True


class TestLifecycle:

    def test_setup_creates_bot_and_polls_to_ready(self):
        async def main():
            gw = FakePlatform(statuses=["PROVISIONING", "PROVISIONING", "READY"])
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            await sub.setup()

            assert sub._bot_id == "bot-42"
            assert len(gw.created) == 1
            spec, idem = gw.created[0]
            assert spec.name == "scout"
            assert spec.description == "worker"
            assert spec.instructions == ""
            assert spec.model is None
            assert idem == "run-42:agent-1:1"
            assert gw.status_queries == ["bot-42", "bot-42", "bot-42"]

        asyncio.run(main())

    def test_setup_uses_spec_instructions_when_given(self):
        async def main():
            gw = FakePlatform()
            spec = AgentSpec(name="clerk", role="worker",
                                instructions="File the reports weekly.")
            sub = AvernetSubagent(spec, _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            spec, _ = gw.created[0]
            assert spec.instructions == "File the reports weekly."

        asyncio.run(main())

    def test_setup_create_failure_propagates_without_bot_id(self):
        async def main():
            gw = FakePlatform(fail_create=True)
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            with pytest.raises(RuntimeError, match="platform refused"):
                await sub.setup()
            assert sub._bot_id is None

        asyncio.run(main())

    def test_full_persona_crosses_the_seam(self):
        async def main():
            gw = FakePlatform()
            spec = AgentSpec(name="clerk", role="filing clerk",
                             instructions="File weekly.",
                             model="clerk-7b", metadata={"tier": "1"})
            sub = AvernetSubagent(spec, _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            create_spec, idem = gw.created[0]
            assert create_spec.name == "clerk"
            assert create_spec.description == "filing clerk"
            assert create_spec.instructions == "File weekly."
            assert create_spec.model == "clerk-7b"
            assert create_spec.metadata == {"tier": "1"}
            assert idem == "run-42:agent-1:1"

        asyncio.run(main())

    def test_config_manifest_crosses_the_seam_verbatim(self):
        # The catalog spec's manifest document is the ONE per-agent
        # parameter for rich bot scenes; the subagent must carry it into
        # BotCreateSpec untouched (the host adapter, not the subagent,
        # decides what a blank document means).
        async def main():
            gw = FakePlatform()
            document = (
                "schema_version: 1\nmanifest:\n  identity:\n"
                "    - type: SOUL.md\n      content: 'be meticulous'\n"
                "  skills: []\nscript:\n  body: 'echo provisioned'\n"
            )
            spec = AgentSpec(name="clerk", role="filing clerk",
                             config_manifest=document)
            sub = AvernetSubagent(spec, _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            create_spec, _ = gw.created[0]
            assert create_spec.config_manifest == document

        asyncio.run(main())

    def test_blank_config_manifest_crosses_as_blank(self):
        async def main():
            gw = FakePlatform()
            spec = AgentSpec(name="clerk", role="worker")
            sub = AvernetSubagent(spec, _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            create_spec, _ = gw.created[0]
            assert create_spec.config_manifest == ""

        asyncio.run(main())

    def test_empty_bot_id_fails_fast_without_polling(self):
        async def main():
            gw = FakePlatform(statuses=["PROVISIONING"], bot_id="")
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            with pytest.raises(RuntimeError, match="invalid bot_id"):
                await sub.setup()
            assert gw.status_queries == []   # never polled a None id

        asyncio.run(main())

    def test_blank_bot_id_fails_fast_without_polling(self):
        async def main():
            gw = FakePlatform(bot_id="   ")
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            with pytest.raises(RuntimeError, match="invalid bot_id"):
                await sub.setup()
            assert gw.status_queries == []

        asyncio.run(main())

    def test_same_name_agents_get_distinct_identities(self):
        # The key is the spawn's agent identity, not the persona name: two
        # spawns of one catalog persona provision two bots, and one's
        # teardown cannot delete the other's.
        async def main():
            gw = FakePlatform()
            spec = _mk_spec(name="scout")
            first = AvernetSubagent(
                spec, _mk_run(), gw, agent_id=dm.AgentId("agent-one"))
            second = AvernetSubagent(
                spec, _mk_run(), gw, agent_id=dm.AgentId("agent-two"))
            await first.setup()
            await second.setup()
            idems = [idem for _, idem in gw.created]
            assert idems == ["run-42:agent-one:1", "run-42:agent-two:1"]

        asyncio.run(main())

    def test_same_agent_identity_rebinds_across_teardown(self):
        async def main():
            gw = FakePlatform()
            spec = _mk_spec()
            first = AvernetSubagent(
                spec, _mk_run(), gw, agent_id=dm.AgentId("agent-1"))
            await first.setup()
            first_idem = gw.created[0][1]
            await first.teardown()
            second = AvernetSubagent(
                spec, _mk_run(), gw, agent_id=dm.AgentId("agent-1"))
            await second.setup()
            assert gw.created[1][1] == first_idem

        asyncio.run(main())

    def test_retried_setup_rebinds_the_same_persona(self):
        async def main():
            gw = FakePlatform()
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            await sub.teardown()
            await sub.setup()
            assert [idem for _, idem in gw.created] == [
                "run-42:agent-1:1", "run-42:agent-1:1"]

        asyncio.run(main())

    def test_setup_terminal_failure_state_raises(self):
        async def main():
            gw = FakePlatform(statuses=["AUTHORIZATION_REJECTED"])
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            with pytest.raises(RuntimeError, match="creation failed.*AUTHORIZATION_REJECTED"):
                await sub.setup()

        asyncio.run(main())

    def test_poll_deadline_expires_to_non_retryable(self):
        async def main():
            gw = FakePlatform(statuses=["PROVISIONING"])
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            sub._bot_id = "bot-42"
            with pytest.raises(NonRetryableProvisioningError):
                await sub._poll_ready("bot-42", timeout=0.0, interval=0.01)
            assert gw.status_queries == []

        asyncio.run(main())


class TestPerAttemptIdentity:
    """D-J: attempt enters the persona idempotency key and the exposed
    executor surfaces — a same-slice retry mints a fresh identity, a
    cross-slice replay re-derives the crashed slice's (adopt input)."""

    def _sub(self, platform, attempt=1, agent_id="agent-1", spec=None):
        return AvernetSubagent(spec or _mk_spec(), _mk_run(), platform,
                               dm.AgentId(agent_id), attempt=attempt)

    def test_attempt_two_mints_a_distinct_identity(self):
        async def main():
            platform = FakePlatform()
            first = self._sub(platform, attempt=1)
            retry = self._sub(platform, attempt=2)
            await first.setup()
            await retry.setup()
            return platform

        platform = asyncio.run(main())
        keys = [key for _, key in platform.created]
        assert keys == ["run-42:agent-1:1", "run-42:agent-1:2"]
        assert keys[0] != keys[1]

    def test_same_attempt_replay_rederives_the_adopt_identity(self):
        async def main():
            platform = FakePlatform()
            first = self._sub(platform, attempt=2)
            replay = self._sub(platform, attempt=2)
            await first.setup()
            await first.teardown()
            await replay.setup()
            return platform

        platform = asyncio.run(main())
        keys = [key for _, key in platform.created]
        assert keys == ["run-42:agent-1:2", "run-42:agent-1:2"]

    def test_executor_surfaces_exposed_only_after_setup(self):
        async def main():
            platform = FakePlatform(bot_id="ac_alive234567890ab")
            sub = self._sub(platform, attempt=1)
            pre_id, pre_name = sub.executor_id, sub.executor_name
            await sub.setup()
            return sub, pre_id, pre_name

        sub, pre_id, pre_name = asyncio.run(main())
        assert pre_id == ""
        assert pre_name == "scout"
        assert sub.executor_id == "ac_alive234567890ab"
        from agentclaw.community.core.agentswarm.domain.models import (
            spawn_digest,
        )
        assert sub.executor_name == (
            f"scout_{spawn_digest('run-42', 'agent-1', 1, 12)}")


class TestRunTask:

    def test_run_task_parses_json_reply(self):
        async def main():
            gw = FakePlatform(chat_reply='{"result": 42}')
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            result = await sub.run_task(_mk_envelope())
            assert result.output == {"result": 42}
            bot_id, message = gw.chats[0]
            assert bot_id == "bot-42"
            assert "survey the logs" in message
            assert "stay read-only" in message

        asyncio.run(main())

    def test_run_task_wraps_non_json_reply_as_text(self):
        async def main():
            gw = FakePlatform(chat_reply="plain-text-not-json")
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            result = await sub.run_task(_mk_envelope())
            assert result.output == {"text": "plain-text-not-json"}

        asyncio.run(main())

    def test_run_task_requires_setup(self):
        async def main():
            sub = AvernetSubagent(_mk_spec(), _mk_run(), FakePlatform(), _AGENT_ID)
            with pytest.raises(RuntimeError, match="setup not completed"):
                await sub.run_task(_mk_envelope())

        asyncio.run(main())

    def test_run_task_chat_failure_counts_exhausted_and_raises(self):
        async def main():
            gw = FakePlatform(fail_chat=True)
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            with pytest.raises(RuntimeError, match="bot unreachable"):
                await sub.run_task(_mk_envelope())
            assert sub._bot_id is not None

        asyncio.run(main())

    def test_a_first_leg_never_continues_a_prior_conversation(self):
        # The history-isolation invariant: a first leg must not inherit
        # anything. It now names its conversation so a retry can address the
        # same one, but it asks for a FRESH start.
        async def main():
            gw = FakePlatform()
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            await sub.run_task(_mk_envelope())
            assert gw.continues == [False]
            assert gw.session_keys[0]
            assert gw.cancel_events[0] is not None

        asyncio.run(main())

    def test_a_replayed_attempt_never_continues_a_prior_conversation(self):
        # Freshness is per construction: every attempt of every construction
        # starts FRESH, so a respawn cannot inherit an orphaned turn's history.
        async def main():
            gw = FakePlatform()
            for _ in range(3):
                sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
                await sub.setup()
                sub._bot_id = "bot-42"
                await sub.run_task(_mk_envelope())
            assert gw.continues == [False, False, False]

        asyncio.run(main())


class TestTeardown:

    def test_teardown_deletes_bot_and_clears_id(self):
        async def main():
            gw = FakePlatform()
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            await sub.teardown()
            assert gw.deletes == ["bot-42"]
            assert sub._bot_id is None
            await sub.teardown()
            assert len(gw.deletes) == 1

        asyncio.run(main())

    def test_teardown_swallows_delete_failure(self):
        async def main():
            gw = FakePlatform(fail_delete=True)
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            sub._bot_id = "bot-1"
            await sub.teardown()
            assert sub._bot_id is None

        asyncio.run(main())

    def test_halt_alias_delegates_to_teardown(self):
        async def main():
            gw = FakePlatform()
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            await sub.halt()
            assert gw.deletes == ["bot-42"]
            assert sub._bot_id is None

        asyncio.run(main())


class TestChatOffloadsLongCalls:

    def test_event_loop_keeps_running_while_chat_waits(self):
        # The seam is sync; a chat is an engine round trip in seconds. This
        # pins the asyncio.to_thread offload: while chat sleeps in its
        # thread, a coroutine on the SAME loop keeps ticking — the lease
        # heartbeat lives there, and stalling it was the spurious-reclaim
        # bug (#4).
        import time as _time

        class _SlowChatPlatform(FakePlatform):
            def chat(self, bot_id, message, owner_id="", session_key=None,
                     cancel_event=None, timeout_seconds=None, tenant="",
                     continue_session=False):
                _time.sleep(0.15)
                return '{"result": "done"}'

        async def main():
            gw = _SlowChatPlatform()
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            ticks = 0

            async def _ticker():
                nonlocal ticks
                for _ in range(100):
                    await asyncio.sleep(0.01)
                    ticks += 1

            ticker = asyncio.create_task(_ticker())
            result = await sub.run_task(_mk_envelope())
            await ticker
            return result, ticks

        result, ticks = asyncio.run(main())
        assert result.output == {"result": "done"}
        assert ticks > 1, "the loop was starved by a blocking chat"


class FakeLlm:
    """A scripted judge: returns each reply in turn, recording the requests."""

    def __init__(self, *replies: str):
        self.replies = list(replies)
        self.requests: list = []

    async def complete(self, request):
        self.requests.append(request)
        text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        return dm.CompletionResponse(
            text=text,
            model=dm.ModelId("judge-model"),
            token_usage=dm.TokenUsage(),
            finish_reason=dm.FinishReason.STOP,
        )


class TestEvaluation:
    """The judge grades an answer before it is accepted."""

    def test_a_usable_verdict_ends_the_turn_after_one_chat(self):
        async def main():
            gw = FakePlatform(chat_reply='{"result": "done"}')
            judge = FakeLlm('{"usable": true}')
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID,
                                  llm=judge)
            await sub.setup()
            result = await sub.run_task(_mk_envelope())

            assert result.output == {"result": "done"}
            # One chat, one verdict, no retry.
            assert len(gw.chats) == 1
            assert len(judge.requests) == 1
            assert judge.requests[0].kind is dm.LlmCallKind.EVAL

        asyncio.run(main())

    def test_the_judge_sees_only_the_objective_and_the_answer(self):
        # Never the conversation: the judge grades the deliverable, and a
        # transcript would let a plausible narrative outrank the real output.
        async def main():
            gw = FakePlatform(chat_reply='{"result": "done"}')
            judge = FakeLlm('{"usable": true}')
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID,
                                  llm=judge)
            await sub.setup()
            await sub.run_task(_mk_envelope(objective="survey the logs"))

            prompt = judge.requests[0].user_prompt
            assert "survey the logs" in prompt
            assert '{"result": "done"}' in prompt
            # The boundaries and parent goal are not part of the verdict.
            assert "stay read-only" not in prompt
            assert "root goal" not in prompt

        asyncio.run(main())

    def test_an_unparseable_verdict_accepts_the_answer(self):
        # A broken judge is a judge fault; discarding good work over it would
        # let a flaky dependency fail every bot turn.
        async def main():
            gw = FakePlatform(chat_reply='{"result": "done"}')
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID,
                                  llm=FakeLlm("not json at all"))
            await sub.setup()
            result = await sub.run_task(_mk_envelope())

            assert result.output == {"result": "done"}
            assert len(gw.chats) == 1

        asyncio.run(main())

    def test_without_a_judge_the_answer_is_accepted(self):
        # The eval is optional: a composition with no LLM must still run.
        async def main():
            gw = FakePlatform(chat_reply='{"result": "done"}')
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID)
            await sub.setup()
            result = await sub.run_task(_mk_envelope())

            assert result.output == {"result": "done"}
            assert len(gw.chats) == 1

        asyncio.run(main())


def _mk_run_with(options) -> Run:
    return Run(
        run_id=RunId("run-42"), tenant=TenantId("tenant-a"), goal="goal",
        agent_catalog=(), provider=ProviderKind("avernet"),
        request_metadata=RequestMetadata(), status=RunStatus.RUNNING,
        started_at=EpochMillis(_now_ms()), run_options=options,
    )


class TestAnEmptyAnswerSkipsTheJudge:
    """Nothing came back, so there is nothing to grade — retry it directly.

    Measured: a worker ended FAILED `EvalExhausted` whose reason was a
    judge-worded "the answer is empty" — one model call spent to establish
    that no work had been done.
    """

    def _scripted(self, replies, *, verdicts=('{"usable": true}',), retries=5):
        class _Sequence(FakePlatform):
            def chat(self, *args, **kwargs):
                super().chat(*args, **kwargs)
                return (self.replies.pop(0) if len(self.replies) > 1
                        else self.replies[0])

        gw = _Sequence(chat_reply=replies[0])
        gw.replies = list(replies)
        judge = FakeLlm(*verdicts)
        opts = dm.RunOptions(answer_judge_max_retries=retries)
        sub = AvernetSubagent(_mk_spec(), _mk_run_with(opts), gw, _AGENT_ID,
                              llm=judge)
        return gw, judge, sub

    def test_an_empty_answer_is_re_prompted_without_a_verdict(self):
        async def main():
            gw, judge, sub = self._scripted(["", '{"result": "answered"}'])
            await sub.setup()
            result = await sub.run_task(_mk_envelope())

            assert result.output == {"result": "answered"}
            assert len(gw.chats) == 2
            # The empty answer cost no model call to reject: exactly one
            # verdict, and it graded the retry.
            assert len(judge.requests) == 1
            assert '{"result": "answered"}' in judge.requests[0].user_prompt
            # ...and the retry opens a fresh conversation rather than continuing
            # the one that returned nothing: on the simulator every
            # continuation leg after an empty final came back empty (8 of 8),
            # while a fresh conversation answered the same item in 36 s.
            assert gw.continues == [False, False]
            assert gw.session_keys[0] == gw.session_keys[1]
            assert "empty" in gw.chats[1][1]

        asyncio.run(main())

    def test_whitespace_only_counts_as_empty(self):
        async def main():
            gw, judge, sub = self._scripted(["  \n\t ", '{"result": "ok"}'])
            await sub.setup()
            result = await sub.run_task(_mk_envelope())

            assert result.output == {"result": "ok"}
            assert len(judge.requests) == 1

        asyncio.run(main())

    def test_every_empty_retry_resets_but_a_rejected_answer_continues(self):
        async def main():
            gw, _, sub = self._scripted(
                ["", "", '{"result": "nearly"}'],
                verdicts=('{"usable": false, "reason": "no program"}',
                          '{"usable": true}'))
            await sub.setup()
            result = await sub.run_task(_mk_envelope())

            # Two empty legs each open a fresh conversation; the third leg
            # comes back with something to grade, and its retry continues.
            assert gw.continues == [False, False, False, True]
            assert result.output == {"result": "nearly"}

        asyncio.run(main())

    def test_the_retry_cap_still_bounds_it(self):
        async def main():
            gw, judge, sub = self._scripted([""], retries=1)
            await sub.setup()
            with pytest.raises(EvalExhausted) as exc:
                await sub.run_task(_mk_envelope())

            # One retry, then the terminal failure — and no judge call.
            assert len(gw.chats) == 2
            assert judge.requests == []
            assert "empty" in str(exc.value)

        asyncio.run(main())

    def test_a_judge_disabled_run_still_accepts_the_first_answer(self):
        # The documented no-gate contract: one leg, whatever came back. An
        # empty answer is not retried here because the operator asked for no
        # gate at all, not because emptiness passed a check.
        async def main():
            gw = FakePlatform(chat_reply="")
            judge = FakeLlm('{"usable": false, "reason": "empty"}')
            opts = dm.RunOptions(answer_judge_enabled=False)
            sub = AvernetSubagent(_mk_spec(), _mk_run_with(opts), gw,
                                  _AGENT_ID, llm=judge)
            await sub.setup()
            result = await sub.run_task(_mk_envelope())

            assert result.output == {"text": ""}
            assert len(gw.chats) == 1
            assert judge.requests == []

        asyncio.run(main())


class TestRetryLoop:
    """An unusable answer is re-prompted to the same Bot, bounded."""

    def _retrying(self, verdicts, retries=5, reply='{"result": "revised"}'):
        gw = FakePlatform(chat_reply=reply)
        judge = FakeLlm(*verdicts)
        opts = dm.RunOptions(answer_judge_max_retries=retries)
        sub = AvernetSubagent(_mk_spec(), _mk_run_with(opts), gw, _AGENT_ID,
                              llm=judge)
        return gw, judge, sub

    def test_a_rejected_answer_is_re_prompted_to_the_same_bot(self):
        async def main():
            gw, _, sub = self._retrying(
                ['{"usable": false, "reason": "no citations"}',
                 '{"usable": true}'])
            await sub.setup()
            result = await sub.run_task(_mk_envelope())

            # Two legs, one Bot: the retry never provisions another.
            assert len(gw.created) == 1
            assert len(gw.chats) == 2
            assert gw.chats[0][0] == gw.chats[1][0] == "bot-42"
            assert result.output == {"result": "revised"}

        asyncio.run(main())

    def test_the_retry_continues_the_conversation_and_carries_the_reason(self):
        async def main():
            gw, _, sub = self._retrying(
                ['{"usable": false, "reason": "no citations"}',
                 '{"usable": true}'])
            await sub.setup()
            await sub.run_task(_mk_envelope())

            # First leg starts fresh, retry continues the same conversation.
            assert gw.continues == [False, True]
            assert gw.session_keys[0] == gw.session_keys[1]
            # The reason reaches the Bot, and the message reads as a revision.
            second = gw.chats[1][1]
            assert "no citations" in second
            assert "Revise" in second

        asyncio.run(main())

    def test_the_retry_cap_stops_the_loop(self):
        async def main():
            gw, judge, sub = self._retrying(
                ['{"usable": false, "reason": "bad"}'], retries=1)
            await sub.setup()
            with pytest.raises(EvalExhausted) as exc:
                await sub.run_task(_mk_envelope())

            # cap 1 => exactly one retry, then failure.
            assert len(gw.chats) == 2
            assert len(judge.requests) == 2
            assert "no retry remained" in str(exc.value)

        asyncio.run(main())

    def test_a_zero_cap_never_retries(self):
        async def main():
            gw, judge, sub = self._retrying(
                ['{"usable": false, "reason": "bad"}'], retries=0)
            await sub.setup()
            with pytest.raises(EvalExhausted):
                await sub.run_task(_mk_envelope())
            assert len(gw.chats) == 1
            assert len(judge.requests) == 1

        asyncio.run(main())

    def test_a_retry_uses_the_shorter_retry_deadline(self):
        async def main():
            gw, _, sub = self._retrying(
                ['{"usable": false, "reason": "bad"}',
                 '{"usable": true}'])
            await sub.setup()
            await sub.run_task(_mk_envelope())
            # The retry leg gets its own (shorter) budget, not a first
            # attempt's.
            assert gw.timeouts[0] != gw.timeouts[1]
            assert gw.timeouts[1] == 600.0

        asyncio.run(main())

    def test_the_deadline_stops_the_loop_without_more_messages(self):
        async def main():
            gw, _, sub = self._retrying(
                ['{"usable": false, "reason": "bad"}'], retries=5)
            await sub.setup()
            # An attempt budget of zero is already spent by the time the first
            # verdict comes back, so the retry must not be sent.
            opts = dm.RunOptions(
                answer_judge_max_retries=5, per_attempt_timeout_seconds=0.0)
            sub = AvernetSubagent(_mk_spec(), _mk_run_with(opts), gw,
                                  _AGENT_ID, llm=FakeLlm(
                                      '{"usable": false, "reason": "bad"}'))
            await sub.setup()
            with pytest.raises(EvalTimedOut) as exc:
                await sub.run_task(_mk_envelope())

            assert len(gw.chats) == 1
            assert "deadline" in str(exc.value)

        asyncio.run(main())


class TestRetryAccounting:
    """A retry is a message, not an agent or a decision."""

    def test_retries_add_no_agent_and_no_decision(self):
        # turn_count is the number of DECISION messages and
        # total_agents_spawned is the number of agent rows — both are durable
        # counts (runtime/store/impl.py). The loop touches neither, so several
        # retries cannot exhaust either budget; asserting it here keeps that
        # structural guarantee from being quietly broken by a future refactor
        # that journals a retry as its own spawn.
        async def main():
            gw = FakePlatform(chat_reply='{"result": "done"}')
            judge = FakeLlm('{"usable": false, "reason": "bad"}',
                            '{"usable": false, "reason": "bad"}',
                            '{"usable": true}')
            opts = dm.RunOptions(answer_judge_max_retries=5)
            sub = AvernetSubagent(_mk_spec(), _mk_run_with(opts), gw,
                                  _AGENT_ID, llm=judge)
            await sub.setup()
            await sub.run_task(_mk_envelope())

            # Three legs ran (initial + two retries) against one persona.
            assert len(gw.chats) == 3
            assert len(gw.created) == 1
            # Nothing the budget counters are built from was added: the
            # subagent holds no repository at all, so a retry cannot write an
            # agent row or a decision message the way a spawn would.
            assert not hasattr(sub, "_agent_repo")
            assert not hasattr(sub, "_message_repo")

        asyncio.run(main())


class TestEvalFailureIsTerminal:
    """An exhausted loop must not be retried as a fresh attempt."""

    def test_the_failure_is_marked_terminal_for_the_pool(self):
        # The pool retries ordinary exceptions up to max_attempts; a new
        # attempt here would re-provision the Bot and ask the same judge about
        # the same work.
        assert EvalExhausted.terminal is True
        assert EvalTimedOut.terminal is True
        from agentclaw.community.core.agentswarm.runtime.pool.impl import (
            SubagentRuntime,
        )
        assert SubagentRuntime._is_non_retryable(EvalExhausted("bad")) is True
        assert SubagentRuntime._is_non_retryable(EvalTimedOut("bad")) is True
        # An ordinary failure keeps the pool's retry behavior.
        assert SubagentRuntime._is_non_retryable(
            RuntimeError("transient")) is False

    def test_the_reason_reaches_the_recorded_error(self):
        # The agent row's last_error is what the run detail shows, so the
        # judge's reason must survive into it — that is what makes an
        # exhausted loop distinguishable from a crash.
        err = EvalExhausted("no citations")
        assert "no citations" in str(err)
        assert "no retry remained" in str(err)


class TestJudgeModel:
    """The judge runs on the run's orchestrator model, not the agent's."""

    def _judged(self, *, spec_model, run_model):
        gw = FakePlatform(chat_reply='{"result": "done"}')
        judge = FakeLlm('{"usable": true}')
        opts = dm.RunOptions(model_name=run_model)
        spec = AgentSpec(name="scout", role="worker", model=spec_model)
        sub = AvernetSubagent(spec, _mk_run_with(opts), gw, _AGENT_ID,
                              llm=judge)
        return gw, judge, sub

    def test_the_judge_uses_the_run_model_not_the_agent_model(self):
        # Grading an agent with that agent's own model would let a weak
        # agent's judge be as weak as the work it grades.
        async def main():
            gw, judge, sub = self._judged(
                spec_model="agent-cheap", run_model="orchestrator-strong")
            await sub.setup()
            await sub.run_task(_mk_envelope())

            assert judge.requests[0].model == "orchestrator-strong"
            # The agent's own model is unchanged for its actual work.
            assert sub._resolved_model() == "agent-cheap"

        asyncio.run(main())

    def test_the_agent_model_alone_does_not_reach_the_judge(self):
        async def main():
            gw, judge, sub = self._judged(
                spec_model="agent-cheap", run_model=None)
            await sub.setup()
            await sub.run_task(_mk_envelope())

            # No run model means "provider default", never the agent's.
            assert judge.requests[0].model is None

        asyncio.run(main())


class TestTheRetryPromptIsSelfContained:
    """A retry must work even on a channel that resets the conversation."""

    def test_it_carries_the_objective_the_rejected_answer_and_the_reason(self):
        # The engine channel resets before a leg unless it is told to
        # continue; a verdict-only prompt would ask the Bot to revise work it
        # can no longer see.
        prompt = AvernetSubagent._retry_prompt(
            "survey the logs", '{"result": "done"}', "no citations")
        assert "survey the logs" in prompt
        assert '{"result": "done"}' in prompt
        assert "no citations" in prompt
        assert "Revise" in prompt

    def test_it_still_reads_as_a_revision(self):
        # On a channel that does continue, it must not read as a fresh task.
        prompt = AvernetSubagent._retry_prompt("goal", "answer", "reason")
        assert "was not accepted" in prompt

    def test_a_missing_reason_still_produces_a_prompt(self):
        prompt = AvernetSubagent._retry_prompt("goal", "answer", "")
        assert "goal" in prompt and "answer" in prompt
        assert "did not meet the objective" in prompt


class TestJudgeFailuresAreFailOpen:
    """A broken judge must never discard work it could not grade."""

    def test_an_unparsed_reply_is_treated_as_usable(self):
        # Every malformed shape must fall back to "accept", or a flaky judge
        # silently fails turns whose answers may be perfectly good.
        from agentclaw.community.plugins.community.agentswarm.bot_subagent import (
            _parse_verdict,
        )
        for malformed in ("", "not json", "[]", "null", '{"usable": "yes"}',
                          '{"usable": 1}', "{}"):
            assert _parse_verdict(malformed).usable is True, malformed

    def test_a_fenced_or_wrapped_verdict_is_still_read(self):
        # The provider sends no response_format, so a model may fence its
        # JSON or wrap it in a sentence. A bare json.loads read those as
        # unparseable and ACCEPTED an answer the judge had rejected.
        from agentclaw.community.plugins.community.agentswarm.bot_subagent import (
            _parse_verdict,
        )
        rejected = '{"usable": false, "reason": "no citations"}'
        for wrapped in (
            f"```json\n{rejected}\n```",
            f"```\n{rejected}\n```",
            f"Here is my verdict: {rejected}",
            f"Verdict:\n{rejected}\nDone.",
        ):
            v = _parse_verdict(wrapped)
            assert v.usable is False, wrapped
            assert v.reason == "no citations", wrapped

    def test_a_reason_containing_braces_does_not_break_the_scan(self):
        from agentclaw.community.plugins.community.agentswarm.bot_subagent import (
            _parse_verdict,
        )
        noisy = 'prefix {"usable": false, "reason": "use {x} not }"} suffix'
        v = _parse_verdict(noisy)
        assert v.usable is False
        assert v.reason == "use {x} not }"

    def test_the_verdict_is_logged(self, caplog):
        import logging as _logging

        async def main():
            gw = FakePlatform(chat_reply='{"result": "done"}')
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID,
                                  llm=FakeLlm('{"usable": true}'))
            await sub.setup()
            with caplog.at_level(_logging.INFO, logger="agentswarm"):
                await sub.run_task(_mk_envelope())

        asyncio.run(main())
        line = [r for r in caplog.records if "[agentswarm][eval]" in r.getMessage()]
        assert line, "no eval verdict was logged"
        assert "usable=True" in line[0].getMessage()

    def test_a_judge_that_raises_accepts_the_answer(self):
        class _Boom:
            async def complete(self, request):
                raise RuntimeError("judge unavailable")

        async def main():
            gw = FakePlatform(chat_reply='{"result": "done"}')
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID,
                                  llm=_Boom())
            await sub.setup()
            result = await sub.run_task(_mk_envelope())
            assert result.output == {"result": "done"}
            assert len(gw.chats) == 1

        asyncio.run(main())

    def test_no_judge_bound_accepts_without_calling_one(self):
        async def main():
            gw = FakePlatform(chat_reply='{"result": "done"}')
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID,
                                  llm=None)
            verdict = await sub._evaluate("goal", "answer")
            assert verdict.usable is True
            assert verdict.reason == ""

        asyncio.run(main())

    def test_the_retry_deadline_falls_back_without_run_options(self):
        # A run built without options must still resolve a retry budget from
        # the deployment rather than crashing on the None.
        sub = AvernetSubagent(_mk_spec(), _mk_run(), FakePlatform(),
                              _AGENT_ID)
        assert sub._resolved_answer_judge_retry_timeout() == 600.0
        assert sub._resolved_answer_judge_max_retries() == 5

    def test_a_narrowed_chat_deadline_narrows_the_retry_deadline(self):
        # The worker leg and the revision leg are the SAME attempt, so a run
        # that asks for a 300 s chat deadline must not get a 600 s revision
        # leg behind it. Measured: worker_03 ended FAILED after 767 s on
        # "did not finish within 600s" while the body set 300.
        opts = dm.RunOptions(bot_chat_timeout_seconds=300)
        sub = AvernetSubagent(_mk_spec(), _mk_run_with(opts), FakePlatform(),
                              _AGENT_ID)
        assert sub._resolved_chat_timeout() == 300.0
        assert sub._resolved_answer_judge_retry_timeout() == 300.0

    def test_an_explicit_smaller_retry_deadline_is_kept(self):
        opts = dm.RunOptions(
            bot_chat_timeout_seconds=300,
            answer_judge_retry_timeout_seconds=120,
        )
        sub = AvernetSubagent(_mk_spec(), _mk_run_with(opts), FakePlatform(),
                              _AGENT_ID)
        assert sub._resolved_answer_judge_retry_timeout() == 120.0

    def test_a_wider_chat_deadline_does_not_widen_the_retry_deadline(self):
        opts = dm.RunOptions(bot_chat_timeout_seconds=1800)
        sub = AvernetSubagent(_mk_spec(), _mk_run_with(opts), FakePlatform(),
                              _AGENT_ID)
        assert sub._resolved_answer_judge_retry_timeout() == 600.0


class TestTheJudgeIsOptional:
    """A run may turn the answer judge off."""

    def _run(self, *, enabled, judge_reply='{"usable": false, "reason": "bad"}'):
        gw = FakePlatform(chat_reply='{"result": "done"}')
        judge = FakeLlm(judge_reply)
        opts = dm.RunOptions(answer_judge_enabled=enabled)
        sub = AvernetSubagent(_mk_spec(), _mk_run_with(opts), gw, _AGENT_ID,
                              llm=judge)
        return gw, judge, sub

    def test_disabled_accepts_the_first_answer_without_calling_the_judge(self):
        async def main():
            gw, judge, sub = self._run(enabled=False)
            await sub.setup()
            result = await sub.run_task(_mk_envelope())

            assert result.output == {"result": "done"}
            # One leg, and the judge was never consulted — no extra cost, and
            # a rejecting judge cannot fail the turn.
            assert len(gw.chats) == 1
            assert judge.requests == []

        asyncio.run(main())

    def test_disabled_wins_even_with_retries_configured(self):
        # Retries are ignored, not rejected, so a caller may toggle the flag
        # without clearing the other options.
        async def main():
            gw = FakePlatform(chat_reply='{"result": "done"}')
            judge = FakeLlm('{"usable": false, "reason": "bad"}')
            opts = dm.RunOptions(answer_judge_enabled=False,
                                 answer_judge_max_retries=5)
            sub = AvernetSubagent(_mk_spec(), _mk_run_with(opts), gw,
                                  _AGENT_ID, llm=judge)
            await sub.setup()
            result = await sub.run_task(_mk_envelope())

            assert result.output == {"result": "done"}
            assert len(gw.chats) == 1
            assert judge.requests == []

        asyncio.run(main())

    def test_enabled_is_the_default(self):
        async def main():
            gw = FakePlatform(chat_reply='{"result": "done"}')
            judge = FakeLlm('{"usable": true}')
            # No options at all: the judge still runs.
            sub = AvernetSubagent(_mk_spec(), _mk_run(), gw, _AGENT_ID,
                                  llm=judge)
            await sub.setup()
            await sub.run_task(_mk_envelope())
            assert len(judge.requests) == 1

        asyncio.run(main())

    def test_the_executor_default_is_enabled(self):
        from agentclaw.community.core.agentswarm.config.settings import (
            AgentSwarmExecutorConfig,
        )
        assert AgentSwarmExecutorConfig().answer_judge_enabled is True
        # And an absent run value falls back to it.
        assert dm.RunOptions().resolved_answer_judge_enabled(True) is True

    def test_a_run_may_override_the_deployment_default(self):
        assert dm.RunOptions(
            answer_judge_enabled=False).resolved_answer_judge_enabled(True) is False

    def test_the_flag_survives_the_metadata_round_trip(self):
        class _Md:
            def __init__(self) -> None:
                self.extend: dict[str, str] = {}

        opts = dm.RunOptions(answer_judge_enabled=False)
        md = _Md()
        opts.to_metadata(md)
        assert dm.RunOptions.from_metadata(md) == opts
