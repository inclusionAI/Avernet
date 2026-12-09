"""Authenticated super-admin Bot retirement; deliberately separate from product APIs."""
from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field

from agentclaw.community.adapters.http.auth.dependencies import require_super_admin
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.api.bot_retirement import BotRetirementProtocol
from agentclaw.community.core.service_bot.errors import BotRetirementError
from agentclaw.community.di import Injected

router = APIRouter(prefix="/bot-retirements", tags=["system-bot-retirement"])


class RetirementRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    bot_id: str = Field(min_length=1, max_length=1024)
    owner_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=1000)
    delete_after_offline: bool = Field(
        default=False, strict=True,
        description="Service Bots: explicitly true to delete after offline; personal Bots always delete.",
    )


class RetirementResponse(BaseModel):
    operation_id: int
    status: str
    bot_id: str
    owner_id: str
    actor_id: str
    reason: str
    delete_after_offline: bool | None
    error: str | None


@router.post("", status_code=202, response_model=RetirementResponse)
def retire_bot(
    body: RetirementRequest,
    user: AuthenticatedUser = Depends(require_super_admin),  # COSEC: only configured SSO admins.
    service: BotRetirementProtocol = Injected(BotRetirementProtocol),
) -> dict:
    """Accept service offline (optionally delete) or personal logical deletion.

    Synchronous DB work runs in the bounded HTTP worker pool. Destructive work
    is durable and runs in the existing queue, never on the request event loop.
    """
    try:
        return service.submit(actor_id=user.staffId, **body.model_dump())
    except BotRetirementError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None


@router.get("/{operation_id}", response_model=RetirementResponse)
def retirement_status(
    operation_id: int = Path(ge=1),
    user: AuthenticatedUser = Depends(require_super_admin),  # COSEC: operations contain cross-owner data.
    service: BotRetirementProtocol = Injected(BotRetirementProtocol),
) -> dict:
    try:
        return service.status(actor_id=user.staffId, operation_id=operation_id)
    except BotRetirementError as exc:
        raise HTTPException(exc.status_code, str(exc)) from None
