"""Bot-kind subagent driven through the in-process BotPlatform.

No socket leaves this module: the composition root binds the platform's
platform adapter, the subagent talks to it directly. This replaces the
removed HTTP implementation, which dialed backend_base_url over httpx for
endpoints that do not exist on this backend's surface and 404'd in
production-shaped runs.

Async-run-and-resume: every synchronous platform leg rides a thread so the
worker loop never blocks (create/status/delete via ``asyncio.to_thread``,
each bounded by a configurable ``asyncio.wait_for`` timeout; chat via the
host's module-scoped bounded bridge + ``asyncio.futures.wrap_future``). A
cancelled chat hands its bridge worker a shared ``threading.Event`` — the
engine recv loop checks it between receive slices — so in-flight engine
rounds unwind cooperatively and the worker returns to the pool instead of
being abandoned. The chat call carries no ``session_key`` — the platform
addresses the engine-served conversation and resets it per leg (host.py's
reset-before-chat), so a re-executed turn (plain retry or post-crash
respawn) never inherits the orphaned turn's history (``resumeEnabled``/
``chat.resume`` remains the documented follow-up for mid-turn survival,
explicitly not implemented here).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import functools
import json
import threading
import time
from dataclasses import dataclass

from agentclaw.community.core.agentswarm.domain.models import (
    AgentId, AgentSpec, BotCreateSpec, BotState, CompletionRequest,
    IdempotencyKey, LlmCallKind, ModelId, Run,
    SubagentResult, TaskEnvelope, NonRetryableProvisioningError, spawn_digest,
)
from agentclaw.community.plugin_api.agentswarm.llm import LLMProvider
from agentclaw.community.plugin_api.agentswarm.bot import BotPlatform
from agentclaw.community.plugins.community.agentswarm.chat.engine_ws import (
    chat_bridge_executor,
    platform_bridge_executor,
    run_bridges,
)
from agentclaw.community.plugin_api.agentswarm.subagent import (
    ParkedAwaitingAuthorization,
)
from agentclaw.community.log import get_logger

logger = get_logger("agentswarm")


def _spawn_key(run_id: str, agent_id: str, attempt: int) -> str:
    """The host's canonical spawn key, imported call-local to avoid the cycle
    (``host`` imports this module for its chat bridge)."""
    from agentclaw.community.plugins.community.agentswarm.host import (
        spawn_idempotency_key,
    )

    return spawn_idempotency_key(run_id, agent_id, attempt)

# Terminal authorization answers: a human rejection or an elapsed authorization window is the
# authorization's own verdict — retrying would re-enter a fresh gate, so
# they fail the attempt through the non-retryable marker, unlike the
# platform-side terminal failures (CREATE_FAILED/APPLY_FAILED) which keep
# their retryable classification below.
_AUTHORIZATION_TERMINAL = frozenset({
    BotState.AUTHORIZATION_REJECTED.value,
    BotState.AUTHORIZATION_EXPIRED.value,
})

_TERMINAL_FAILURE = frozenset({
    BotState.AUTHORIZATION_REJECTED.value,
    BotState.AUTHORIZATION_EXPIRED.value,
    BotState.CREATE_FAILED.value,
    BotState.APPLY_FAILED.value,
})

def _platform_executor(run_id: str | None = None) -> concurrent.futures.ThreadPoolExecutor:
    """Pool the sync ``BotPlatform`` legs (create/status/delete) run on.

    ``asyncio.to_thread`` uses the interpreter's default executor, whose size
    is a Python-wide constant no operator can tune. Bot creation was therefore
    the real ceiling on how wide a run could go: a burst of spawns queued
    behind that constant and timed out in ``setup_timeout``, even though each
    bot is an independent pod with no shared upstream.

    Prefers the calling RUN's platform pool, so one run's burst cannot occupy
    the threads another run needs. Falls back to the pod-wide pool when the run
    has no registered bridges (embedded uses, tests).
    """
    if run_id:
        bridges = run_bridges(run_id)
        if bridges is not None:
            return bridges.platform_executor()
    return platform_bridge_executor()

# Per-leg bounds (async-run-and-resume 2.2): ``asyncio.wait_for`` over each
# offloaded call, so a wedged platform leg fails the attempt — and frees the
# loop for the slice, the lease heartbeat included — instead of hanging the
# run. The ready-poll budget (``_poll_ready(timeout=...)``) still bounds the
# whole provisioning phase.
_CREATE_CALL_TIMEOUT_SECONDS = 120.0
_STATUS_CALL_TIMEOUT_SECONDS = 30.0
_DELETE_CALL_TIMEOUT_SECONDS = 60.0


@dataclass(frozen=True)
class EvalVerdict:
    """Whether a bot agent's answer is usable, and why not when it isn't.

    ``reason`` is what the retry is built from: a bare "no" would only make the
    Bot re-roll, while a reason lets it correct the specific fault.
    """

    usable: bool
    reason: str = ""


#: Rejection for an answer with no content. Fixed rather than judged: nothing
#: came back, which needs no model to see, and the retry that follows only
#: needs a reason to act on.
_EMPTY_ANSWER_VERDICT = EvalVerdict(
    usable=False,
    reason=(
        "The answer was empty: it reported no value, no program and no output. "
        "Do the work and reply with the result in the required form."
    ),
)


class EvalExhausted(RuntimeError):
    """The judge never accepted the answer and no retry was left.

    Terminal by intent: re-running the same persona re-asks the same question
    against the same evidence, so the pool must not spend another attempt on
    it. Distinct from ``NonRetryableProvisioningError``, which means the Bot
    itself cannot be created.
    """

    # Read by the pool's non-retryable test (a duck-typed marker, so the pool
    # need not import this plugin).
    terminal = True

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(
            "eval rejected every answer and no retry remained: "
            f"{reason or 'no reason given'}"
        )


class EvalTimedOut(RuntimeError):
    """The attempt's deadline passed before the judge was satisfied."""

    terminal = True

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(
            "eval rejected the answer and the attempt deadline passed before "
            f"a retry could be sent: {reason or 'no reason given'}"
        )


