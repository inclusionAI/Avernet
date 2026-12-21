"""Typed HTTP contract for dispatching a Relay successor."""

from __future__ import annotations

from datetime import datetime
import re
from agentclaw.community.core.task.task_context.session_link import handoff_entry_url as _handoff_entry_url

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TaskDispatchRequestDTO(BaseModel):
    """Dispatch a persisted Relay successor from its current origin generation."""

    model_config = ConfigDict(extra="ignore")

    task_id: str = Field(min_length=1)
    target_node_id: str = Field(min_length=1)
    origin_node_id: str = Field(min_length=1)
    relay_token: str = Field(min_length=1)

    @field_validator(
        "task_id", "target_node_id", "origin_node_id", "relay_token", mode="after"
    )
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must be a non-empty string")
        return value


class RelayHandoffDisplayDTO(BaseModel):
    """User-facing handoff facts derived by the Backend after real delivery."""

    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1)
    collaborator_name: str | None = None
    entry_url: str | None = None


class TaskDispatchResultDTO(BaseModel):
    """Minimal dispatch response; the authoritative ``TaskNode`` stays internal."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    node_id: str = Field(min_length=1)
    handoff_display: RelayHandoffDisplayDTO | None = None

def _target_collaborator_name(delivered, planned) -> str | None:
    for node in (delivered, planned):
        props = getattr(getattr(node, "run_info", None), "extend_props", None) or {}
        name = str(props.get("assignee_name") or "").strip()
        if name:
            return name
        group_name = str(props.get("group_name") or "").strip()
        if group_name:
            return group_name
        formation = props.get("pending_group_formation")
        if isinstance(formation, dict):
            group_name = str(formation.get("group_name") or "").strip()
            if group_name:
                return group_name
    return None


_HANDOFF_ASSIGNEE_NOTE = re.compile(r"[（(][^（）()]*承接[）)]$")


def _display_subject(raw_subject: str) -> str:
    """Remove display-only assignee notes while preserving the business topic."""
    return _HANDOFF_ASSIGNEE_NOTE.sub("", raw_subject).strip()


def build_dispatch_handoff_display(
    delivered, planned, graph, frontend_url: str
) -> RelayHandoffDisplayDTO:
    """Build the single display projection for a successfully dispatched successor."""
    subject = "Relay handoff"
    for node in (delivered, planned):
        context = getattr(getattr(node, "task_spec", None), "context", None)
        title = str(getattr(context, "title", "") or "").strip()
        if title:
            subject = title
            break
        task_id = str(getattr(node, "task_id", "") or "").strip()
        if task_id:
            subject = task_id
    return RelayHandoffDisplayDTO(
        subject=f"{datetime.now().strftime('%m%d')}:{_display_subject(subject)}",
        collaborator_name=_target_collaborator_name(delivered, planned),
        entry_url=_handoff_entry_url(delivered, planned, graph, frontend_url),
    )
