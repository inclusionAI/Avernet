//! Production Direct directory and role wiring with an explicit test authorization stub.
#[path = "../../../../test-support/message_flow_contract/registry_routing_fakes.rs"]
mod registry;

use super::assembly::Host;
use bcs_app_dist_gateway::DistGatewayConfig;
use bcs_dist_connector::ConnectorConfig;
use bcs_dist_gateway_http::GatewayHttpConfig;
use bcs_dist_model::*;
use bcs_dist_worker::WorkerRuntime;
use bcs_route_security::OutboundUrlGuard;
use bcs_service_api::{
    BotCapabilities, BotDeliveryTarget, BotRegistryCoreService, RedactedToken,
    application::{
        dist_gateway::GatewayCaller,
        principal::{BotActor, CallerContext},
    },
    port::{
        dist_agent::{DirectoryError, DistSessionAuthorizerPort},
        dist_runtime::DistRuntimeControlPort,
    },
    types::a2a_bot::{A2aBinding, A2aExtensionDeclaration, A2aInterface, A2aUpdateMode},
};
use registry::FakeRegistryService;
use std::{sync::Arc, time::Duration};

/// A fixed fixture decision, not a production authorization policy.
struct StoryAuthorizer {
    agent: AgentId,
}

#[async_trait::async_trait]
impl DistSessionAuthorizerPort for StoryAuthorizer {
    async fn authorize(&self, _: &TaskScope, target: &SessionTarget) -> Result<(), DirectoryError> {
        if target == &(SessionTarget::DirectAgent { agent: self.agent.clone() }) {
            Ok(())
        } else {
            Err(DirectoryError::AccessDenied)
        }
    }
}

pub async fn listen(host: &Host, agent_url: &str) -> anyhow::Result<String> {
    let registry = Arc::new(FakeRegistryService::default());
    let agent = "analyst";
    registry.register(agent.into(), BotCapabilities {
        name: Some(agent.into()),
        visibility: "public".into(),
        ..Default::default()
    }).await?;
    registry.set_delivery_target(agent, BotDeliveryTarget::A2a {
        bot_id: agent.into(),
        provider_id: "singlebox".into(),
        provider_bot_ref: agent.into(),
        interface: A2aInterface {
            url: agent_url.into(),
            tenant: None,
            protocol_version: "1.0".into(),
            binding: A2aBinding::JsonRpc,
            update_mode: A2aUpdateMode::Stream,
        },
        credential_kind: "anonymous".into(),
        bearer: RedactedToken::new(""),
        card_revision: 1,
        // A retry would normally be permitted after a lost reply, but not after expiry.
        extensions: vec![A2aExtensionDeclaration {
            uri: bcs_a2a_http::delivery::DEDUP_EXTENSION.into(), required: None, params: serde_json::Value::Null,
        }],
    }).await;

    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await?;
    let base = format!("http://{}", listener.local_addr()?);
    let stores = host.direct_stores();
    let pool = PoolId("direct-pool".into());
    let tenant = TenantId("singlebox".into());
    let caller = GatewayCaller {
        tenant: tenant.clone(),
        caller: CallerContext::Bot(BotActor { bot_uuid: "gateway-story".into() }),
    };
    let router = stores.gateway(
        Arc::new(StoryAuthorizer { agent: AgentId(agent.into()) }),
        tenant,
        SessionLimits {
            max_queued_tasks: 32,
            max_task_steps: 100,
            task_timeout_millis: 60_000,
            max_inline_bytes: 65_536,
        },
        DistGatewayConfig::new(1),
        GatewayHttpConfig::new(&base),
    )?.layer(axum::extract::Extension(caller));

    // Two Connectors on the same stores and peer channel. The first starts
    // alone and claims every partition; the second owns none until the
    // first drains (`drain_connector`) and hands its partitions over.
    for (index, node) in ["singlebox-connector", "singlebox-connector-peer"].into_iter().enumerate() {
        let mut config = ConnectorConfig::new(WorkerRuntime::fresh_instance(node.into()), pool.clone());
        config.control_address = format!("{base}/{node}");
        config.poll_interval = Duration::from_millis(20);
        config.receive_timeout = Duration::from_millis(20);
        config.ownership_interval = Duration::from_millis(50);
        config.handoff_reserve = Duration::from_secs(2);
        let connector = stores.connector(
            config,
            Arc::new(host.queue.clone()),
            host.partitions.clone(),
            host.connectors.clone(),
            registry.clone(),
            OutboundUrlGuard::new(true, true),
            None,
        )?;
        host.connectors.0.lock().unwrap().push(connector.clone());
        let running = connector.clone();
        let mut task = tokio::spawn(async move { running.run().await });
        let ready = async {
            while !connector.snapshot().await?.ready {
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
            // The first Connector owns every partition before the peer
            // starts, so the partitions move only by the drain's handoff.
            if index == 0 {
                while !all_owned_by(host, &connector.snapshot().await?.instance).await? {
                    tokio::time::sleep(Duration::from_millis(5)).await;
                }
            }
            Ok::<_, anyhow::Error>(())
        };
        tokio::select! {
            result = &mut task => {
                result??;
                anyhow::bail!("singlebox Connector exited during startup");
            },
            result = tokio::time::timeout(Duration::from_secs(10), ready) => result??,
        }
    }
    tokio::spawn(async move {
        if let Err(error) = axum::serve(listener, router).await {
            tracing::error!(%error, "singlebox Direct Gateway listener failed");
        }
    });
    Ok(format!("{base}/a2a/agents/{agent}"))
}

/// Whether `owner` holds the owner record of every command partition.
async fn all_owned_by(host: &Host, owner: &Instance) -> anyhow::Result<bool> {
    use bcs_service_api::port::repo::distributed::{dispatch::DispatchQueuePort, ownership::ShardLeasePort};
    for partition in 0..host.queue.command_partitions() {
        let record = host.partitions.current(ShardId(partition)).await?;
        if record.is_none_or(|record| record.claim.owner.instance != *owner) {
            return Ok(false);
        }
    }
    Ok(true)
}

/// Drains the first Connector: its calls stop, every partition is handed
/// to the peer, and it retires. Reports the outcome and whether the peer
/// now owns every partition.
pub async fn drain_connector(host: &Host) -> anyhow::Result<serde_json::Value> {
    let (source, peer) = {
        let connectors = host.connectors.0.lock().unwrap();
        (connectors[0].clone(), connectors[1].clone())
    };
    let outcome = source.drain(Duration::from_secs(6)).await?;
    let peer_instance = peer.snapshot().await?.instance;
    Ok(serde_json::json!({
        "outcome": format!("{outcome:?}"),
        "peer_owns_all": all_owned_by(host, &peer_instance).await?,
    }))
}
