"""Legacy BCN bindings, addressed through the authorized Bot's stable identity."""

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from agentclaw.community.core.bot_management.bot_service_protocol import (
    BotServiceProtocol,
)
from agentclaw.community.core.channel.bcn_channel_service_protocol import (
    BcnBinding,
    BcnBindings,
)
from agentclaw.community.core.channel.channel_service_protocol import (
    ChannelServiceProtocol,
)
from agentclaw.community.core.channel.errors import (
    ChannelBindingConflictError,
    ChannelBindingTarget,
    ChannelNotFoundError,
    ChannelSyncError,
)
from agentclaw.community.plugin_api.http_client import (
    HttpClient,
    HttpClientRequestError,
)

_BASE = "/channels/bindings"
_SAFE_CONFIG = {
    "robot_code",
    "client_id",
    "forward_sender_identity",
    "final_display",
    "send_mode",
}


def _conflicting_target(payload: object) -> ChannelBindingTarget | None:
    """Allow only the authorized projection from the legacy BCN create route."""
    if not isinstance(payload, dict) or payload.get("code") != "conflict":
        return None
    params = payload.get("params")
    target = params.get("conflicting_target") if isinstance(params, dict) else None
    if not isinstance(target, dict):
        return None
    kind, identifier, name = target.get("type"), target.get("id"), target.get("name")
    if kind not in ("bot", "group"):
        return None
    if not isinstance(identifier, str) or not identifier.strip():
        return None
    if name is not None and not isinstance(name, str):
        return None
    return ChannelBindingTarget(kind, identifier, (name or "").strip() or None)


