//! Scene selection for ordinary chat sends, including persisted queue rows.
use bcs_domain::message_delivery::{DeliveryFlowKind, PersistedMessageDelivery};
use bcs_service_api::{A2aGrayScene, BotDeliveryTarget, DeliveryType};

pub(crate) fn direct_scene(client: Option<&str>) -> Option<A2aGrayScene> {
    client.filter(|name| name.starts_with("bcs-cli")).map(|_| A2aGrayScene::DirectA2a)
}

/// Protected Caller requests require their Provider credential and cannot move to an SDK stream.
pub(crate) fn group_scene(kind: DeliveryType, needs_provider: bool) -> Option<A2aGrayScene> {
    (kind == DeliveryType::Send && !needs_provider).then_some(A2aGrayScene::Group)
}

pub(crate) fn queued_scene(row: &PersistedMessageDelivery, has_attachments: bool) -> Option<A2aGrayScene> {
    let projection = &row.semantic_projection_json;
    match row.flow_kind {
        DeliveryFlowKind::Group => group_scene(row.state.kind, has_attachments || projection.get("caller_required").is_some()
            || projection.get("caller_execution").is_some_and(|v| !v.is_null())),
        DeliveryFlowKind::DirectA2a => direct_scene(projection.get("client").and_then(|v| v.as_str())),
        _ => None,
    }
}

pub(crate) fn receives_recipient_tags(target: &BotDeliveryTarget) -> bool {
    matches!(target, BotDeliveryTarget::HttpProvider { .. } | BotDeliveryTarget::A2aSdk { .. })
}

pub(crate) fn web_scene(cmd: &bcs_service_api::WebSendCommand, kind: DeliveryType) -> Option<A2aGrayScene> {
    group_scene(kind, cmd.caller_execution.is_some() || cmd.attachments.as_deref().is_some_and(|a| !a.is_empty()))
}

pub(crate) fn frame_has_attachments(frame: &bcs_protocol::BcsFrame) -> bool {
    matches!(frame, bcs_protocol::BcsFrame::Request(request) if request.params.as_ref()
        .and_then(|p| p.get("attachments")).and_then(|v| v.as_array()).is_some_and(|v| !v.is_empty()))
}
