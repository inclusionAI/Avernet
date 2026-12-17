use crate::BcsMessageFlow;
use bcs_domain::{
    a2a::{ChatGatewayConfig, ChatRoute, FrozenGateway},
    a2a_auth::CHAT_GATEWAY,
    message_delivery::{DeliveryFlowKind, PersistedMessageDelivery},
};
use bcs_service_api::{BotDeliveryTarget, BotRunTransportOwner, ServiceError, ServiceResult};
use serde::{Deserialize, Serialize};
use std::sync::Arc;

#[derive(Clone)]
pub(crate) struct ChatRouting {
    pub policy: Arc<dyn bcs_service_api::ChatA2aGrayPolicyPort>,
    pub gateway: ChatGatewayConfig,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct FrozenChatRoute {
    owner: BotRunTransportOwner,
    #[serde(skip_serializing_if = "Option::is_none")]
    gateway: Option<FrozenGateway>,
}

impl FrozenChatRoute {
    pub(crate) fn capture(target: &BotDeliveryTarget) -> Self {
        let gateway = match target {
            BotDeliveryTarget::A2a { interface, card_revision, credential_kind, extensions, .. }
                if credential_kind == CHAT_GATEWAY => Some(FrozenGateway {
                    interface: interface.clone(), card_revision: *card_revision,
                    extensions: extensions.iter().map(|item| item.uri.clone()).collect(),
                }),
            _ => None,
        };
        Self { owner: BotRunTransportOwner::from_target(target), gateway }
    }
}

impl BcsMessageFlow {
    pub(crate) fn chat_gateway(&self) -> Option<&ChatGatewayConfig> {
        self.direct_chat.as_ref()?.routing.as_ref().map(|routing| &routing.gateway)
    }

    pub(crate) async fn resolve_group_target(&self, bot_id: &str, caller: bool) -> ServiceResult<BotDeliveryTarget> {
        if !caller && self.chat_gateway().is_some() {
            self.registry.resolve_chat_target(bot_id, &ChatRoute::Legacy, "").await
        } else {
            self.registry.resolve_delivery_target(bot_id).await
        }
    }

    async fn restore_chat_target(&self, bot_id: &str, frozen: FrozenChatRoute, abort: bool) -> ServiceResult<BotDeliveryTarget> {
        let conflict = || ServiceError::Conflict("original chat route unavailable".into());
        let config = self.chat_gateway().ok_or_else(conflict)?;
        let gateway_expected = frozen.gateway.is_some();
        let route = match frozen.gateway {
            Some(gateway) => {
                if !config.accepts_interface(bot_id, &gateway.interface) {
                    return Err(conflict());
                }
                if abort {
                    ChatRoute::GatewayCancel { url: config.endpoint(bot_id) }
                } else {
                    ChatRoute::FrozenGateway(gateway)
                }
            }
            None => ChatRoute::Legacy,
        };
        let target = self.registry.resolve_chat_target(bot_id, &route, "").await?;
        if BotRunTransportOwner::from_target(&target) != frozen.owner
            || matches!(&target, BotDeliveryTarget::A2a { credential_kind, interface, bot_id: selected, .. }
                if !gateway_expected || credential_kind != CHAT_GATEWAY || selected != bot_id
                    || !config.accepts_interface(bot_id, interface))
        {
            return Err(conflict());
        }
        Ok(target)
    }

    pub(crate) async fn resolve_queued_target(
        &self, row: &PersistedMessageDelivery, abort: bool,
    ) -> ServiceResult<BotDeliveryTarget> {
        let bot_id = &row.target_bot_id;
        if matches!(row.flow_kind, DeliveryFlowKind::DirectA2a | DeliveryFlowKind::Group)
            && (row.semantic_projection_json["version"] == 2) != row.semantic_projection_json.get("chat_route").is_some()
        {
            return Err(ServiceError::Conflict("invalid chat route version".into()));
        }
        if let Some(value) = row.semantic_projection_json.get("chat_route") {
            let route: FrozenChatRoute = serde_json::from_value(value.clone())?;
            if !matches!(row.flow_kind, DeliveryFlowKind::DirectA2a | DeliveryFlowKind::Group)
                || (route.gateway.is_some() && (row.flow_kind != DeliveryFlowKind::DirectA2a || !row.group_id.is_empty()))
            {
                return Err(ServiceError::Conflict("invalid chat route scope".into()));
            }
            return self.restore_chat_target(bot_id, route, abort).await;
        }
        let target = if abort {
            self.registry.resolve_abort_target(bot_id).await?
        } else {
            self.registry.resolve_delivery_target(bot_id).await?
        };
        if matches!(target, BotDeliveryTarget::A2a { .. }) {
            return Err(ServiceError::Conflict("missing original chat gateway route".into()));
        }
        Ok(target)
    }

    pub(crate) async fn resolve_prepared_target(
        &self, bot_id: &str, target: &BotDeliveryTarget,
    ) -> ServiceResult<BotDeliveryTarget> {
        if matches!(target, BotDeliveryTarget::A2a { credential_kind, .. } if credential_kind != CHAT_GATEWAY) {
            return Err(ServiceError::Conflict("unsupported A2A delivery target".into()));
        }
        if self.chat_gateway().is_none() && !matches!(target, BotDeliveryTarget::A2a { .. }) {
            return self.registry.resolve_delivery_target(bot_id).await;
        }
        self.restore_chat_target(bot_id, FrozenChatRoute::capture(target), false).await
    }
}
