"""Relay-only runtime observation and same-session recovery policy.

Activity is not proof of business completion. Probes observe runtime/messages;
node-local evidence, pending operations and precise continuation belong to Skill.
"""
from __future__ import annotations

import logging
from agentclaw.community.core.task.domain.models import Status, TaskNode, TaskNodePatch, TaskNodeQueryCriteria
from agentclaw.community.core.task.task_harness import relay_recovery_policy as recovery_policy
from agentclaw.community.core.task.task_harness.relay_runtime_policy import (
    resolve_relay_resume_step, relay_resume_attempts, terminal_success_unreported_seconds,
)
from agentclaw.community.core.task.task_harness.relay_resume_trajectory import emit_relay_resume_trajectory
from agentclaw.community.core.task.task_harness.relay_session_recovery import (
    RelaySessionRecoveryError, RelaySessionPreconditionError,
)
from agentclaw.community.core.task.task_harness.runtime_probe import RuntimeProbeResult

logger = logging.getLogger("task.harness")


def _has_accepted_execution_receipt(graph, node: TaskNode) -> bool:
    """Return True if the current node attempt already reported EXECUTION_RESULT."""
    if graph is None:
        return False
    receipts = (getattr(graph, "extend_props", None) or {}).get(
        "_relay_report_receipts"
    ) or {}
    attempt = int(node.run_info.extend_props.get("harness_retries", 0) or 0)
    return f"{node.node_id}:EXECUTION_RESULT:{attempt}" in receipts


def _extract_message_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text") or item.get("content")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        return "\n".join(parts).strip()
    return ""


async def _extract_fallback_reply_text(
    runtime_probe, node: TaskNode, result: RuntimeProbeResult
) -> str | None:
    """Best-effort read of the Bot's latest reply text for fallback convergence."""
    if runtime_probe is None:
        return None
    props = node.run_info.extend_props or {}
    session_id = str(props.get("session_id") or "").strip()
    if not session_id:
        return None
    group_id = str(props.get("group_id") or "").strip()
    try:
        if group_id and getattr(runtime_probe, "_bcs", None) is not None:
            bcs = runtime_probe._bcs
            group = await bcs.get_group(group_id)
            caller_bearer = runtime_probe._group_bearer(
                group_id=group_id,
                group=group if isinstance(group, dict) else None,
                node=node,
            )
            messages = await bcs.get_session_messages(
                session_id, limit=50, caller_bearer=caller_bearer
            )
            if isinstance(messages, list):
                driver = (
                    str(
                        (group or {}).get("driver_bot_id")
                        or (group or {}).get("driver_bot")
                        or ""
                    ).strip()
                    if isinstance(group, dict)
                    else ""
                )
                target_run_id = str((result.detail or {}).get("run_id") or "").strip()
                candidates = [
                    m
                    for m in messages
                    if isinstance(m, dict)
                    and (not driver or (m.get("sender") or m.get("sender_id")) == driver)
                    and (not target_run_id or str(m.get("run_id") or "") == target_run_id)
                    and _extract_message_text(m)
                ]
                if not candidates:
                    candidates = [
                        m
                        for m in messages
                        if isinstance(m, dict)
                        and m.get("role") == "assistant"
                        and _extract_message_text(m)
                    ]
                if candidates:
                    return _extract_message_text(candidates[-1])
        elif getattr(runtime_probe, "_bot", None) is not None:
            messages = await runtime_probe._bot.get_session_messages(
                session_id, limit=20
            )
            if isinstance(messages, list):
                for message in reversed(messages):
                    if (
                        isinstance(message, dict)
                        and message.get("role") == "assistant"
                        and _extract_message_text(message)
                    ):
                        return _extract_message_text(message)
    except Exception as exc:  # noqa: BLE001 observational read cannot block convergence
        logger.debug(
            "[task][harness] fallback reply read skipped task=%s node=%s: %s",
            node.task_id,
            node.node_id,
            exc,
        )
    return None

