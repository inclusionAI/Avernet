"""Routine admission and authorization, composed into the public inventories."""

from agentclaw.community.core.bot_collaborator.models import PermissionLevel

from .admission_modes import AdmissionMode
from .models_authorization import EDIT_LOCK, Authorization, Check, NoCheck

AUTHORIZATION: dict[tuple[str, str], Authorization] = {
    # Routines are scheduled bot behaviour: reading them (and the run log) is
    # member work, defining and reshaping them is ADMIN behind the lock, and
    # firing one is an operational command — MEMBER behind the lock, the bar
    # the lifecycle commands take.
    ("GET", "/openapi/v1/bots/{bot_id}/routines"): Check(PermissionLevel.MEMBER),
    ("POST", "/openapi/v1/bots/{bot_id}/routines"): Check(
        PermissionLevel.ADMIN, EDIT_LOCK
    ),
    ("DELETE", "/openapi/v1/bots/{bot_id}/routines/{routine_id}"): Check(
        PermissionLevel.ADMIN, EDIT_LOCK
    ),
    ("GET", "/openapi/v1/bots/{bot_id}/routines/{routine_id}"): Check(
        PermissionLevel.MEMBER
    ),
    ("PATCH", "/openapi/v1/bots/{bot_id}/routines/{routine_id}"): Check(
        PermissionLevel.ADMIN, EDIT_LOCK
    ),
    ("POST", "/openapi/v1/bots/{bot_id}/routines/{routine_id}/run"): Check(
        PermissionLevel.MEMBER, EDIT_LOCK, explicit=True
    ),
    ("GET", "/openapi/v1/bots/{bot_id}/routines/{routine_id}/runs"): Check(
        PermissionLevel.MEMBER
    ),
    ("GET", "/openapi/v1/bots/routines/all"): NoCheck(
        "a collection, not one addressed bot"
    ),
}

ADMISSION: dict[tuple[str, str], AdmissionMode] = {
    # routines — query ``bot_id``, except the create, which carries it in the
    # path, so the shared dependency checks it like every other operation.
    (
        "GET",
        "/openapi/v1/bots/{bot_id}/routines",
    ): AdmissionMode.GRANT_CHECKED_ADDRESSED_BOT,
    (
        "POST",
        "/openapi/v1/bots/{bot_id}/routines",
    ): AdmissionMode.GRANT_CHECKED_ADDRESSED_BOT,
    # The owner-level aggregate lists the named user's fleet, not one bot —
    # gated on a live delegation like the ceiling (see owner_router).
    ("GET", "/openapi/v1/bots/routines/all"): AdmissionMode.USER_GATED,
    (
        "GET",
        "/openapi/v1/bots/{bot_id}/routines/{routine_id}",
    ): AdmissionMode.GRANT_CHECKED_ADDRESSED_BOT,
    (
        "PATCH",
        "/openapi/v1/bots/{bot_id}/routines/{routine_id}",
    ): AdmissionMode.GRANT_CHECKED_ADDRESSED_BOT,
    (
        "DELETE",
        "/openapi/v1/bots/{bot_id}/routines/{routine_id}",
    ): AdmissionMode.GRANT_CHECKED_ADDRESSED_BOT,
    (
        "POST",
        "/openapi/v1/bots/{bot_id}/routines/{routine_id}/run",
    ): AdmissionMode.GRANT_CHECKED_ADDRESSED_BOT,
    (
        "GET",
        "/openapi/v1/bots/{bot_id}/routines/{routine_id}/runs",
    ): AdmissionMode.GRANT_CHECKED_ADDRESSED_BOT,
}