# The judge sees the objective and the answer, never the conversation: it grades
# the deliverable, and a transcript would let it accept a plausible-looking
# narrative over the actual output.
_EVAL_SYSTEM_PROMPT = (
    "You are grading one agent's answer. Decide only whether it satisfies the "
    "objective. Reply with a single JSON object and nothing else: "
    '{"usable": true} when it does, or {"usable": false, "reason": "<what is '
    'missing or wrong, in one sentence>"} when it does not. Judge the answer '
    "against the objective; do not rewrite it."
)


def _parse_verdict(text: str) -> EvalVerdict:
    """Read a judge reply, defaulting to accepted when it cannot be read.

    An unparseable verdict is a judge fault, not an answer fault: failing the
    turn would let a flaky judge discard good work, so an unreadable reply is
    treated as usable and the answer ships.

    The reply is not guaranteed to be bare JSON: the provider sends no
    ``response_format``, so a model may fence the object in a code block or
    wrap it in a sentence. A bare ``json.loads`` read those as "not a verdict"
    and accepted an answer the judge had actually rejected, so the object is
    located inside the text first.
    """
    payload = None
    for candidate in (text, _first_json_object(text)):
        if candidate is None:
            continue
        try:
            parsed = json.loads(candidate)
        except Exception:  # noqa: BLE001 — try the next candidate
            continue
        if isinstance(parsed, dict):
            payload = parsed
            break
    if payload is None:
        return EvalVerdict(usable=True)
    usable = payload.get("usable")
    if not isinstance(usable, bool):
        return EvalVerdict(usable=True)
    reason = payload.get("reason")
    return EvalVerdict(
        usable=usable,
        reason=reason.strip() if isinstance(reason, str) else "",
    )


def _first_json_object(text: str) -> str | None:
    """The first balanced ``{...}`` in ``text``, or None.

    Brace-counting rather than a regex: a reason may itself contain braces or
    quotes escaped inside the string, and a balanced scan respects them.
    """
    start = text.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return text[start:index + 1]
        start = text.find("{", start + 1)
    return None