async def monitor_relay_runtime(
    self,
    task_id: str,
    node: TaskNode,
    *,
    elapsed: float,
    sla: float,
) -> TaskNodePatch | None:
    """Turn one Relay runtime observation into a harness decision.

    Pure elapsed time is only a duty-cycle trigger here, never failure
    evidence. A node is retried only after authoritative terminal failure,
    terminal success without a task report, or repeated unknown/unresponsive
    probes. Active silence is measured with monotonic elapsed time; it triggers
    same-session reconciliation, not task failure or business replay.
    """
    if self._runtime_probe is None:
        return None
    key = (task_id, node.node_id)
    generation_fields = ("relay_token", "session_id", "group_id", "relay_harness_resume_run_id",
                         "relay_harness_resume_message_id")
    generation = tuple(node.run_info.extend_props.get(field) for field in generation_fields)
    current = self._runtime_seen.setdefault(
        key,
        {
            "cursor": None,
            "unknown": 0,
            "no_progress": 0,
            "success_unreported": 0,
            "resume_attempts": 0,
            "resume_send_failures": 0,
            "resume_precondition_failures": 0,
            "probe_unavailable": 0,
            "terminal_success_observed_at": None,
        },
    )
    try:
        result = await self._runtime_probe.probe(
            node, previous_cursor=current.get("cursor")
        )
    except Exception as exc:  # noqa: BLE001 - probing must never break harness
        logger.warning(
            "[task][harness] runtime probe failed task=%s node=%s error=%s",
            task_id, node.node_id, str(exc)[:500], exc_info=True,
        )
        result = RuntimeProbeResult(
            state="unknown", error=f"{type(exc).__name__}: {exc}"[:500]
        )

    if result.source == "bcs.delivery":
        # A report or a replacement run may arrive during the asynchronous read.
        latest = self._graph.query_task_nodes(
            task_id, TaskNodeQueryCriteria(status=Status.RUNNING, node_ids=[node.node_id]),
        )
        if len(latest) != 1 or tuple(
            latest[0].run_info.extend_props.get(field) for field in generation_fields
        ) != generation:
            current.pop("group_failure", None)
            return None
        node = latest[0]
    observation = result.detail or {}
    if result.source == "bcs.delivery" and observation.get("message_id") and (
        node.run_info.extend_props.get("relay_harness_delivery_message_id") != observation["message_id"]
    ):
        self._report_node_patch(TaskNodePatch(
            task_id=task_id, node_id=node.node_id,
            extend_props_patch={"relay_harness_delivery_message_id": observation["message_id"]},
        ))

    if result.state not in ("probe_unavailable", "activity_unknown"):
        # Successful/observable probes update the cursor; an unavailable probe
        # has no observation and therefore must not overwrite the last known
        # cursor. Otherwise the next successful probe could be misjudged as
        # fresh progress after service instability.
        current["cursor"] = result.heartbeat_cursor
    resume_step = resolve_relay_resume_step(task_id, node, self._graph)
    attempts = relay_resume_attempts(node, current)
    now = self._clock()
    if result.state == "terminal_failed" and result.source != "bcs.delivery":
        if current.get("terminal_failure_generation") != generation:
            current["terminal_failure_observed_at"] = now
            current["terminal_failure_generation"] = generation
        current.setdefault("terminal_failure_observed_at", now)
    else:
        current.pop("terminal_failure_observed_at", None)
        current.pop("terminal_failure_generation", None)
    if now < current.get("resume_quiet_until", 0.0):
        return None
    task_loop_uninstalled_fallback = False
    if node.run_info.extend_props.get("task_loop_skill_installed") is False:
        try:
            graph_snapshot = self._graph.query_task_dashboard(task_id)
        except Exception:  # noqa: BLE001
            graph_snapshot = None
        task_loop_uninstalled_fallback = not _has_accepted_execution_receipt(
            graph_snapshot, node
        )
    terminal_success_elapsed = 0.0
    if current.get("terminal_success_observed_at") is not None:
        terminal_success_elapsed = max(0.0, now - float(current["terminal_success_observed_at"]))
    detail = {
        "runtime_state": result.state,
        "runtime_status": result.status,
        "runtime_source": result.source,
        "runtime_error": result.error,
        "runtime_observation": result.detail,
        "resume_step": resume_step,
        "terminal_success_elapsed_seconds": terminal_success_elapsed,
    }
    reason: str | None = None
    confirmed_group_failure = result.source == "bcs.delivery" and result.state == "terminal_failed"
    if not confirmed_group_failure:
        current.pop("group_failure", None)
    else:
        observation = result.detail or {}
        identity = (node.run_info.extend_props.get("relay_token"), observation.get("run_id"),
                    observation.get("delivery_id"), result.heartbeat_cursor)
        previous_failure = current.get("group_failure")
        if not observation.get("run_id") or not observation.get("delivery_id"):
            current.pop("group_failure", None)
            return None
        if previous_failure is None or previous_failure[0] != identity:
            current["group_failure"] = (identity, now)
            current["terminal_success_observed_at"] = None
            logger.info(
                "[task][harness] group failure awaiting next interval task=%s node=%s run=%s",
                task_id, node.node_id, observation["run_id"],
            )
            return None
        if now - previous_failure[1] < self._interval:
            return None
        detail.update(observation)

    if task_loop_uninstalled_fallback:
        converge_status: Status | None = None
        converge_reason: str | None = None
        output_text: str | None = None
        if result.state == "terminal_success":
            converge_status = Status.SUCCESS
            converge_reason = "task_loop_uninstalled_fallback_completed"
            output_text = await _extract_fallback_reply_text(
                self._runtime_probe, node, result
            )
        elif result.state == "terminal_failed":
            failure_since = current.get("terminal_failure_observed_at", now)
            failure_seconds = max(0.0, now - failure_since)
            detail["terminal_failure_elapsed_seconds"] = failure_seconds
            if confirmed_group_failure or failure_seconds >= (
                self._active_no_progress_max_cycles * self._runtime_probe_threshold
            ):
                converge_status = Status.HUNG
                converge_reason = "task_loop_uninstalled_fallback_runtime_failed"
        elif elapsed >= sla:
            converge_status = Status.HUNG
            converge_reason = "task_loop_uninstalled_fallback_sla_timeout"

        if converge_status is None:
            logger.info(
                "[task][harness] task-loop uninstalled fallback observing without resume "
                "task=%s node=%s state=%s status=%s source=%s elapsed=%.0fs sla=%.0fs",
                task_id, node.node_id, result.state, result.status, result.source,
                elapsed, sla,
            )
            return None

        converged = self._graph.complete_relay_fallback_node(
            task_id,
            node.node_id,
            status=converge_status,
            output_text=output_text,
            progress_reason=(
                converge_reason if converge_status == Status.SUCCESS else None
            ),
            failure_reason=(
                converge_reason if converge_status == Status.HUNG else None
            ),
            extend_props_patch={
                "harness_probe": {
                    **detail,
                    "reason": converge_reason,
                    "elapsed_seconds": elapsed,
                    "sla_seconds": sla,
                    "terminal_reason": converge_reason,
                }
            },
        )
        if converged is not None:
            with self._lock:
                self._dispatched_at.pop(key, None)
                self._runtime_seen.pop(key, None)
            self.unregister(task_id)
            emit_relay_resume_trajectory(
                self._task_context_service,
                task_id,
                node,
                attempt=attempts,
                reason=converge_reason or "",
                channel=None,
                error_msg=(
                    converge_reason if converge_status == Status.HUNG else None
                ),
                terminal=True,
            )
            logger.info(
                "[task][harness] task-loop uninstalled fallback converged "
                "task=%s node=%s status=%s reason=%s",
                task_id, node.node_id, converge_status.value, converge_reason,
            )
        return None

    if result.state == "terminal_failed":
        current["terminal_success_observed_at"] = None
        # Engine restarts can produce short-lived error/aborted observations.
        # Use the normal inactivity window rather than immediately consuming
        # the same-session recovery budget, including after a delivered resume.
        failure_since = current.get("terminal_failure_observed_at", now)
        failure_seconds = max(0.0, now - failure_since)
        detail["terminal_failure_elapsed_seconds"] = failure_seconds
        if confirmed_group_failure or failure_seconds >= (
            self._active_no_progress_max_cycles * self._runtime_probe_threshold
        ):
            reason = "runtime_failed"
    elif result.state == "terminal_success":
        if current.get("terminal_success_observed_at") is None:
            # Start the observation clock from the first runtime success
            # observation. Time spent earlier in the engine's active state
            # must not silently consume the silent-success recovery window.
            current["terminal_success_observed_at"] = now
        terminal_success_elapsed = max(0.0, now - float(current["terminal_success_observed_at"]))
        current["success_unreported"] += 1
        current["unknown"] = 0
        current["no_progress"] = 0
        if terminal_success_elapsed >= terminal_success_unreported_seconds(attempts):
            reason = "terminal_success_unreported"
    elif result.state == "active":
        current["success_unreported"] = 0
        current["terminal_success_observed_at"] = None
        current["unknown"] = 0
        pending_reset = current.pop("activity_baseline_pending", False)
        baseline_reset = result.baseline_reset or pending_reset
        if result.progressed or baseline_reset:
            current["no_progress"] = 0
            current["last_activity_at"] = now
        else:
            # Repeated silence means the runtime turn cannot self-advance.
            current["no_progress"] += 1
            last_activity = current.setdefault("last_activity_at", now)
            stagnant_seconds = max(0.0, now - last_activity)
            detail["stagnant_seconds"] = stagnant_seconds
            if stagnant_seconds >= self._active_no_progress_max_cycles * self._runtime_probe_threshold:
                reason = "runtime_no_progress"
    elif result.state == "activity_unknown":
        current["unknown"] = 0
        current["no_progress"] = 0
        current["success_unreported"] = 0
        current["terminal_success_observed_at"] = None
        current["last_activity_at"] = now
        current["activity_baseline_pending"] = True
        current["activity_unknown_count"] = current.get("activity_unknown_count", 0) + 1
        logger.warning(
            "[task][harness] runtime activity unobservable task=%s node=%s count=%s reason=%s",
            task_id, node.node_id, current["activity_unknown_count"], result.detail,
        )
        return None
    elif result.state == "probe_unavailable":
        # Transport/app request failure is not Bot unresponsiveness. Predeploy
        # and single-server deployments can make the probe read path itself
        # intermittently unavailable; therefore this state must never consume
        # recovery attempts or advance the task's failure state.
        current["unknown"] = 0
        current["no_progress"] = 0
        current["terminal_success_observed_at"] = None
        current["probe_unavailable"] = (
            current.get("probe_unavailable", 0) + 1
        )
        if current["probe_unavailable"] >= self._probe_unavailable_max_cycles:
            return recovery_policy.relay_probe_unavailable_exhaustion_patch(
                node,
                current,
                max_probe_cycles=self._probe_unavailable_max_cycles,
                detail=detail,
                elapsed=elapsed,
                sla=sla,
            )
    elif result.state == "unknown":
        current["unknown"] += 1
        current["no_progress"] = 0
        current["terminal_success_observed_at"] = None
        current["probe_unavailable"] = 0
        if current["unknown"] >= self._runtime_retry_threshold:
            reason = "runtime_unresponsive"

    if reason is None:
        logger.info(
            "[task][harness] runtime probe observed task=%s node=%s state=%s "
            "status=%s source=%s progressed=%s no_progress=%s elapsed=%.0fs "
            "terminal_failure_elapsed=%.0fs",
            task_id, node.node_id, result.state, result.status, result.source,
            result.progressed,
            current.get("no_progress", 0) if result.state == "active" else 0,
            elapsed,
            detail.get("terminal_failure_elapsed_seconds", 0.0),
        )
        return None

    logger.warning(
        "[task][harness] relay runtime recovery task=%s node=%s reason=%s state=%s "
        "status=%s source=%s elapsed=%.0fs sla=%.0fs",
        task_id, node.node_id, reason, result.state, result.status,
        result.source, elapsed, sla,
    )
    if attempts < self._relay_resume_max_attempts:
        error_msg = None
        channel = None
        try:
            if self._relay_recovery is None:
                raise RelaySessionRecoveryError("relay recovery service is not configured")
            abort_before_resume_run_id = None
            if reason == "runtime_no_progress":
                # This branch is reached only after the configured stale-active
                # threshold; it must release the old OpenAPI run before queueing a
                # new resume. Group sessions rely on BCS delivery convergence.
                props = node.run_info.extend_props
                if not props.get("group_id"):
                    raw_run_id = (
                        props.get("relay_harness_resume_run_id")
                        or props.get("run_id")
                    )
                    abort_before_resume_run_id = str(raw_run_id or "").strip() or None
                    if not abort_before_resume_run_id:
                        logger.warning(
                            "[task][harness] relay pre-abort skipped; no persisted "
                            "BaaS run handle task=%s node=%s session=%s",
                            task_id, node.node_id, props.get("session_id"),
                        )
            resumed = await self._relay_recovery.resume(
                node,
                abort_before_resume_run_id=abort_before_resume_run_id,
            )
            channel = resumed.channel
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, RelaySessionPreconditionError):
                return recovery_policy.relay_session_precondition_failure(
                    exc, node, current,
                    max_attempts=self._relay_resume_max_attempts,
                    reason=reason, detail=detail, elapsed=elapsed, sla=sla,
                )
            return recovery_policy.relay_session_send_failure(
                exc, node, current,
                max_send_failures=self._relay_resume_max_send_failures,
                reason=reason, detail=detail, elapsed=elapsed, sla=sla,
            )
        current.pop("group_failure", None)
        current["last_activity_at"] = now
        current["resume_quiet_until"] = now + self._runtime_probe_threshold
        current["resume_attempts"] = attempts + 1
        current["resume_send_failures"] = 0
        current["resume_precondition_failures"] = 0
        # Clear the state-specific observation clock after a delivered resume.
        # The heartbeat baseline is also cleared so the prompt itself cannot
        # be counted as fresh progress; attempts remain cumulative.
        current["terminal_success_observed_at"] = None
        current.pop("terminal_failure_observed_at", None)
        current["cursor"] = None
        current["unknown"] = 0
        current["no_progress"] = 0
        current["success_unreported"] = 0
        current["probe_unavailable"] = 0
        self._report_node_patch(
            TaskNodePatch(
                task_id=task_id,
                node_id=node.node_id,
                extend_props_patch={
                    "relay_harness_resume_attempts": attempts + 1,
                    **(
                        {"relay_harness_resume_run_id": resumed.dispatch_handle}
                        if resumed.dispatch_handle
                        else {}
                    ),
                    **(
                        {"relay_harness_resume_message_id": resumed.message_id,
                         "relay_harness_delivery_message_id": resumed.message_id}
                        if resumed.message_id else {}
                    ),
                    "harness_probe": {
                        **detail,
                        "reason": reason,
                        "elapsed_seconds": elapsed,
                        "sla_seconds": sla,
                        "unknown_count": current.get("unknown", 0),
                        "no_progress_count": current.get("no_progress", 0),
                        "success_unreported_count": current.get(
                            "success_unreported", 0
                        ),
                        "resume_attempts": attempts + 1,
                        "resume_channel": channel,
                        "resume_error": error_msg,
                    },
                },
            )
        )
        emit_relay_resume_trajectory(
            self._task_context_service,
            task_id,
            node,
            attempt=attempts + 1,
            reason=reason,
            channel=channel,
            error_msg=error_msg,
            terminal=False,
        )
        if error_msg is None:
            current["unknown"] = 0
            current["no_progress"] = 0
            current["success_unreported"] = 0
        return None

    if reason == "runtime_no_progress":
        # Silence cannot prove a long-running business call failed. Exhausting
        # continuation nudges must not turn an active runtime into task failure.
        return None

    return recovery_policy.relay_resume_exhaustion_patch(
        node,
        current,
        max_attempts=self._relay_resume_max_attempts,
        reason=reason,
        detail=detail,
        elapsed=elapsed,
        sla=sla,
    )

