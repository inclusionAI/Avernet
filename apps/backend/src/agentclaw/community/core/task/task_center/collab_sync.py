"""Product listener: post-commit hint, durable reconciliation, original-session wake."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import time

from agentclaw.community.kernel.lifecycle import LifecycleBase
from ..context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from ..context_collab.l2_agent_network.network_refs import PrincipalRef
from ..context_collab.l6_products.collaboration_runtime.program import digest
from ..context_collab.l6_products.persistence.product_relational_models import ColletRow
from ..domain.errors import TaskStateError
from ..domain.models import Status, TaskStopResult
from ..repository.collet_binding import TaskColletBinding as Binding
from ..task_context.collab_projection import (
    advancement,
    project,
    CLOSED,
    root_status,
    owns,
)
from ..task_context.session_link import handoff_entry_url
from ..task_context.collab_artifacts import stage_records
from ..task_context.task_artifact.artifact_publish import stage_published
from .collab_entry import READER, bindings

log = logging.getLogger(__name__)


class CollaborationSync(LifecycleBase):
    def __init__(
        self, storage, tasks, products, bot, frontend=None, artifact_reader=None
    ):
        self.artifact_reader = artifact_reader
        self.frontend = frontend
        self.storage, self.tasks, self.products, self.bot = (
            storage,
            tasks,
            products,
            bot,
        )
        self.graph = tasks._graph
        tasks._collaboration_sync = self
        self._runner = None
        self._queue = asyncio.Queue(maxsize=1024)
        self._cursor = 0
        self._queued = set()
        self._sending = set()
        self._slots = asyncio.Semaphore(8)

    async def startup(self):
        if self._runner is not None:
            return
        loop = asyncio.get_running_loop()

        def enqueue(cid):
            if not self._queue.full() and cid not in self._queued:
                self._queued.add(cid)
                self._queue.put_nowait(cid)

        scope = self.storage.axes()

        def notify(cid):
            if scope != self.storage.axes():
                return
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(enqueue, cid)

        self.storage.on_commit = notify
        self._runner = asyncio.create_task(self._listen(), name="task-collet-sync")

    async def shutdown(self):
        self.storage.on_commit = None
        if self._runner:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
            self._runner = None
            for task in self._sending:
                task.cancel()
            await asyncio.gather(*self._sending, return_exceptions=True)

    def due(self):
        with self.storage.transaction() as session:
            page = (
                bindings(self.storage, session)
                .filter_by(active=True)
                .join(
                    ColletRow,
                    (ColletRow.id == Binding.collet_id)
                    & (ColletRow.env == Binding.env)
                    & (ColletRow.avernet_tenant == Binding.avernet_tenant),
                )
                .filter(
                    Binding.id > self._cursor,
                    (Binding.revision < ColletRow.context_version)
                    | (Binding.wake_key.isnot(None) & Binding.wake_sent.is_(False)),
                )
                .order_by(Binding.id)
                .limit(100)
                .all()
            )
            self._cursor = page[-1].id if len(page) == 100 else 0
            return [b.collet_id for b in page]

    async def _listen(self):
        deadline = 0
        while True:
            try:
                if time.monotonic() >= deadline:
                    deadline = time.monotonic() + 30
                    ids = await asyncio.to_thread(self.due)
                else:
                    ids = [
                        await asyncio.wait_for(
                            self._queue.get(), deadline - time.monotonic()
                        )
                    ]
                    self._queued.discard(ids[0])
                for cid in ids:
                    try:
                        async with self._slots:
                            wake = await asyncio.to_thread(self._project, cid)
                        if wake:
                            task = asyncio.create_task(self._deliver(cid, wake))
                            self._sending.add(task)
                            task.add_done_callback(self._sending.discard)
                    except Exception:
                        log.exception("task projection retry pending collet=%s", cid)
            except asyncio.TimeoutError:
                continue
            except Exception:
                log.exception("task binding reconciliation unavailable")
                await asyncio.sleep(5)

    def _project(self, cid):
        with self.storage.transaction() as session:
            row = (
                bindings(self.storage, session)
                .filter_by(collet_id=cid, active=True)
                .one_or_none()
            )
            if row is None:
                return None
            task_id, seq = row.task_id, row.round_no
        state = self.storage.read(cid, READER)
        revision = state.collet["revision"]
        graph = self.graph.query_task_dashboard(task_id)
        if not owns(graph):
            raise TaskStateError("execution binding does not own graph")
        records = stage_records(graph, state, self.artifact_reader)

        def apply(g):
            result = project(g, state, seq)
            if result[2]:
                stage_published(records)
            return result

        self.graph._mutate_with_version_retry(task_id, apply)
        graph = self.graph.query_task_dashboard(task_id)
        props = graph.extend_props
        plan = advancement(state)
        with self.storage.transaction(write=True) as session:
            row = (
                bindings(self.storage, session)
                .filter_by(collet_id=cid, active=True)
                .with_for_update()
                .one_or_none()
            )
            if not row or row.revision > revision:
                return None
            if graph.status in CLOSED:
                row.active = False
                return None
            if (
                props.get("collet_id") != cid
                or props.get("collet_revision") != revision
            ):
                return None
            row.revision = revision
            if not plan.reason or graph.status != Status.RUNNING:
                row.wake_key = None
                return None
            # Deduplicate a blocked worker across unrelated revisions of parallel siblings.
            key = digest(
                [
                    task_id,
                    cid,
                    plan.reason,
                    plan.active,
                    [
                        s["active_task_id"]
                        for s in state.stages
                        if s["id"] in plan.blocked
                    ],
                ]
            )
            if row.wake_key != key:
                row.wake_key, row.wake_sent, row.lease_until = key, False, 0
            if row.wake_sent or row.lease_until > time.time():
                return None
            row.lease_until = int(time.time()) + 90
            return (
                key,
                task_id,
                props["owner_bot_id"],
                props["execution_config"]["main_session_id"],
                plan.reason,
                revision,
            )

    async def sync(self, cid):
        wake = await asyncio.to_thread(self._project, cid)
        if not wake:
            return
        await self._send(cid, wake)

    async def _deliver(self, cid, wake):
        async with self._slots:
            try:
                await self._send(cid, wake)
            except Exception as exc:
                log.warning(
                    "Entry wake pending collet=%s error=%s", cid, type(exc).__name__
                )

    async def _send(self, cid, wake):
        key, task_id, bot, sid, reason, revision = wake
        graph = await asyncio.to_thread(self.graph.query_task_dashboard, task_id)
        if (
            graph.status != Status.RUNNING
            or graph.extend_props.get("collet_id") != cid
            or graph.extend_props.get("collet_revision") != revision
        ):
            return
        base = self.frontend.get() if self.frontend else ""
        links = [
            url
            for n in graph.tasks
            if n.run_info.extend_props.get("collet_id") == cid
            and (url := handoff_entry_url(n, None, graph, base))
        ]
        message = (
            f"任务协作进展：task_id={task_id}，collet_id={cid}，revision={revision}，{reason}。"
            "加载 context-collab-task-entry，核实当前任务与最新执行成果，按原始目标验收或处理阻塞。"
            "过期通知不处理，不重复创建根任务。"
        )
        if links:
            message += "\n执行会话：\n" + "\n".join(dict.fromkeys(links))
        sent = await asyncio.wait_for(
            self.bot.send_message(
                bot_id=bot,
                message=message,
                metadata={"session_id": sid, "biz_task_id": task_id},
                message_id=key,
            ),
            timeout=60,
        )

        delivered = getattr(sent, "session_id", None)
        if isinstance(delivered, str) and delivered and delivered != sid:
            raise TaskStateError("Entry wake did not reach the original session")

        def ack():
            with self.storage.transaction(write=True) as session:
                bindings(self.storage, session).filter_by(
                    collet_id=cid, active=True, wake_key=key
                ).update({Binding.wake_sent: True})

        await asyncio.to_thread(ack)

    def _authorized(self, entry, task_id, *, stopping=False):
        from .collab_entry import check_owner, validate_entry, _request_key

        validate_entry(entry, getattr(entry, "owner_bot_id", None))
        config = entry.execution_config
        if config.get("task_id") != task_id:
            raise TaskStateError("Entry task mismatch")
        check_owner(entry, self.tasks._task_info_repo.get(task_id))
        with self.storage.transaction() as session:
            row = (
                bindings(self.storage, session)
                .filter_by(task_id=task_id, active=True)
                .one_or_none()
            )
            if stopping and row and row.collet_id is None:
                key = config.get("request_id")
                if config.get("owner_stop_round") == row.round_no:
                    return None, 0
                if not key or row.request_key != _request_key(self.storage, key):
                    raise TaskStateError("stale pending execution")
                return None, 0
            if (
                not row
                or row.collet_id is None
                or row.collet_id != config.get("collet_id")
                or row.revision != config.get("collet_revision")
            ):
                raise TaskStateError("stale Entry binding")
            return row.collet_id, row.revision

    def decide(self, entry, patch):
        """Apply a trusted Entry verdict, never a Worker or legacy callback."""
        from ..domain.models import AcceptanceVerdict, NodeOpResult
        from ..task_context.collab_projection import REVIEW

        cid, rev = self._authorized(entry, patch.task_id)
        state = self.storage.read(cid, READER)
        plan = advancement(state)
        if (
            patch.node_id != patch.task_id
            or rev != state.collet["revision"]
            or plan.uncertain
            or (patch.output_patch and patch.acceptance_result is None)
            or any(
                (
                    patch.assignee,
                    patch.run_mode,
                    patch.exec_error,
                    patch.extend_props_patch,
                )
            )
        ):
            raise TaskStateError("invalid or stale Goal decision")

        def apply(graph):
            props = graph.extend_props
            prior = graph.status
            if (
                not owns(graph)
                or prior in CLOSED
                or props.get("collet_id") != cid
                or props.get("collet_revision") != rev
                or props.get("hung_reason") == REVIEW
            ):
                raise TaskStateError("Goal is not eligible for this decision")
            verdict = patch.acceptance_result
            reason = (patch.failure_reason or "").strip()
            if verdict is not None:
                if (
                    patch.status
                    or prior != Status.RUNNING
                    or plan.review
                    or plan.active
                    or reason
                    or not str(
                        (patch.output_patch or {}).get("final_conclusion") or ""
                    ).strip()
                    or verdict.gap_items
                    or verdict.verdict != AcceptanceVerdict.DONE
                    or plan.reason not in {"SUCCEEDED", "FAILED"}
                ):
                    raise TaskStateError(
                        "Goal acceptance requires a settled execution and passing verdict"
                    )
                status = Status.SUCCESS
            elif (
                patch.status == Status.HUNG
                and reason
                and reason != REVIEW
                and prior == Status.RUNNING
                and not plan.active
                and plan.reason
            ):
                status = Status.HUNG
            elif (
                patch.status == Status.RUNNING
                and prior == Status.HUNG
                and str(props.get("hung_reason")).partition(":")[0]
                == "waiting_for_user_input"
                and entry.execution_config.get("user_replied") is True
            ):
                status = Status.RUNNING
            elif (
                patch.status == Status.FAILED
                and reason
                and prior == Status.RUNNING
                and not plan.review
                and not plan.active
                and plan.reason in {"SUCCEEDED", "FAILED"}
            ):
                status = Status.FAILED
            else:
                raise TaskStateError("unsupported Goal decision")
            root = root_status(graph, status, reason or None)
            root.run_info.progress_reason = patch.progress_reason
            root.run_info.acceptance_result = verdict
            root.run_info.output.update(patch.output_patch or {})
            graph.output = dict(root.run_info.output)
            for n in graph.tasks:
                p = n.run_info.extend_props
                if (
                    p.get("collet_id") == cid
                    and p.get("stage_rollout_id") in plan.blocked
                ):
                    n.status = Status.HUNG if status == Status.HUNG else Status.PENDING
            return (
                NodeOpResult(graph.task_id, graph.task_id, True, prior, status),
                [],
                True,
            )

        result = self.graph._mutate_with_version_retry(patch.task_id, apply)
        if result.new_status in CLOSED:
            with self.storage.transaction(write=True) as session:
                bindings(self.storage, session).filter_by(collet_id=cid).update(
                    {Binding.active: False}
                )
        return result

    async def stop(self, entry, task_id, reason, operator):
        cid, revision = await asyncio.to_thread(
            self._authorized, entry, task_id, stopping=True
        )
        if cid is not None:
            await self._stop_runtime(task_id, cid, revision)
        return await self._cancel_graph(task_id, cid, reason, operator)

    async def _stop_runtime(self, task_id, cid, revision):
        state = await asyncio.to_thread(self.storage.read, cid, READER)
        if state.collet["revision"] != revision:
            raise TaskStateError("refresh execution before stop")
        if state.collet["status"] not in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            with actor_context_scope(
                ActorContext(
                    PrincipalRef("system", "product-runtime-ingress"), "product_create"
                )
            ):
                await self.products.request_shutdown(
                    cid, digest(["stop", task_id, cid])
                )

    async def _cancel_graph(self, task_id, cid, reason, operator):
        def cancel(graph):
            if graph.extend_props.get("collet_id") != cid or graph.status in CLOSED - {
                Status.CANCELLED
            }:
                raise TaskStateError("execution changed during stop")
            stopped = []
            for node in graph.tasks:
                if node.status not in CLOSED:
                    stopped.append(node.node_id)
                    node.status = Status.CANCELLED
                    node.run_info.failure_reason = reason
            root_status(graph, Status.CANCELLED, reason)
            return (
                TaskStopResult(task_id, Status.CANCELLED, stopped, reason, operator),
                [],
                True,
            )

        result = await asyncio.to_thread(
            self.graph._mutate_with_version_retry, task_id, cancel
        )
        if cid is not None:
            await self.sync(cid)
        else:
            with self.storage.transaction(write=True) as session:
                bindings(self.storage, session).filter_by(
                    task_id=task_id, collet_id=None, active=True
                ).update({Binding.active: False})
        return result