class AvernetSubagent:

    def __init__(self, spec: AgentSpec, run: Run,
                 platform: BotPlatform,
                 agent_id: AgentId, *,
                 attempt: int = 1,
                 create_call_timeout: float = _CREATE_CALL_TIMEOUT_SECONDS,
                 status_call_timeout: float = _STATUS_CALL_TIMEOUT_SECONDS,
                 delete_call_timeout: float = _DELETE_CALL_TIMEOUT_SECONDS,
                 ready_poll_timeout: float = 300.0,
                 setup_delay_seconds: float = 0.0,
                 llm: "LLMProvider | None" = None,
                 ) -> None:
        self._spec = spec
        self._run = run
        self._platform = platform
        self._agent_id = agent_id
        self._attempt = attempt
        self._bot_id: str | None = None
        self.name = spec.name
        # Executor surfaces (D-J, additive SPI): the per-attempt platform
        # persona of this spawn — the minted identity after setup returns,
        # empty before. A same-slice retry constructs a fresh subagent with
        # a different attempt and therefore a different persona id.
        self.executor_id = ""
        self.executor_name = spec.name
        self._create_call_timeout = create_call_timeout
        self._status_call_timeout = status_call_timeout
        self._delete_call_timeout = delete_call_timeout
        self._ready_poll_timeout = ready_poll_timeout
        self._setup_delay_seconds = setup_delay_seconds
        # The judge that grades this agent's answer. Optional so a composition
        # (or a test) without an LLM still runs: an unjudged answer is
        # accepted as-is rather than failing the turn for want of a judge.
        self._llm = llm
        self._prov_delay_fired = False
        # Per-chat cancel registry: the in-flight chat's cooperative-unwind
        # event, reachable by ``halt()`` from off the awaiting coroutine.
        self._chat_registry_lock = threading.Lock()
        self._active_chat_cancel: threading.Event | None = None

    async def setup(self) -> None:
        # Park continuation: a re-invoked setup after a park
        # resumes the SAME persona's provisioning — the identity leg ran
        # before the park and its bot row is the one the authorization is
        # pending for, so re-creating it would mint a duplicate application
        # (or trip the host's duplicate-name refusal). Create runs at most
        # once per bound identity; every park recheck from here is a cheap
        # status poll.
        if self._bot_id is None:
            # Per-attempt persona (D-J): the idempotency key carries the in-slice
            # retry index, so a torn-down attempt's row (live or soft-deleted)
            # can never collide with the retry's create; a cross-slice replay of
            # the same attempt number re-derives the crashed slice's key and the
            # host's adopt leg resolves the live row. One persona per attempt,
            # fresh context per attempt (D23).
            self._bot_id = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    _platform_executor(self._run.run_id), functools.partial(
                        self._platform.create_bot,
                    spec=BotCreateSpec(
                        name=self._spec.name,
                        description=self._spec.role,
                        instructions=self._spec.instructions,
                        model=self._spec.model,
                        engine=self._spec.engine,
                        bot_type=self._spec.bot_type,
                        identity_file=self._spec.identity_file,
                        metadata=dict(self._spec.metadata),
                        config_manifest=self._spec.config_manifest,
                        # Carried from the run's source so the created Bot
                        # inherits that passport and skips human approval.
                        identity_bot_id=self._spec.identity_bot_id or None,
                    ),
                    # Platform identity follows the spawn's durable identity and its
                    # lifetime attempt ordinal: agent_id is stable across D16
                    # respawns and unique between same-named spawns; the
                    # ordinal fresh-mints retries. Built by the host's own
                    # key builder so creation and teardown cannot drift.
                    idempotency_key=IdempotencyKey(
                        _spawn_key(self._run.run_id, self._agent_id,
                                   self._attempt)),
                    owner_id=self._run.owner_id,
                    ),
                ),
                timeout=self._create_call_timeout,
            )
            if not (self._bot_id or "").strip():
                # A blank identifier is a contract violation, not a slow boot:
                # fail now instead of polling bot_status(None) to the deadline.
                raise RuntimeError(
                    f"platform returned invalid bot_id: {self._bot_id!r}")
        state = await self._poll_ready(
            self._bot_id, timeout=self._ready_poll_timeout)
        if state != BotState.READY.value:
            raise RuntimeError(f"bot {self._bot_id} did not reach READY: {state}")
        self.executor_id = self._bot_id
        # The platform derives the persona name from the same key digest
        # (f"{spec.name}_{digest12}"); mirror the naming so the journaled
        # executor name is the prefix chain the host provisioned under.
        self.executor_name = (
            f"{self._spec.name}_"
            f"{spawn_digest(str(self._run.run_id), str(self._agent_id), self._attempt, 12)}"
        )

    def _resolved_chat_timeout(self) -> float | None:
        """The per-run engine-chat deadline from the run's own options,
        resolved against the platform's deployment-configured default.
        None when the run carries no bot_chat_timeout_seconds — the
        platform default then governs the chat leg."""
        opts = getattr(self._run, "run_options", None)
        if opts is None or opts.bot_chat_timeout_seconds is None:
            return None
        return opts.resolved_bot_chat_timeout(
            getattr(self._platform, "chat_timeout_seconds", 1800.0))

    async def run_task(self, envelope: TaskEnvelope) -> SubagentResult:
        if self._bot_id is None:
            raise RuntimeError("setup not completed")
        objective = f"objective={envelope.objective!r} boundaries={envelope.boundaries!r}"
        deadline = self._attempt_deadline()
        max_retries = self._resolved_answer_judge_max_retries()
        # The first leg starts a fresh conversation; a retry continues it. The
        # key names the conversation either way, so a retry addresses the one
        # the first answer came from rather than opening a new one.
        session_key = self._eval_session_key()
        text = await self._chat_leg(objective, session_key=session_key,
                                    continue_session=False)
        # The judge is on by default but a run may turn it off. Disabled means
        # the first answer is accepted as-is: one leg, no verdict, no cost.
        # The retry options are ignored rather than refused, so a caller can
        # toggle this without clearing them.
        if self._resolved_answer_judge_enabled():
            text = await self._apply_answer_judge(
                envelope.objective, text, deadline, max_retries, session_key)
        try:
            output = json.loads(text)
        except Exception:
            output = {"text": text}
        # A Bot turn returns text, not the session's model, so the request's own
        # value is the record. Resolved the same way the LLM agent resolves it —
        # the definition's model, else the run-level one — because for this
        # channel that value is authoritative: the transport binds it to the
        # session before sending, so a turn that reached the agent at all ran
        # on it.
        return SubagentResult(output=output, model=self._resolved_model())

    async def _apply_answer_judge(self, objective: str, text: str,
                                  deadline: float, max_retries: int,
                                  session_key: str) -> str:
        """Grade ``text`` and re-prompt until accepted or the budget runs out."""
        retries = 0
        while True:
            verdict = await self._grade(objective, text)
            if verdict.usable:
                return text
            # Bounded two ways, both checked before the retry is sent. The cap
            # is the semantic limit; the deadline is the attempt's own budget,
            # which the outer wait_for cannot enforce from inside this call.
            if retries >= max_retries:
                raise EvalExhausted(verdict.reason)
            if self._deadline_passed(deadline):
                raise EvalTimedOut(verdict.reason)
            previous = text
            retries += 1
            text = await self._chat_leg(
                self._retry_prompt(objective, previous, verdict.reason),
                session_key=session_key,
                # A rejected answer is worth continuing: the conversation that
                # produced it holds the work to revise. An *empty* one is not —
                # the session is what returned nothing, and continuing it
                # returned nothing again 8 times out of 8 (4 of them in ~20 s),
                # while a fresh session on the same item answered in 36 s. So
                # emptiness resets the conversation; a bad answer does not.
                continue_session=bool(previous.strip()),
                timeout=self._resolved_answer_judge_retry_timeout(),
            )

    async def _chat_leg(self, prompt: str, *, session_key: str,
                        continue_session: bool,
                        timeout: float | None = None) -> str:
        """Send one message and return the raw reply text."""
        cancel = threading.Event()
        self._register_active_chat(cancel)
        chat_kwargs = dict(
            bot_id=self._bot_id, message=prompt,
            owner_id=self._run.owner_id,
            # Neither leg starts a fresh conversation by accident: the first
            # names its key and is FRESH; a retry names the same key and asks
            # to continue it.
            session_key=session_key,
            continue_session=continue_session,
            # The tenant this leg acts under. Only a transport that selects
            # platform credentials per tenant reads it; the engine transport
            # ignores it, so passing it is safe on every channel.
            tenant=self._run.tenant,
            cancel_event=cancel,
        )
        # The agent's own 独立模型, when it named one. Each transport applies it
        # its own way: the BaaS channel rides ``metadata.model`` into session
        # creation, the engine channel patches the session before its
        # chat.send. Absent, the Bot's own configuration decides.
        if self._spec.model:
            chat_kwargs["model"] = self._spec.model
        resolved_chat_timeout = (
            timeout if timeout is not None else self._resolved_chat_timeout())
        if resolved_chat_timeout is not None:
            chat_kwargs["timeout_seconds"] = resolved_chat_timeout
        leg = functools.partial(self._platform.chat, **chat_kwargs)
        # Chat rides the module-scoped bounded bridge (host.py), not the raw
        # default executor: the pool caps how many engine chats the pod may
        # hold, and wrap_future bridges its thread future into this loop —
        # cancelling this coroutine only cancels PENDING work; the RUNNING
        # worker exits cooperatively through the event (.recv slices) or at
        # the platform's own deadline. Either way it returns to the pool.
        chat_pool = chat_bridge_executor()
        bridges = run_bridges(self._run.run_id)
        if bridges is not None:
            chat_pool = bridges.chat_executor()
        bridge_future = chat_pool.submit(leg)
        try:
            text = await asyncio.futures.wrap_future(bridge_future)
        except asyncio.CancelledError:
            cancel.set()
            raise
        finally:
            self._register_active_chat(None)
        if not text and cancel.is_set():
            # The cancelled unwrap returns the empty sentinel with no
            # exception to carry; decoding it here would publish an
            # aborted turn as a successful empty result (a D-I/D23
            # corruption shape), so unwind as an error instead.
            raise RuntimeError("engine chat leg unwound after cancellation")
        return text

    def _attempt_deadline(self) -> float:
        """When this attempt's loop must stop: now + the attempt budget.

        Read from the run's resolved per-attempt timeout, not a constant, so
        the loop's own bound can never drift from the outer wait_for that
        wraps this call.
        """
        options = getattr(self._run, "run_options", None)
        budget = None
        if options is not None:
            budget = options.per_attempt_timeout_seconds
        if budget is None:
            return float("inf")
        return time.monotonic() + float(budget)

    @staticmethod
    def _deadline_passed(deadline: float) -> bool:
        return time.monotonic() > deadline

    def _resolved_answer_judge_enabled(self) -> bool:
        options = getattr(self._run, "run_options", None)
        config = getattr(self._platform, "answer_judge_enabled", None)
        if config is None:
            from agentclaw.community.core.agentswarm.config.settings import (
                AgentSwarmExecutorConfig,
            )
            config = AgentSwarmExecutorConfig().answer_judge_enabled
        if options is None:
            return bool(config)
        return options.resolved_answer_judge_enabled(config)

    def _resolved_answer_judge_max_retries(self) -> int:
        options = getattr(self._run, "run_options", None)
        config = getattr(self._platform, "answer_judge_max_retries", None)
        if config is None:
            from agentclaw.community.core.agentswarm.config.settings import (
                AgentSwarmExecutorConfig,
            )
            config = AgentSwarmExecutorConfig().answer_judge_max_retries
        if options is None:
            return int(config)
        return options.resolved_answer_judge_max_retries(config)

    def _resolved_answer_judge_retry_timeout(self) -> float:
        options = getattr(self._run, "run_options", None)
        config = getattr(self._platform, "answer_judge_retry_timeout_seconds", None)
        if config is None:
            from agentclaw.community.core.agentswarm.config.settings import (
                AgentSwarmExecutorConfig,
            )
            config = AgentSwarmExecutorConfig().answer_judge_retry_timeout_seconds
        retry = (float(config) if options is None
                 else options.resolved_answer_judge_retry_timeout(config))
        # A run that narrows its engine-chat deadline must narrow the
        # revision leg with it: the two legs are the same attempt, so a
        # 300 s worker leg followed by a 600 s revision leg means one slow
        # subtask burns a deadline the caller never asked for (observed:
        # worker_03 ended FAILED after 767 s on "did not finish within
        # 600s" while the body had set bot_chat_timeout_seconds=300).
        # Without a per-run chat deadline the deployment default stands,
        # which keeps the deliberate 600 < 1800 headroom below the attempt
        # budget.
        chat = self._resolved_chat_timeout()
        if chat is not None:
            retry = min(retry, chat)
        return retry

    def _eval_session_key(self) -> str:
        """The conversation key this attempt's legs share."""
        return f"agentswarm:{self._run.run_id}:{self._agent_id}:{self._attempt}"

    @staticmethod
    def _retry_prompt(objective: str, answer: str, reason: str) -> str:
        """Ask for a revision, carrying everything the Bot needs to give one.

        The message restates the objective and quotes the rejected answer
        alongside the judge's reason, so it is self-contained: a channel that
        starts every leg fresh (the engine reset) would otherwise hand the Bot
        a verdict about work it can no longer see. Phrased as feedback on that
        answer rather than a new objective, so a channel that *does* continue
        the conversation reads it as a correction rather than a second task.
        """
        detail = f"{reason}" if reason else "the answer did not meet the objective"
        return (
            f"objective={objective!r}\n"
            f"rejected_answer={answer!r}\n"
            f"rejection_reason={detail!r}\n"
            "That answer was not accepted. Revise it to address the reason, "
            "keeping what was already correct, and reply with the corrected answer."
        )

    def _resolved_model(self) -> str | None:
        if self._spec.model:
            return self._spec.model
        options = getattr(self._run, "run_options", None)
        return getattr(options, "model_name", None) or None

    def _eval_model(self) -> str | None:
        """The model that judges this agent's answer.

        The run-level orchestrator model, exactly as the orchestrator resolves
        its own calls (``run_options.model_name``). Deliberately not
        ``_resolved_model``: that prefers the agent's 独立模型, and the judge
        must not inherit the model it is grading. ``None`` lets the provider
        fall back to its kind-based default.
        """
        options = getattr(self._run, "run_options", None)
        return getattr(options, "model_name", None) or None

    async def _grade(self, objective: str, answer: str) -> EvalVerdict:
        """One verdict, with the empty answer decided without the judge.

        An empty reply is rejected here and retried immediately: the verdict
        needs no model, and asking one spent a call to get a model-worded
        reason for work that had not been done (observed: an attempt FAILED
        `EvalExhausted` with a judge-written "the answer is empty").
        """
        if not answer.strip():
            logger.info(
                "[agentswarm][eval] agent=%s usable=False judge=skipped "
                "reason=empty answer", self.name,
            )
            return _EMPTY_ANSWER_VERDICT
        return await self._evaluate(objective, answer)

    async def _evaluate(self, objective: str, answer: str) -> EvalVerdict:
        """Grade one answer against the objective.

        With no judge bound the answer is accepted as-is: the eval is an
        optional quality gate, so a composition that did not wire an LLM must
        not fail every bot turn. A judge fault is likewise not an answer
        fault — see ``_parse_verdict``.
        """
        if self._llm is None:
            return EvalVerdict(usable=True)
        # Judge with the run's orchestrator model, not the agent's: the eval is
        # a run-level quality gate, and grading an agent with that agent's own
        # model would let a weak agent's judge be as weak as the work it grades.
        # ``None`` falls through to the provider's kind-based default.
        model_name = self._eval_model()
        request = CompletionRequest(
            kind=LlmCallKind.EVAL,
            model=ModelId(model_name) if model_name else None,
            system_prompt=_EVAL_SYSTEM_PROMPT,
            user_prompt=(
                f"objective={objective!r}\n"
                f"answer={answer!r}"
            ),
            temperature=0.0,
        )
        started = time.monotonic()
        try:
            response = await self._llm.complete(request)
        except Exception as exc:  # noqa: BLE001 — see below
            # A judge that cannot answer must not fail the work it grades;
            # log it so a persistently broken judge is still visible.
            logger.warning(
                "[agentswarm][eval] agent=%s call failed after %.1fs: %s",
                self.name, time.monotonic() - started, exc,
            )
            return EvalVerdict(usable=True)
        verdict = _parse_verdict(response.text)
        # One line per verdict, shaped like the chat leg's so the two read
        # together in a run's log. Without it a rejection that led to a
        # successful retry left no trace anywhere, which made "is the judge
        # rejecting good answers?" unanswerable outside the code.
        logger.info(
            "[agentswarm][eval] agent=%s usable=%s reason=%r elapsed=%.1fs",
            self.name, verdict.usable, verdict.reason,
            time.monotonic() - started,
        )
        return verdict

    async def teardown(self) -> None:
        # Best-effort by contract: a failed delete never fails the slice,
        # the platform's own TTL/lifecycle owns the orphan. The delete leg
        # is offloaded and bounded like every other platform call; its
        # timeout (like its failures) only ends up in the warning log.
        if self._bot_id is not None:
            try:
                await asyncio.wait_for(
                    asyncio.get_running_loop().run_in_executor(
                        _platform_executor(self._run.run_id),
                        functools.partial(
                            self._platform.delete_bot, self._bot_id,
                            owner_id=self._run.owner_id,
                        ),
                    ),
                    timeout=self._delete_call_timeout,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[agentswarm][bot] bot delete failed: %s", exc)
            finally:
                self._bot_id = None

    async def halt(self) -> None:
        self._cancel_active_chat()
        await self.teardown()

    async def _poll_ready(self, bot_id: str, timeout: float = 300.0,
                          interval: float = 1.0) -> str:
        deadline = time.monotonic() + timeout
        state = ""
        while time.monotonic() < deadline:
            state = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    _platform_executor(self._run.run_id),
                    functools.partial(
                        self._platform.bot_status, bot_id,
                        owner_id=self._run.owner_id,
                    ),
                ),
                timeout=self._status_call_timeout,
            )
            if state == BotState.READY.value:
                return state
            if state == BotState.AWAITING_AUTHORIZATION.value:
                # The human gate: reset the provisioning-delay marker so
                # the post-gate boot simulation fires once per gate cycle.
                self._prov_delay_fired = False
                # The human gate: the passport application is
                # pending inside its window and only a human can move it, so
                # burning the poll budget against this deadline is guaranteed
                # waste. Park now — the pool rechecks this same continuation
                # cheaply and parks time never touches the setup clock. The
                # window's own deadline (in the status answer's authorization
                # descriptor when the platform serves one) is the park's bound.
                parked = "bot {} parked awaiting human authorization".format(
                    bot_id)
                authorization = getattr(state, "authorization", None)
                if authorization is not None:
                    deadline = str(getattr(authorization, "deadline", "") or "")
                    if deadline:
                        parked += f" (window deadline {deadline})"
                raise ParkedAwaitingAuthorization(parked, bot_id=bot_id)
            if state in _AUTHORIZATION_TERMINAL:
                # The authorization answered with its own terminal verdict:
                # a retry would re-open a fresh gate the same human just
                # declined (or let yet another window lapse), so classify
                # non-retryable and let the pool stop the attempt loop.
                # The identity + verdict ride the marker so the pool can
                # record the terminal state on the agent row
                # without parsing this message.
                raise NonRetryableProvisioningError(
                    f"bot {bot_id} creation failed: {state}",
                    bot_id=bot_id, bot_state=state,)
            if (state not in _TERMINAL_FAILURE
                    and state != ""
                    and not self._prov_delay_fired
                    and self._setup_delay_seconds > 0):
                # PRE parity: after the passport resolves (gate clears),
                # the persona's container takes ~180s to boot on ARCA.
                # Locally the container is up in <5s, so inject the
                # observed PRE provisioning depth here — once per gate
                # resolution — to exercise the real setup budget.
                self._prov_delay_fired = True
                logger.info(
                    "[agentswarm][bot] simulating PRE provisioning: "
                    "%.0fs for bot %s", self._setup_delay_seconds, bot_id)
                await asyncio.sleep(self._setup_delay_seconds)
            if state in _TERMINAL_FAILURE:
                # A terminal-failure state will not become READY by polling
                # longer, so stop the poll now; the pool decides whether the
                # failure is worth another attempt.
                raise RuntimeError(f"bot {bot_id} creation failed: {state}")
            await asyncio.sleep(interval)
        # A persona still not READY after the whole window is wedged behind
        # an upstream that never settles (a quota-scope lock held by
        # concurrent creates, a soft-deleted row blocking re-insert). The
        # same wait would repeat identically, so this is deterministic —
        # fail the attempt rather than retry through the full window again.
        raise NonRetryableProvisioningError(
            f"bot {bot_id} did not become READY within {timeout:.0f}s "
            f"(last state={state!r})")

    def _register_active_chat(self, cancel: threading.Event | None) -> None:
        with self._chat_registry_lock:
            self._active_chat_cancel = cancel

    def _cancel_active_chat(self) -> None:
        with self._chat_registry_lock:
            if self._active_chat_cancel is not None:
                self._active_chat_cancel.set()