"""Authorization rows of ``/openapi/v1/bots/{bot_id}/config-manifest``.

One group, so it reads in one place: the stored document, its capability
report, its apply and apply reports, and the export that emits a document
describing an existing bot.

Read at MEMBER, write at ADMIN — the same split the channels rows make, and for
the same reason: reading how a bot is configured is part of working on it, while
replacing that configuration decides what the bot is. There is no reason a
collaborator who may read a bot's channels may not read its manifest, which is
why these are not OWNER_SCOPED like the startup script beside them.

No ``EDIT_LOCK`` on the document rows. The lock asks who holds the Bot's
*draft*, and a manifest is not drafted — one ``PUT`` replaces the whole
document, and the row it lands on is guarded by its own uniqueness key rather
than by a lease.

Export is a read of the same facts, so it takes the read bar with no lock. It is
addressed by ``POST`` because the request carries the caller's workspace
exclusions, and the table's shape audit treats every non-GET ``Check`` at MEMBER
as write-shaped until it says otherwise: ``explicit=True`` is that statement,
not a widening of the bar.
"""

from agentclaw.community.core.bot_collaborator.models import PermissionLevel

from .models_authorization import EDIT_LOCK, Authorization, Check

_MANIFEST = "/openapi/v1/bots/{bot_id}/config-manifest"

CONFIG_MANIFEST_AUTHORIZATION: dict[tuple[str, str], Authorization] = {
    ("GET", _MANIFEST): Check(PermissionLevel.MEMBER),
    ("GET", f"{_MANIFEST}/capabilities"): Check(PermissionLevel.MEMBER),
    ("PUT", _MANIFEST): Check(PermissionLevel.ADMIN),
    ("DELETE", _MANIFEST): Check(PermissionLevel.ADMIN),
    # Apply takes its own bar rather than the document group's: it rewrites a
    # bot's whole configuration, which is owner-level on its own terms, and it
    # is a broad mutation so it carries the lock. Decided on apply's shape, not
    # derived from the categories it touches. Three of the six are owner-only
    # through their own endpoints and a manifest must not be the way around
    # them — held per category by the dominance test in
    # ``test_config_manifest_apply_bars.py``, which is also where the full
    # reasoning lives (W10's spec, *Apply Declares Its Own Bars*).
    ("POST", f"{_MANIFEST}/apply"): Check(PermissionLevel.OWNER, EDIT_LOCK),
    # The reads sit at MEMBER beside the document read: reading how a bot is
    # configured is part of working on it, and a report carries no secret.
    ("GET", f"{_MANIFEST}/applies/{{apply_id}}"): Check(PermissionLevel.MEMBER),
    ("GET", f"{_MANIFEST}/last-apply"): Check(PermissionLevel.MEMBER),
    ("POST", f"{_MANIFEST}/export"): Check(PermissionLevel.MEMBER, explicit=True),
}