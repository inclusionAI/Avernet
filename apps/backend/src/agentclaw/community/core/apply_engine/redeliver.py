"""The closing step of a platform-managed teclaw apply (W8, plan K-5).

After every category has been written into platform state, the running
container — if there is one — is handed the whole artifact once, through the
same whole-artifact delivery every runtime edit on teclaw takes
(``TeclawDeviceSyncService.deliver_manifest_apply``, which recomposes for
the ``MANIFEST_APPLY`` occasion with the compiled participation, so only
declared file categories are platform-owned). A bot with no live binding is not an error: provisioning will
compose the first artifact from the state just written, which is the point of
the ``RECORD_APPLY_PROVISION`` sequence.

The device graph is reached through two thunks rather than imported: this
package does not depend on ``core.devices``, and the redeliver needs exactly
one resolve and one dispatch, which DI binds.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

from agentclaw.community.core.apply_engine.context import ApplyContext
from agentclaw.community.core.apply_engine.cli_tools.context import CliToolContext
from agentclaw.community.core.ports.manifest_delivery import (
    ManifestDeliveryReceipt,
    ManifestDeliveryStatus,
)
from agentclaw.community.log import get_logger

logger = get_logger()

#: ``(bot_id, owner_id) -> DeviceContext``, called positionally and
#: **synchronously** (the redeliver runs it on a worker thread). Raises the
#: ``not_bound`` exception type when the bot has no active binding::
#:
#:     resolve("bot_42", "usr_owner")   # -> a DeviceContext, or raises
#:
#: Typed ``Any`` on the device side because this package does not depend on
#: ``core.devices``; DI binds the real callable.
ResolveDeviceContext = Callable[[str, str], Any]
#: ``DeviceContext -> TeclawDeviceSyncService`` — the device dispatcher's
#: ``dispatch``, which answers the teclaw sync service for a teclaw device.
#: The redeliver then calls that service's ``deliver_manifest_apply()``::
#:
#:     dispatch(device).deliver_manifest_apply()
#:     # -> {"success": True} | {"success": False, "message": "..."}
DispatchDeviceSync = Callable[[Any], Any]


class TeclawRedeliver:
    """Deliver the whole artifact to the bot's running container, once.

    Satisfies :data:`~...delivery.Redeliver`: called with the apply's context
    and answering ``None`` on success or a report-safe note on failure::

        await redeliver(ctx)
        # -> None                       delivered, or no container to deliver to
        # -> "artifact could not be redelivered to the running container: <why>"

    Three outcomes, and only the third produces a note: the bot has no active
    binding (``None``, not an error), the delivery succeeded (``None``), or the
    sync service answered ``{"success": False, ...}``.

    Created by: the composition root, bound under :data:`~...delivery.Redeliver`.
    Consumed by: ``TeclawPlatformDelivery.finish`` and the management
    ``TeclawCliToolPort``.

    "Re-deliver" because the container already received an artifact when it
    was provisioned, and on every runtime edit since; after a manifest apply
    changed platform state, the same delivery is made again so the container
    catches up. A bot without a live container gets nothing, because
    provisioning composes the first artifact from the platform state itself.
    """

    def __init__(
        self,
        *,
        resolve: ResolveDeviceContext,
        dispatch: DispatchDeviceSync,
        not_bound: type[BaseException],
    ) -> None:
        self._resolve = resolve
        self._dispatch = dispatch
        self._not_bound = not_bound

    async def __call__(self, ctx: ApplyContext | CliToolContext) -> Optional[str]:
        try:
            device = await asyncio.to_thread(self._resolve, ctx.bot_id, ctx.owner_id)
        except self._not_bound:
            # No container yet: provisioning composes the first artifact.
            return None
        # Blocking HTTP to the container, off the event loop like every other
        # device write the materialisers make.
        result = await asyncio.to_thread(
            lambda: self._dispatch(device).deliver_manifest_apply(
                **(
                    {"artifact_categories": ctx.artifact_categories}
                    if isinstance(ctx, ApplyContext)
                    and ctx.artifact_categories is not None
                    else {}
                )
            )
        )
        if isinstance(result, dict) and result.get("success") is False:
            message = str(result.get("message") or "delivery failed")
            logger.warning(
                "[manifest_apply] redeliver failed: bot_id=%s apply_id=%s: %s",
                ctx.bot_id,
                ctx.apply_id,
                message,
            )
            return (
                f"artifact could not be redelivered to the running container: {message}"
            )
        return None

    async def deliver_with_receipt(self, ctx: ApplyContext) -> ManifestDeliveryReceipt:
        """Return evidence only when the device confirms the actual artifact."""
        try:
            device = await asyncio.to_thread(self._resolve, ctx.bot_id, ctx.owner_id)
        except self._not_bound:
            return ManifestDeliveryReceipt(status=ManifestDeliveryStatus.NOT_BOUND)
        service = self._dispatch(device)
        deliver = getattr(service, "deliver_manifest_apply_with_receipt", None)
        if not callable(deliver):
            # Older device implementations have no trustworthy MCP receipt.
            result = await asyncio.to_thread(
                service.deliver_manifest_apply,
                **(
                    {"artifact_categories": ctx.artifact_categories}
                    if ctx.artifact_categories is not None
                    else {}
                ),
            )
            if isinstance(result, dict) and result.get("success") is False:
                return ManifestDeliveryReceipt(
                    status=ManifestDeliveryStatus.FAILED,
                    note=f"artifact could not be redelivered to the running container: {result.get('message') or 'delivery failed'}",
                )
            return ManifestDeliveryReceipt()
        result = await asyncio.to_thread(
            deliver,
            **(
                {"artifact_categories": ctx.artifact_categories}
                if ctx.artifact_categories is not None
                else {}
            ),
        )
        if not isinstance(result, ManifestDeliveryReceipt):
            return ManifestDeliveryReceipt()
        if result.note:
            return ManifestDeliveryReceipt(
                status=ManifestDeliveryStatus.FAILED,
                note=f"artifact could not be redelivered to the running container: {result.note}",
            )
        return result


__all__ = ["DispatchDeviceSync", "ResolveDeviceContext", "TeclawRedeliver"]
