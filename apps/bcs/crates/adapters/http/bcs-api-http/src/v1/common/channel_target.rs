use bcs_domain::{ActorKind, BindingTarget};
use bcs_service_api::application::bot_query::{BotDetailCommand, BotQueryService};
use bcs_service_api::application::v1::{AuthenticatedCaller, GetGroup, GroupDetail, GroupService};
use serde::Serialize;

/// The only fields shared by the legacy and V1 binding-conflict responses.
#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct VisibleBindingTarget {
    #[serde(rename = "type")]
    kind: &'static str,
    id: String,
    name: Option<String>,
}

/// Denied, missing or slow reads never expose a raw target or mask the 409.
pub async fn visible_binding_target(
    bots: Option<&dyn BotQueryService>,
    groups: Option<&dyn GroupService>,
    caller: AuthenticatedCaller,
    target: BindingTarget,
) -> Option<VisibleBindingTarget> {
    let lookup = async {
        let user = caller.user.as_ref()?;
        let (kind, id, name) = match target {
            BindingTarget::Bot { bot_id } => {
                let bot = bots?.get_bot(BotDetailCommand {
                    caller_actor_id: Some(format!("human_{}", user.id)),
                    bot_id: bot_id.clone(),
                }).await.ok()?;
                if bot.bot_uuid != bot_id || bot.actor_kind != ActorKind::Bot {
                    return None;
                }
                ("bot", bot_id, bot.capabilities.name)
            }
            BindingTarget::Group { group_id } => {
                let group = groups?.get(GetGroup {
                    caller,
                    group_id: group_id.clone(),
                }).await.ok()?;
                let GroupDetail::Collaboration(group) = group else { return None };
                if group.group_id != group_id {
                    return None;
                }
                ("group", group_id, group.name)
            }
        };
        Some(VisibleBindingTarget { kind, id, name })
    };
    tokio::time::timeout(std::time::Duration::from_secs(2), lookup).await.ok().flatten()
}
