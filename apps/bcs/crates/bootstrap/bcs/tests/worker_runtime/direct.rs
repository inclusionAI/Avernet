//! Production Direct directory and role wiring with an explicit test authorization stub.
#[path = "../../../../test-support/message_flow_contract/registry_routing_fakes.rs"]
mod registry;

#[path = "../a2a_http_identity/loopback_peer.rs"]
mod loopback_peer;

use super::assembly::Host;
use bcs::dist_agent_registry::RegisteredAgentResolver;
use bcs_a2a_binding_api::dist::{DistAgentResolver, ResolvedAgent};
use bcs_a2a_client_support::YamlAgentResolver;
use bcs_app_a2a_delivery::dist_agent::A2aDistAgentClient;
use loopback_peer::LoopbackHttpPeer;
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
    agents: Vec<AgentId>,
}

#[async_trait::async_trait]
impl DistSessionAuthorizerPort for StoryAuthorizer {
    async fn authorize(&self, _: &TaskScope, target: &SessionTarget) -> Result<(), DirectoryError> {
        match target {
            SessionTarget::DirectAgent { agent } if self.agents.contains(agent) => Ok(()),
            _ => Err(DirectoryError::AccessDenied),
        }
    }
}

/// The mesh interface URL of `analyst-grpc`: only a route key, never dialed.
const GRPC_INTERFACE: &str = "http://analyst-grpc.mesh.example/a2a";

/// The story's agents: each reaches a different branch of the outbound send.
/// - `analyst`: streaming JSON-RPC (the main story).
/// - `analyst-unary`: the same agent declared without streaming (`SendMessage`).
/// - `analyst-blocked`: a private address the outbound guard refuses, so the
///   send is never attempted.
/// - `analyst-grpc`: a mesh route to a sidecar that is not running.
fn agents(agent_url: &str) -> Vec<(&'static str, A2aInterface)> {
    let interface = |url: &str, binding, update_mode| A2aInterface {
        url: url.into(),
        tenant: None,
        protocol_version: "1.0".into(),
        binding,
        update_mode,
    };
    vec![
        ("analyst", interface(agent_url, A2aBinding::JsonRpc, A2aUpdateMode::Stream)),
        ("analyst-unary", interface(agent_url, A2aBinding::JsonRpc, A2aUpdateMode::Poll)),
        ("analyst-blocked", interface("http://10.255.255.1/rpc", A2aBinding::JsonRpc, A2aUpdateMode::Stream)),
        ("analyst-grpc", interface(GRPC_INTERFACE, A2aBinding::Grpc, A2aUpdateMode::Stream)),
    ]
}

const YAML_AGENT: &str = "analyst-yaml";

struct StoryResolver {
    configured: YamlAgentResolver,
    registered: RegisteredAgentResolver,
}

#[async_trait::async_trait]
impl DistAgentResolver for StoryResolver {
    async fn resolve(&self, target: &AgentId) -> Result<ResolvedAgent, String> {
        if target.0 == YAML_AGENT {
            self.configured.resolve(target).await
        } else {
            self.registered.resolve(target).await
        }
    }
}

fn caller() -> GatewayCaller {
    GatewayCaller {
        tenant: TenantId("singlebox".into()),
        caller: CallerContext::Bot(BotActor { bot_uuid: "gateway-story".into() }),
    }
}

fn limits() -> SessionLimits {
    SessionLimits {
        max_queued_tasks: 32,
        task_timeout_millis: 60_000,
        max_inline_bytes: 65_536,
    }
}

/// A configured host submits through the application port. The ordinary HTTP
/// listener reads these tasks back from the same store using only the task ID.
pub async fn submit_external(
    host: &Host, agent: &str, context: &str, text: &str,
) -> anyhow::Result<serde_json::Value> {
    use bcs_app_dist_gateway::{DirectSessionDirectory, DistGateway, external::ExternalSessionRouter};
    use bcs_dist_store::{external_session::StoreExternalSessionDirectory, inbox::{Clock, SystemClock}};
    use bcs_service_api::application::dist_gateway::{DistGatewayService, SubmitInput};
    use serde_json::json;

    let caller = caller();
    let target = SessionTarget::DirectAgent { agent: AgentId(agent.into()) };
    let targets = Arc::new(DirectSessionDirectory::new(
        Arc::new(StoryAuthorizer { agents: vec![AgentId("analyst".into()), AgentId(YAML_AGENT.into())] }),
        caller.tenant.clone(), limits(),
    ));
    let directory = Arc::new(StoreExternalSessionDirectory::new("worker-mock", host.model.clone())?);
    let sessions = ExternalSessionRouter::new(directory, targets.clone(), 1, 0);
    let binding = match sessions.lookup(&caller, &target, context).await? {
        Some(existing) => existing,
        None => {
            // Two home cells observed the miss before either wrote the reservation.
            let now = SystemClock.now();
            let (a, b) = tokio::try_join!(
                sessions.claim(&caller, &target, context, "east", now),
                sessions.claim(&caller, &target, context, "west", now),
            )?;
            anyhow::ensure!(a == b, "competing reservations diverged");
            a
        }
    };
    let gateway = DistGateway::new(Arc::new(host.gateway_core()?), targets, DistGatewayConfig::new(1))?;
    let receipt = gateway.submit(&caller, SubmitInput {
        target,
        session: Some(binding.sid.clone()),
        external_session: Some(binding),
        task: None,
        interaction: None,
        message_id: RequestId(text.into()),
        content: Payload::Inline(json!({"role": "ROLE_USER", "parts": [{"text": text}]})),
    }).await?;
    Ok(json!({"tid": receipt.tid, "sid": receipt.sid}))
}

