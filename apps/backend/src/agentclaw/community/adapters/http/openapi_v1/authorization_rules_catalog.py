"""Authorization for the catalogs and Bot-scoped CLI catalog consumption."""

from agentclaw.community.core.bot_collaborator.models import PermissionLevel

from .models_authorization import EDIT_LOCK, Authorization, Check, NoCheck


CATALOG_AUTHORIZATION: dict[tuple[str, str], Authorization] = {
    ("GET", "/openapi/v1/bots/catalog/discover"): NoCheck("tenant-identical catalogue"),
    ("GET", "/openapi/v1/bots/catalog/search"): NoCheck("tenant-identical catalogue"),
    ("GET", "/openapi/v1/bots/catalog/profile/{bot_uuid}"): NoCheck(
        "tenant-identical catalogue: the profile is readable exactly when BCS returns the bot for this bot_uuid (catalog membership is itself the authorization decision; a bot outside the caller catalog 404s)"
    ),
    ("POST", "/openapi/v1/bots/market/skills"): NoCheck("tenant-identical marketplace"),
    ("GET", "/openapi/v1/bots/market/clis"): NoCheck("tenant-identical marketplace"),
    ("GET", "/openapi/v1/bots/market/clis/availability"): NoCheck("reads visibility for the verified caller"),
    ("GET", "/openapi/v1/bots/market/clis/{cli_code}"): NoCheck("tenant-identical marketplace"),
    ("GET", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis"): Check(
        PermissionLevel.MEMBER,
    ),
    ("PUT", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis/{cli_code}"): Check(
        PermissionLevel.MEMBER, EDIT_LOCK, explicit=True,
    ),
    ("DELETE", "/openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis/{cli_code}"): Check(
        PermissionLevel.MEMBER, EDIT_LOCK, explicit=True,
    ),
    ("POST", "/openapi/v1/bots/{bot_id}/clis/{cli_code}/retry"): Check(
        PermissionLevel.OWNER, EDIT_LOCK,
    ),
}
