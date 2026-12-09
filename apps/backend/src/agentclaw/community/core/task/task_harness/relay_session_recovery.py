"""Same-session Relay harness recovery.

Distributed Relay retries do not own node preparation or dispatch.  This module
only continues the already-created Bot conversation so the executor can finish
its current task-loop execution.  It intentionally keeps task id, node id, relay
token, runtime mode, assignee and session identity unchanged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from agentclaw.community.core.task.domain.identity import (
    compose_bot_identity,
    is_dispatchable_single_bot_assignee,
)
from agentclaw.community.core.task.domain.models import TaskNode

logger = logging.getLogger("task.harness.relay")


RELAY_HARNESS_RESUME_PROMPT = (
    "继续当前节点 task-loop。这是同会话恢复消息，不是新任务；"
    "按 [harness-resume] 身份块读取最新 task-loop Skill 并调用 context。"
    "依据 accepted_execution_patch / accepted_plan_report 幂等继续；"
    "不要新建任务、重新澄清，不要重放结果未知的业务操作。"
)


def relay_harness_resume_prompt(
    *,
    task_id: str,
    node_id: str,
    relay_token: str,
    backend_url: str,
) -> str:
    """Return the only machine-checked identity allowed by the resume branch."""
    return (
        f"{RELAY_HARNESS_RESUME_PROMPT}\n\n"
        "[harness-resume]\n"
        f"task_id={task_id}\n"
        f"node_id={node_id}\n"
        f"relay_token={relay_token}\n"
        f"backend_url={backend_url}"
    )


class RelaySessionRecoveryError(RuntimeError):
    """Raised when an existing Relay execution session cannot be continued."""


class RelaySessionPreconditionError(RelaySessionRecoveryError):
    """A node lacks a same-session prerequisite and cannot be resumed here."""


@dataclass(frozen=True)
class RelayResumeResult:
    channel: str
    session_id: str
    dispatch_handle: str | None = None
    message_id: str | None = None


class RelaySessionRecovery:
    """Continue one Relay baton in its original execution conversation.

    ``bot`` covers OpenAPI/BaaS sessions; ``bcs`` covers existing BCS group
    sessions through the participant-scoped session chat endpoint.  The optional
    BCS token provider is used only as the authenticated participant identity;
    it never authorizes a new group or dispatch.
    """

    def __init__(
        self,
        *,
        bot: Any = None,
        bcs: Any = None,
        bot_tokens: Any = None,
        backend_url: str,
    ):
        self._bot = bot
        self._bcs = bcs
        self._bot_tokens = bot_tokens
        self._backend_url = str(backend_url or "").strip()

    def _resume_identity(self, node: TaskNode) -> tuple[str, str, str, str]:
        props = getattr(node.run_info, "extend_props", {}) or {}
        identity = {
            "task_id": str(node.task_id or "").strip(),
            "node_id": str(node.node_id or "").strip(),
            "relay_token": str(props.get("relay_token") or "").strip(),
            "backend_url": self._backend_url.rstrip("/"),
        }
        if not all(identity.values()):
            raise RelaySessionPreconditionError(
                "relay resume requires task_id, node_id, relay_token and backend_url"
            )
        parsed = urlsplit(identity["backend_url"])
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise RelaySessionPreconditionError(
                "relay resume backend_url must be an http/https origin"
            )
        return (
            identity["task_id"],
            identity["node_id"],
            identity["relay_token"],
            identity["backend_url"],
        )

    async def resume(
        self,
        node: TaskNode,
        *,
        abort_before_resume_run_id: str | None = None,
    ) -> RelayResumeResult:
        props = getattr(node.run_info, "extend_props", {}) or {}
        group_id = str(props.get("group_id") or "").strip()
        task_id, node_id, relay_token, backend_url = self._resume_identity(node)
        session_id = str(props.get("session_id") or "").strip()
        if abort_before_resume_run_id and group_id:
            raise RelaySessionPreconditionError(
                "relay same-session pre-abort is only supported by the OpenAPI Bot session"
            )
        if group_id:
            if self._bcs is None:
                raise RelaySessionRecoveryError(
                    "relay resume has no BCS port for the existing group session"
                )
            if not session_id:
                raise RelaySessionPreconditionError(
                    "relay group node has no existing session_id to resume"
                )
            caller_bearer = await self._resolve_group_bearer(group_id, node)
            result = await self._bcs.send_session_chat(
                session_id,
                message=relay_harness_resume_prompt(
                    task_id=task_id,
                    node_id=node_id,
                    relay_token=relay_token,
                    backend_url=backend_url,
                ),
                caller_bearer=caller_bearer,
            )
            admission = result.get("queue_admission")
            admitted = []
            if isinstance(admission, dict) and admission.get("message_id"):
                admitted = [
                    row
                    for row in admission.get("deliveries", [])
                    if isinstance(row, dict)
                    and row.get("run_id")
                    and result.get("driver_bot")
                    and row.get("message_id") == admission["message_id"]
                    and row.get("target_bot_id") == result.get("driver_bot")
                    and row.get("status")
                    in {"queued", "dispatching", "running", "unknown", "completed"}
                ]
                if len(admitted) != 1:
                    raise RelaySessionRecoveryError(
                        "resume queue did not admit the coordinator"
                    )
            if not admitted and result.get("delivered") is False:
                raise RelaySessionRecoveryError(
                    "existing group session did not accept resume"
                )
            handle = str(
                (admitted[0]["run_id"] if admitted else None)
                or result.get("state_machine_run_id")
                or result.get("run_id")
                or ""
            )
            logger.info(
                "[task][harness][relay-resume] session_chat sent task=%s node=%s "
                "group=%s session=%s delivered=%s",
                node.task_id,
                node.node_id,
                group_id,
                session_id,
                result.get("delivered"),
            )
            return RelayResumeResult(
                channel="bcs_session",
                session_id=session_id,
                dispatch_handle=handle or None,
                message_id=str(admission["message_id"]) if admitted else None,
            )

        if not session_id:
            raise RelaySessionPreconditionError(
                "relay node has no existing session_id to resume"
            )
        if self._bot is None:
            raise RelaySessionRecoveryError(
                "relay resume has no OpenAPI Bot port for the existing session"
            )
        assignee = str(getattr(node.run_info, "assignee", "") or "")
        if not is_dispatchable_single_bot_assignee(assignee):
            raise RelaySessionPreconditionError(
                "relay node has no valid assignee for the existing session"
            )
        lifecycle_stage = str(props.get("lifecycle_stage") or "").strip()
        abort_run_id = str(abort_before_resume_run_id or "").strip()
        if abort_run_id:
            try:
                run = await self._bot.get_run(abort_run_id)
                status = str((run or {}).get("status") or "").upper()
                if status not in {"PENDING", "RUNNING"}:
                    logger.info(
                        "[task][harness][relay-resume] pre-abort skipped; run is "
                        "not active task=%s node=%s session=%s run=%s status=%s",
                        node.task_id,
                        node.node_id,
                        session_id,
                        abort_run_id,
                        status or "unknown",
                    )
                else:
                    await self._bot.cancel_run(abort_run_id)
                    logger.info(
                        "[task][harness][relay-resume] stale run aborted task=%s "
                        "node=%s session=%s run=%s status=%s",
                        node.task_id,
                        node.node_id,
                        session_id,
                        abort_run_id,
                        status,
                    )
            except Exception as exc:
                logger.error(
                    "[task][harness][relay-resume] pre-abort failed; continue resume "
                    "task=%s node=%s session=%s run=%s error=%s: %s",
                    node.task_id,
                    node.node_id,
                    session_id,
                    abort_run_id,
                    type(exc).__name__,
                    exc,
                )
        metadata: dict[str, Any] = {"session_id": session_id}
        if lifecycle_stage:
            metadata["bot_options"] = {"lifecycle_stage": lifecycle_stage}

        sent = await self._bot.send_message(
            bot_id=compose_bot_identity(assignee, props.get("assignee_owner_id")),
            message=relay_harness_resume_prompt(
                task_id=task_id,
                node_id=node_id,
                relay_token=relay_token,
                backend_url=backend_url,
            ),
            metadata=metadata,
        )
        logger.info(
            "[task][harness][relay-resume] openapi message sent task=%s node=%s "
            "assignee=%s session=%s run=%s",
            node.task_id,
            node.node_id,
            assignee,
            session_id,
            sent.run_id,
        )
        return RelayResumeResult(
            channel="openapi_bot_session",
            session_id=session_id,
            dispatch_handle=sent.run_id,
        )

    async def _resolve_group_bearer(
        self, group_id: str, node: TaskNode
    ) -> str | None:
        """Resolve an existing participant's BCS token without mutating identity.

        Prefer the persisted driver/manager fact, then the authoritative group's
        current driver.  No value means the transport will fail closed; the
        harness surfaces the failure instead of creating a replacement session.
        """
        props = getattr(node.run_info, "extend_props", {}) or {}
        candidate = str(
            props.get("bcs_driver_bot")
            or props.get("assignee_bcs_uuid")
            or getattr(node.run_info, "assignee", "")
            or ""
        ).strip()
        if candidate in ("", group_id):
            # The group detail carries the authoritative driver/manager bot.
            getter = getattr(self._bcs, "get_group", None)
            if getter is not None:
                group = await getter(group_id)
                if isinstance(group, dict):
                    candidate = str(
                        group.get("driver_bot")
                        or group.get("driver_bot_id")
                        or ""
                    ).strip()
        if not candidate or self._bot_tokens is None:
            return None
        token = self._bot_tokens.get_token(candidate)
        return str(token or "") or None
