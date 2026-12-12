"""Persist first, decide in background, activate the same Collet through DSL."""

import asyncio
from datetime import datetime, timezone

from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env
from ...errors import (
    ContextCollabValidationError as Invalid,
    ProductActivationCancelledError,
)
from ...runtime_logging import (
    runtime_logged_new,
    runtime_span,
    runtime_event,
    runtime_failure,
)
from ...g1_secure_govern.actor_context import (
    ActorContext,
    current_actor_context,
    actor_context_scope,
)
from ...l2_agent_network.network_refs import PrincipalRef
from ...g1_secure_govern.candidate_scope import snapshot_binding
from agentclaw.community.core.task.context_collab.collaboration import (
    CandidateScopeBinding,
)

from ...l4_context_primitives.collaboration_collet import CollaborationCollet
from ...l4_context_primitives.product_values import positive_id, text
from ..collaboration_dsl.options import CollaborationOptions
from .mode_prediction import VERSIONS, fallback_prediction, parse_prediction
from .pending_modes import PendingModeRepository, PENDING_ENGINE

_PREDICTION_TIMEOUT = 180


class PlatformAutoService(LifecycleBase):
    def __init__(self, runtime, predictor):
        self.runtime, self.predictor = runtime, predictor
        self.repository = PendingModeRepository(runtime)
        self._tasks = set()
        self._slots = asyncio.Semaphore(8)
        self._after_ids = {}
        self._inflight = set()
        self._pump_scopes = set()
        self._pump_after_ids = {}
        self._recover_lock = asyncio.Lock()

    @runtime_logged_new
    async def create(
        self,
        profile_id,
        content,
        options,
        *,
        candidate_scope_binding: CandidateScopeBinding,
    ):
        positive_id(profile_id)
        text(content)
        if options is not None and (
            type(options) is not CollaborationOptions
            or options.selection is not None
            or options.bindings is not None
            or options.product_key is not None
        ):
            raise Invalid("platform_auto only accepts a collaboration request_id")
        identity, status = await asyncio.to_thread(
            self.repository.create,
            profile_id,
            content,
            current_actor_context(),
            options.request_id if options else None,
            candidate_scope_binding,
        )
        runtime_event("mode_decision.pending_created", collet_id=identity)
        self._launch(identity)
        return CollaborationCollet(
            identity,
            content,
            status,
            profile_id,
            execution_engine=PENDING_ENGINE
            if status == "PENDING_MODE"
            else "collaboration_dsl_v1",
        )

    def _launch(self, identity, *, recovery=False, now=None):
        key = (get_current_avernet_tenant(), get_current_env(), identity)
        if key in self._inflight or len(self._inflight) >= 100:
            return
        self._inflight.add(key)
        task = asyncio.create_task(
            self._run_logged(identity, recovery=recovery, now=now),
            name=f"todo-mode-{identity}",
        )
        self._tasks.add(task)

        def done(completed):
            self._tasks.discard(completed)
            self._inflight.discard(key)

        task.add_done_callback(done)

    @runtime_logged_new
    async def _pump(self, scope, limit):
        try:
            page_size = min(limit, 100)
            identities = await asyncio.to_thread(
                self.runtime.storage.pending,
                page_size,
                after_id=self._pump_after_ids.get(scope, 0),
            )
            self._pump_after_ids[scope] = (
                identities[-1] if len(identities) == page_size else 0
            )
            actor = ActorContext(
                PrincipalRef("system", "collaboration-dsl-worker"),
                "collaboration_worker",
            )
            for identity in identities:
                try:
                    await self.runtime.worker.drive(identity, actor, limit=page_size)
                except Exception as exc:
                    runtime_failure(
                        "dsl.pump_failed",
                        exc,
                        recoverable=True,
                        collet_id=identity,
                        phase="drive",
                    )
        except Exception as exc:
            runtime_failure(
                "dsl.pump_failed", exc, recoverable=True, phase="pending_scan"
            )
        finally:
            self._pump_scopes.discard(scope)

    async def is_pending(self, identity):
        positive_id(identity)
        return await asyncio.to_thread(
            self.repository.pending, identity, current_actor_context()
        )

    async def _run_logged(self, identity, *, recovery=False, now=None):
        try:
            async with self._slots:
                await self.resolve(identity, recovery=recovery, now=now)
        except Exception as exc:
            runtime_failure(
                "mode_decision.failed", exc, recoverable=True, collet_id=identity
            )

    async def resolve(self, identity, *, recovery=False, now=None):
        with runtime_span("mode_decision.resolve", collet_id=identity):
            work = await asyncio.to_thread(
                self.repository.claim,
                identity,
                now or datetime.now(timezone.utc),
                recovery=recovery,
            )
            if work is None:
                return
            profile_id, content, pending, actor = work
            fence = pending["fence"]
            try:
                with actor_context_scope(actor):
                    await asyncio.to_thread(
                        self.runtime.candidate_scopes.resolve,
                        snapshot_binding({**pending, "platform_auto": True}),
                        actor,
                    )
                    selected = pending["selection"]
                    if selected is None:
                        failure = ""
                        try:
                            value = await asyncio.wait_for(
                                self.predictor.predict(content, actor),
                                timeout=_PREDICTION_TIMEOUT,
                            )
                            selected = parse_prediction(value)
                        except Exception as exc:
                            runtime_failure(
                                "mode_decision.fallback",
                                exc,
                                recoverable=True,
                                reason="mode_prediction_failed",
                            )
                            selected, failure = (
                                fallback_prediction(),
                                type(exc).__name__,
                            )
                        if not await asyncio.to_thread(
                            self.repository.decide,
                            identity,
                            fence,
                            selected,
                            actor,
                            failure,
                        ):
                            return
                    runtime_event(
                        "mode_decision.selected", template_id=selected["template_id"]
                    )
                    options = CollaborationOptions(
                        {
                            "kind": "template",
                            "origin": "system",
                            "template_id": selected["template_id"],
                            "template_version": VERSIONS[selected["template_id"]],
                            "parameters": selected["parameters"],
                        },
                        "todo",
                        {},
                    )
                    await self.runtime.create_collet(
                        profile_id, content, options, _pending=(identity, fence)
                    )
                    # Committed intents are durable before the first external effect.
                    await self.runtime.worker.drive(identity, actor)
            except ProductActivationCancelledError as exc:
                await asyncio.to_thread(
                    self.repository.cancelled,
                    identity,
                    fence,
                    actor,
                    type(exc).__name__,
                )
                runtime_event("mode_decision.cancelled", collet_id=identity)
                return
            except Exception as exc:
                await asyncio.to_thread(
                    self.repository.failed, identity, fence, actor, type(exc).__name__
                )
                raise

    @runtime_logged_new
    async def recover_due(self, now, limit):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise Invalid("invalid pending-mode recovery batch limit")
        if now.tzinfo is None:
            raise Invalid("mode recovery requires an aware clock")
        async with self._recover_lock:
            scope = (get_current_avernet_tenant(), get_current_env())
            identities = await asyncio.to_thread(
                self.repository.scan, self._after_ids.get(scope, 0), limit, now
            )
            self._after_ids[scope] = identities[-1] if len(identities) == limit else 0
            for identity in identities:
                self._launch(identity, recovery=True, now=now)
            if scope not in self._pump_scopes:
                self._pump_scopes.add(scope)
                task = asyncio.create_task(
                    self._pump(scope, limit), name="collaboration-dsl-pump"
                )
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            return len(identities)

    async def drain(self):
        """Join currently queued decisions (also useful for bounded offline tests)."""
        await asyncio.gather(*tuple(self._tasks))

    async def shutdown(self):
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
