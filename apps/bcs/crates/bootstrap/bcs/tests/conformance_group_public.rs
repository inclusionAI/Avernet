//! Exercise public contracts against the mounted host's concrete directory and StoreTaskReader.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "contract assertions"
)]
#[path = "worker_runtime/group_story.rs"]
mod group_story;
use bcs_dist_model::*;
use bcs_service_api::application::{
    dist_gateway::*,
    principal::{BotActor, CallerContext},
};
use bcs_test_support::contract::distributed::group_public::*;
use serde_json::json;
use std::{sync::Arc, time::Duration};
#[tokio::test]
async fn conformance_group_gateway_discovery_and_listing() {
    let (host, _) = group_story::GroupHost::start().await.unwrap();
    let roles = &host.assembly.roles;
    let reader: &Arc<bcs_dist_gateway_store::StoreTaskReader> = &roles.reader;
    let gateway = bcs_app_dist_gateway::GroupGateway::new(
        roles.gateway.clone(),
        roles.policy.clone(),
        reader.clone(),
        roles.shards[0],
    );
    let discovery = bcs_app_dist_gateway::GroupDiscovery::new(
        roles.directory.clone(),
        roles.policy.clone(),
        Default::default(),
    );
    let scope = TaskScope {
        tenant: TenantId("test".into()),
        principal: PrincipalId("bot:caller".into()),
    };
    let caller = GatewayCaller {
        tenant: scope.tenant.clone(),
        caller: CallerContext::Bot(BotActor {
            bot_uuid: "caller".into(),
        }),
    };
    let group = GroupId(group_story::GROUP.into());
    group_grant_service_contract_tests(roles.policy.as_ref(), &caller, &group).await;
    let req = |id: &str| SubmitInput {
        session: None,
        task: None,
        target: SessionTarget::Group {
            group: group.clone(),
        },
        message_id: RequestId(id.into()),
        interaction: None,
        content: Payload::Inline(json!({"parts":[{"text":"question"}]})),
    };
    group_gateway_service_contract_tests(&gateway, &caller, req("one"))
        .await
        .unwrap();
    gateway.group_send(&caller, req("two"), Duration::from_secs(10)).await.unwrap();
    group_listing_port_contract_tests(reader.as_ref(), &scope, &group, async {
        tokio::time::timeout(Duration::from_secs(15), async {
            loop {
                if host.control(&json!({"action":"tick"})).await.unwrap()["executions"] == 2 {
                    break;
                }
            }
        })
        .await
        .unwrap();
    })
    .await
    .unwrap();
    group_discovery_service_contract_tests(&discovery, &caller, &group, || host.unpublish())
        .await
        .unwrap();
}