pub async fn listen(host: &Host, agent_url: &str, registry_yaml: &str) -> anyhow::Result<String> {
    let guard = OutboundUrlGuard::new(true, true);
    let configured = YamlAgentResolver::from_yaml(registry_yaml, &guard, |name| {
        (name == "STORY_ANALYST_TOKEN").then(|| "dummy".to_owned())
    }).map_err(anyhow::Error::msg)?;
    let registry = Arc::new(FakeRegistryService::default());
    let agent = "analyst";
    let mut authorized = vec![AgentId(YAML_AGENT.into())];
    for (name, interface) in agents(agent_url) {
        registry.register(name.into(), BotCapabilities {
            name: Some(name.into()),
            visibility: "public".into(),
            ..Default::default()
        }).await?;
        registry.set_delivery_target(name, BotDeliveryTarget::A2a {
            bot_id: name.into(),
            provider_id: "singlebox".into(),
            provider_bot_ref: name.into(),
            interface,
            credential_kind: "anonymous".into(),
            bearer: RedactedToken::new(""),
            card_revision: 1,
            // A retry would normally be permitted after a lost reply, but not after expiry.
            extensions: vec![A2aExtensionDeclaration {
                uri: bcs_a2a_binding_api::delivery::DEDUP_EXTENSION.into(), required: None, params: serde_json::Value::Null,
            }],
        }).await;
        authorized.push(AgentId(name.into()));
    }
    let resolver = Arc::new(StoryResolver {
        configured,
        registered: RegisteredAgentResolver::new(registry),
    });

    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await?;
    let base = format!("http://{}", listener.local_addr()?);
    let stores = host.direct_stores();
    let pool = PoolId("direct-pool".into());
    let caller = caller();
    let router = stores.gateway(
        Arc::new(StoryAuthorizer { agents: authorized }),
        caller.tenant.clone(),
        limits(),
        DistGatewayConfig::new(1),
        GatewayHttpConfig::new(&base),
    )?.layer(axum::extract::Extension(caller))
        .layer(axum::extract::Extension(super::observers::gateway()));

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
            Arc::new(A2aDistAgentClient::new(
                resolver.clone(),
                Arc::new(LoopbackHttpPeer(guard.clone())),
            ).with_outbound_observer(bcs_dist_connector::observer::observe_outbound)),
        )?;
        // Default observers, the same hooks the overlay runtimes install their
        // digest consumers on, so the companion exercises the public paths.
        super::observers::connector(&connector);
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

/// Exercise the application boundary used by a protocol-aware host. The
/// standalone public HTTP listener never negotiates actionable controls.
pub async fn protocol(host: &mut Host, request: &serde_json::Value) -> anyhow::Result<serde_json::Value> {
    use bcs_app_dist_gateway::{DirectSessionDirectory, DistGateway, committed_reply};
    use bcs_service_api::application::dist_gateway::{
        DistGatewayService, FormattedOutputBody, SubmitInput, SubscribeMode, SubscribeTask, TaskStreamItem,
    };
    use futures::StreamExt;
    use serde_json::json;
    let caller = caller();
    let target = SessionTarget::DirectAgent { agent: AgentId(YAML_AGENT.into()) };
    let directory = Arc::new(DirectSessionDirectory::new(
        Arc::new(StoryAuthorizer { agents: vec![AgentId(YAML_AGENT.into())] }), caller.tenant.clone(), limits(),
    ));
    let gateway = DistGateway::new(Arc::new(host.gateway_core()?), directory, DistGatewayConfig::new(1))?;
    let task = request["tid"].as_str().map(|id| Tid(id.into()));
    let subscribe = |tid: &Tid, mode| gateway.subscribe(&caller, SubscribeTask {
        target: target.clone(), tid: tid.clone(), mode,
    });
    if let Some(tid) = &task && request["observations"] == true {
        let mut stream = subscribe(tid, SubscribeMode::Initial).await?;
        let mut records = Vec::new();
        while let Some(item) = stream.next().await {
            if let TaskStreamItem::Events { events, .. } = item? {
                for event in events {
                    if let FormattedOutputBody::Observation { content } = event.body {
                        let message = &content["message"];
                        let data = &message["parts"][0]["data"];
                        records.push(json!([message["extensions"][0], data["phase"], data["toolCallId"], data["thinkingId"]]));
                    }
                }
            }
        }
        return Ok(json!(records));
    }
    let before = match &task {
        Some(tid) => Some(subscribe(tid, SubscribeMode::StreamTail).await?),
        None => None,
    };
    let receipt = gateway.submit(&caller, SubmitInput {
        target, session: request["sid"].as_str().map(|v| Sid(v.into())), task, external_session: None,
        interaction: None, message_id: RequestId(request["id"].as_str().unwrap().into()),
        content: Payload::Inline(request["content"].clone()),
    }).await?;
    if let Some(before) = before {
        let accepted = committed_reply(before, receipt.input_id);
        tokio::pin!(accepted);
        let mut stream = loop {
            tokio::select! {
                result = &mut accepted => break result?,
                _ = tokio::time::sleep(Duration::from_millis(5)) => { anyhow::ensure!(host.tick(5).await?.is_empty()); }
            }
        };
        let Some(Ok(TaskStreamItem::Snapshot { view, .. })) = stream.next().await else { anyhow::bail!("missing continued task") };
        anyhow::ensure!(view.tid == receipt.tid && view.content.status == TaskStatus::Working && view.content.detail.waiting.is_none());
    }
    Ok(json!({"tid":receipt.tid, "sid":receipt.sid}))
}
