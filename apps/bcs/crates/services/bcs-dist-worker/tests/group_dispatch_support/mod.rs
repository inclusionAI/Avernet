//! Script the downstream only; the partition owner, holder and evidence are real providers.
use super::*;
use axum::{
    Json,
    extract::{Path, State},
    routing::post,
};
use bcs_a2a_http::dist_agent::{
    A2aGroupAgentClient, GroupAgentResolver, GroupOperation, ResolvedAgent,
};
use bcs_dist_connector::{
    ConnectorConfig, ConnectorEngine, ConnectorPorts, GroupDelivery, rules::DistConnectorRules,
};
use bcs_service_api::port::dist_group_agent::*;
use bcs_service_api::types::{
    a2a::A2aUpdateMode,
    a2a_bot::{A2aBinding, A2aInterface},
};
use std::{sync::Mutex, time::Duration};

#[derive(Default)]
pub struct Nodes {
    pub starts: Mutex<Vec<GroupCallAuthority>>,
    pub reads: Mutex<Vec<GroupCallAuthority>>,
    pub wire: Mutex<Vec<Value>>,
}
struct Routes {
    url: String,
    nodes: Arc<Nodes>,
}
#[async_trait]
impl GroupAgentResolver for Routes {
    async fn resolve(
        &self,
        a: &GroupCallAuthority,
        op: &GroupOperation,
    ) -> Result<ResolvedAgent, String> {
        assert_eq!(a.binding.round.scope, scope());
        assert_eq!(a.binding.binding_version.0, "v1");
        assert_eq!(a.binding.agent.0, format!("bot-{}", a.binding.source.0));
        match op {
            GroupOperation::Start => self.nodes.starts.lock().unwrap().push(a.clone()),
            GroupOperation::Query(RemoteQuery::ByTask(remote)) => {
                assert_eq!(remote.task_id, a.dispatch.0);
                assert_eq!(
                    remote.context_id,
                    Some(format!("fsm-node:{}:start", a.dispatch.0))
                );
                self.nodes.reads.lock().unwrap().push(a.clone());
            }
            other => panic!("unexpected {other:?}"),
        }
        Ok(ResolvedAgent {
            interface: A2aInterface {
                url: format!("{}/{}", self.url, a.binding.source.0),
                tenant: None,
                protocol_version: "1.0".into(),
                binding: A2aBinding::JsonRpc,
                update_mode: A2aUpdateMode::Poll,
            },
            bearer: None,
            extensions: vec![],
        })
    }
}
pub fn product(node: &str) -> String {
    if node == "review" {"review output".repeat(5200)} else {format!("{node} output")}
}
async fn rpc(
    Path(node): Path<String>,
    State(nodes): State<Arc<Nodes>>,
    Json(r): Json<Value>,
) -> Json<Value> {
    let params = &r["params"];
    let result = match r["method"].as_str().unwrap() {
        "SendMessage" => {
            let msg = &params["message"];
            nodes.wire.lock().unwrap().push(msg.clone());
            let mid = msg["messageId"].as_str().unwrap();
            let did = mid.strip_suffix(":start").unwrap();
            assert_eq!(msg["contextId"], format!("fsm-node:{mid}"));
            json!({"task":{"id":did,"contextId":msg["contextId"],"status":{"state":"TASK_STATE_WORKING"}}})
        }
        "GetTask" => {
            let did = params["id"].as_str().unwrap();
            json!({"id":did,"contextId":format!("fsm-node:{did}:start"),"status":{"state":"TASK_STATE_COMPLETED","message":{"messageId":"private","role":"ROLE_AGENT","parts":[{"text":format!("{node} private diagnostic")}]}},"artifacts":[{"artifactId":"answer","parts":[{"text":product(&node)}]}]})
        }
        other => panic!("unexpected {other}"),
    };
    Json(json!({"jsonrpc":"2.0","id":r["id"],"result":result}))
}
pub async fn loopback(
    nodes: Arc<Nodes>,
) -> (
    Arc<dyn DistGroupAgentClientPort>,
    tokio::task::JoinHandle<()>,
) {
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", 0))
        .await
        .unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let app = Router::new()
        .route("/{node}", post(rpc))
        .with_state(nodes.clone());
    let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    (
        Arc::new(A2aGroupAgentClient::new(
            Arc::new(Routes { url, nodes }),
            bcs_route_security::OutboundUrlGuard::new(false, true),
            None,
        )),
        server,
    )
}
struct NoDirect;
#[async_trait]
impl DistAgentClientPort for NoDirect {
    async fn capabilities(&self, _: &AgentId) -> Result<DownstreamCapabilities, AgentReadError> {
        panic!("Direct capabilities")
    }
    async fn start(&self, _: &AgentId, _: StableSendRequest) -> SendOutcome {
        panic!("Direct start")
    }
    async fn send_input(
        &self,
        _: &AgentId,
        _: &RemoteTaskRef,
        _: StableSendRequest,
    ) -> SendOutcome {
        panic!("Direct input")
    }
    async fn query(&self, _: &AgentId, _: RemoteQuery) -> QueryOutcome {
        panic!("Direct query")
    }
    async fn subscribe(
        &self,
        _: &AgentId,
        _: &RemoteTaskRef,
        _: Option<ReplayToken>,
    ) -> Result<RemoteEventStream, AgentReadError> {
        panic!("Direct subscribe")
    }
    async fn cancel(&self, _: &AgentId, _: &RemoteTaskRef, _: RequestId) -> CancelOutcome {
        panic!("Direct cancel")
    }
}
pub fn connector(
    f: &Fixture,
    history: Arc<dyn NodeHistoryRepo>,
    client: Arc<dyn DistGroupAgentClientPort>,
) -> ConnectorEngine {
    let mut config = ConnectorConfig::new(
        Instance {
            node: "conn".into(),
            incarnation: "1".into(),
        },
        PoolId("pool".into()),
    );
    config.control_address = "http://connector.example.test".into();
    config.poll_interval = Duration::from_millis(20);
    config.receive_timeout = Duration::from_millis(20);
    ConnectorEngine::with_group_delivery(
        config,
        ConnectorPorts {
            queue: Arc::new(f.queue.clone()),
            membership: f.coordination.clone(),
            partitions: f.partitions.clone(),
            peers: Arc::new(support::Peers::default()),
            inbox: f.inbox.clone(),
            blobs: f.blobs.clone(),
            rules: Arc::new(DistConnectorRules),
            agent: Arc::new(NoDirect),
        },
        GroupDelivery { history, client },
    )
    .unwrap()
}
