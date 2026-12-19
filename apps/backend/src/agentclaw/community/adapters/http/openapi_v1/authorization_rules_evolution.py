"""Bot membership for reads, explicit membership for writes; Run writes also check ADMIN."""

from agentclaw.community.core.bot_collaborator.models import PermissionLevel

from .admission_modes import AdmissionMode
from .models_authorization import EDIT_LOCK, Check

BASE = "/openapi/v1/bots/{bot_id}/evolution"
OPERATIONS = (
    ("GET", "/bindings"),
    ("PUT", "/bindings"),
    ("POST", "/runs"),
    ("GET", "/runs"),
    ("GET", "/runs/{run_id}"),
    ("POST", "/runs/{run_id}:cancel"),
    ("POST", "/runs/{run_id}/review"),
    ("GET", "/runs/{run_id}/candidates"),
    ("GET", "/runs/{run_id}/evidence"),
    ("GET", "/runs/{run_id}/strategy-output"),
    ("GET", "/strategies"),
    ("GET", "/evaluators"),
)
AUTHORIZATION = {
    (method, BASE + suffix): Check(
        PermissionLevel.MEMBER,
        explicit=method != "GET",
    )
    for method, suffix in OPERATIONS
}
AUTHORIZATION[("POST", BASE + "/runs/{run_id}/review")] = Check(PermissionLevel.OWNER, EDIT_LOCK, explicit=True)
ADMISSION = {
    (method, BASE + suffix): AdmissionMode.GRANT_CHECKED_ADDRESSED_BOT
    for method, suffix in OPERATIONS
}
