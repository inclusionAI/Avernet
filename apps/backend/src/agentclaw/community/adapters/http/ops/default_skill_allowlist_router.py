"""Operator routes for managing Default Skill rollout."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field

from agentclaw.community.adapters.http.auth.dependencies import require_operator
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.api.default_skill_allowlist_ops import (
    AllowlistEdit,
    DefaultSkillAllowlistOpsError,
    DefaultSkillAllowlistOpsProtocol,
)
from agentclaw.community.di import Injected


router = APIRouter(
    prefix="/api/ops/default-skill-allowlist", tags=["default-skill-allowlist"]
)
Operator = Annotated[AuthenticatedUser, Depends(require_operator)]
SkillId = Annotated[int, Path(ge=1, le=2**64 - 1)]
Revision = Annotated[int, Field(ge=0, strict=True)]


class ReplaceAllowlist(BaseModel):
    staff_ids: tuple[str, ...]
    expected_revision: Revision
    force_existing_default: bool = False


class PatchAllowlist(BaseModel):
    add_staff_ids: tuple[str, ...] = ()
    remove_staff_ids: tuple[str, ...] = ()
    expected_revision: Revision


def _edit(
    service: DefaultSkillAllowlistOpsProtocol,
    command: AllowlistEdit,
    user: AuthenticatedUser,
):
    try:
        return service.edit(command, actor_id=user.staffId)
    except DefaultSkillAllowlistOpsError as error:
        status = {
            "SKILL_NOT_FOUND": 404,
            "RULE_NOT_FOUND": 404,
            "REVISION_CONFLICT": 409,
            "ALLOWLIST_DISABLED": 409,
            "EXISTING_DEFAULT_INSTALLATIONS": 409,
            "UNKNOWN_INSTALLATIONS": 409,
        }.get(error.code, 400)
        detail = {"code": error.code}
        if error.code == "ALLOWLIST_DISABLED":
            detail["message"] = "Default Skill allowlist configuration is disabled"
        if error.affected_bots is not None:
            detail["affected_bots"] = error.affected_bots
        raise HTTPException(status_code=status, detail=detail) from error


@router.get("")
def list_rules(
    _: Operator,
    service: DefaultSkillAllowlistOpsProtocol = Injected(
        DefaultSkillAllowlistOpsProtocol
    ),
):
    return service.list_rules()


@router.put("/{skill_id}")
def put_rule(
    skill_id: SkillId,
    request: ReplaceAllowlist,
    user: Operator,
    service: DefaultSkillAllowlistOpsProtocol = Injected(
        DefaultSkillAllowlistOpsProtocol
    ),
):
    return _edit(
        service,
        AllowlistEdit(
            "put",
            skill_id,
            request.expected_revision,
            request.staff_ids,
            force_existing_default=request.force_existing_default,
        ),
        user,
    )


@router.patch("/{skill_id}/staffs")
def patch_rule(
    skill_id: SkillId,
    request: PatchAllowlist,
    user: Operator,
    service: DefaultSkillAllowlistOpsProtocol = Injected(
        DefaultSkillAllowlistOpsProtocol
    ),
):
    return _edit(
        service,
        AllowlistEdit(
            "patch",
            skill_id,
            request.expected_revision,
            request.add_staff_ids,
            request.remove_staff_ids,
        ),
        user,
    )


@router.delete("/{skill_id}")
def delete_rule(
    skill_id: SkillId,
    expected_revision: Annotated[int, Query(ge=0)],
    user: Operator,
    service: DefaultSkillAllowlistOpsProtocol = Injected(
        DefaultSkillAllowlistOpsProtocol
    ),
):
    return _edit(service, AllowlistEdit("delete", skill_id, expected_revision), user)