class BcnChannelService:
    def __init__(
        self,
        http: HttpClient,
        bots: BotServiceProtocol,
        channels: ChannelServiceProtocol,
        callback_url: str,
    ) -> None:
        self._http, self._bots, self._channels = http, bots, channels
        self._callback_url = callback_url

    def _request(
        self, method: str, path: str, headers: Mapping[str, str], **kwargs: Any
    ) -> Any:
        # Same identity propagation as Human-to-Bot friendship admission. Never
        # store user credentials in this singleton or substitute an admin token.
        auth = {
            k: v
            for k, v in headers.items()
            if k.lower()
            in {
                "cookie",
                "authorization",
                "x-request-id",
                "x-trace-id",
            }
        }
        try:
            response = getattr(self._http, method)(
                path, headers=auth, timeout=10.0, **kwargs
            )
        except HttpClientRequestError as exc:
            raise ChannelSyncError("BCN channel request unavailable") from exc
        if response.status_code == 409:
            target = None
            if method == "post" and path == _BASE:
                try:
                    target = _conflicting_target(response.json())
                except ValueError:
                    pass  # Older or non-JSON conflict responses still mean 409.
            raise ChannelBindingConflictError(
                "BCN binding already exists", target=target
            )
        if response.status_code == 404:
            raise ChannelNotFoundError("BCN binding not found")
        if not 200 <= response.status_code < 300:
            raise ChannelSyncError("BCN channel request failed")
        try:
            return response.json()
        except ValueError as exc:
            raise ChannelSyncError("Invalid BCN channel response") from exc

    def _target(self, bot_id: str, owner_id: str) -> str:
        bot = self._bots.get_bot_by_address(bot_id, owner_id)
        identity = str(bot.get("entity_id") or bot.get("owner_id") or owner_id)
        return f"{bot_id}:{identity}"

    @staticmethod
    def _binding(
        item: dict[str, Any], targets: set[str], managed: dict[str, int]
    ) -> BcnBinding:
        if not isinstance(item, dict) or not isinstance(item.get("target"), dict):
            raise ChannelSyncError("Invalid BCN binding")
        bot_target = item["target"].get("bot")
        target = bot_target.get("bot_id") if isinstance(bot_target, dict) else None
        if (
            not isinstance(target, str)
            or target not in targets
            or item.get("channel_type") != "dingtalk"
            or not item.get("id")
            or item.get("status") not in {"active", "disabled"}
        ):
            raise ChannelSyncError("BCN returned a binding outside the addressed Bot")
        raw = item.get("config") or {}
        if not isinstance(raw, dict):
            raise ChannelSyncError("Invalid BCN binding config")
        # Explicit projection: never expose client_secret, even if the provider
        # accidentally returns it unredacted. No fabricated credentials/metrics.
        config = {key: raw[key] for key in _SAFE_CONFIG if key in raw}
        mode = config.get("send_mode")
        if isinstance(mode, dict):
            config["send_mode"] = {
                key: mode[key]
                for key in (
                    "mode",
                    "message_type",
                    "card_template_id",
                    "fallback_message_type",
                )
                if key in mode
            }
        return BcnBinding(
            id=str(item["id"]),
            target_id=target,
            account_ref=str(item.get("account_ref") or ""),
            env=str(item.get("env") or ""),
            status=str(item.get("status") or ""),
            config=config,
            created_at=item.get("created_at"),
            managed_channel_id=managed.get(str(item["id"])),
        )

    def list_bindings(
        self, bot_id: str, owner_id: str, headers: Mapping[str, str]
    ) -> BcnBindings:
        target = self._target(bot_id, owner_id)
        records = self._channels.list_channels(
            type="dingding", identity_id=owner_id, bind_bot_id=bot_id
        )
        scoped = [
            r
            for r in records
            if r.bind_bot_id == bot_id
            and not r.deleted
            and r.identity_id in {owner_id, target.rsplit(":", 1)[1]}
            and r.stage in (None, "", "draft")
            and r.config.get("binding_mode") == "bcn_gateway"
        ]
        managed = {
            str(r.config["bcs_binding_id"]): r.id
            for r in scoped
            if r.config.get("bcs_binding_id")
        }
        items: dict[str, BcnBinding] = {}
        # Two exact bounded queries; never scan all BCN bindings. Keep the
        # legacy composite target as the creation target to match the old UI.
        targets = {target, bot_id}
        addresses = (target, bot_id) if managed else (target,)
        for address in addresses:
            payload = self._request(
                "get",
                f"{_BASE}/by-target",
                headers,
                params={
                    "target_type": "bot",
                    "target_id": address,
                    "channel_type": "dingtalk",
                },
            )
            if not isinstance(payload, dict) or not isinstance(
                payload.get("items"), list
            ):
                raise ChannelSyncError("Invalid BCN channel list")
            for item in payload["items"]:
                binding = self._binding(item, targets, managed)
                # Bare Bot IDs carry no Owner identity (`default` in particular
                # is shared). Require a scoped Backend link, not an assumption
                # that a product Bot ID is globally unique.
                if address == bot_id and binding.id not in managed:
                    continue
                items[binding.id] = binding
        # Previously created Backend-only drafts have no remote binding. Keep
        # them visible as unbound configurations, not falsely active BCN routes.
        for row in scoped:
            if str(row.config.get("bcs_binding_id") or "") not in items:
                mode = {"mode": "normal"}
                if row.config.get("enable_streaming_cards"):
                    mode = {
                        "mode": "streaming_card",
                        "card_template_id": row.config.get("card_template_id") or "",
                    }
                key = str(row.config.get("bcs_binding_id") or f"backend-row:{row.id}")
                items[key] = BcnBinding(
                    id=key,
                    target_id=bot_id,
                    account_ref=str(row.config.get("robot_code") or ""),
                    env=row.env,
                    status="binding_missing"
                    if row.config.get("bcs_binding_id")
                    else "unbound",
                    managed_channel_id=row.id,
                    created_at=row.gmt_create.isoformat() if row.gmt_create else None,
                    config={
                        "client_id": row.config.get("client_id") or "",
                        "send_mode": mode,
                        "robot_code": row.config.get("robot_code") or "",
                        "forward_sender_identity": bool(
                            row.config.get("forward_sender_identity", False)
                        ),
                        "final_display": row.config.get("final_display", "merged"),
                    },
                )
        return BcnBindings(
            items=list(items.values()),
            target_id=target,
            callback_url=self._callback_url,
        )

    def create_binding(
        self,
        bot_id: str,
        owner_id: str,
        config: dict[str, Any],
        headers: Mapping[str, str],
    ) -> BcnBinding:
        target = self._target(bot_id, owner_id)
        payload = self._request(
            "post",
            _BASE,
            headers,
            json={
                "channel_type": "dingtalk",
                "account_ref": config["robot_code"],
                "target": {"bot": {"bot_id": target}},
                "group_chat_scope": "per_sender",
                "outbound_visibility": "full_transcript",
                "config": config,
            },
        )
        return self._binding(payload, {target}, {})

    def delete_binding(
        self,
        bot_id: str,
        owner_id: str,
        binding_id: str,
        headers: Mapping[str, str],
    ) -> None:
        listing = self.list_bindings(bot_id, owner_id, headers)
        binding = next((item for item in listing.items if item.id == binding_id), None)
        if binding is None:
            raise ChannelNotFoundError("BCN binding is outside the addressed Bot")
        if binding.status in {"unbound", "binding_missing"}:
            self._channels.delete(binding.managed_channel_id)
            return
        try:
            self._request("delete", f"{_BASE}/{quote(binding_id, safe='')}", headers)
        except ChannelNotFoundError:
            # The authoritative scoped list already verified this binding.
            # Concurrent deletion is idempotent, not a reason to retain its row.
            pass
        # Backend-managed projections must not resurrect the removed binding.
        # Persist failure remains an error; never report successful local cleanup.
        if binding.managed_channel_id is not None:
            self._channels.delete(binding.managed_channel_id)
