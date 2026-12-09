"""Typed planner/worker proposal validation shared before journal admission."""

from ...errors import ContextCollabValidationError as Invalid


def validate_stage_proposal(proposal, modes):
    allowed = {"kind", "objective", "acceptance", "mode", "participants", "candidates"}
    if (
        type(proposal) is not dict
        or set(proposal) - allowed
        or proposal.get("kind", "stage") not in {"stage", "next"}
    ):
        raise Invalid("invalid typed Stage proposal fields")
    mode, objective, acceptance = (
        proposal.get("mode"),
        proposal.get("objective"),
        proposal.get("acceptance"),
    )
    if (
        type(mode) is not str
        or mode not in modes
        or type(objective) is not str
        or not objective.strip()
        or len(objective) > 262144
        or type(acceptance) is not list
        or not 1 <= len(acceptance) <= 100
        or any(type(v) is not str or not v.strip() or len(v) > 4096 for v in acceptance)
    ):
        raise Invalid("invalid typed Stage proposal")
    for name in ("participants", "candidates"):
        if name not in proposal:
            continue
        roster = proposal[name]
        if (
            type(roster) is not list
            or not 1 <= len(roster) <= 100
            or any(type(v) is not str or not v.strip() or len(v) > 256 for v in roster)
            or len(set(roster)) != len(roster)
        ):
            raise Invalid("invalid proposal Bot roster")
    if mode == "open" and ("participants" in proposal or "candidates" in proposal):
        raise Invalid("open proposal must use public recruitment")
    if (
        mode == "single"
        and "participants" in proposal
        and (len(proposal["participants"]) != 1 or "candidates" in proposal)
    ):
        raise Invalid("single proposal requires one assigned Bot or search candidates")
    if mode == "group" and ("participants" not in proposal or "candidates" in proposal):
        raise Invalid("group proposal requires an admitted roster")
