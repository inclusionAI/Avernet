//! Initial group replies are evidence, not a reason to ask a forgetful peer again.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "tests")]

mod rig;
#[path = "group_support/mod.rs"]
mod support;

use async_trait::async_trait;
use axum::{Json, Router, extract::State, response::{IntoResponse, Response}, routing::post};
use bcs_a2a_http::dist_agent::{A2aGroupAgentClient, GroupAgentResolver, GroupOperation, ResolvedAgent};
use bcs_dist_connector::{ConnectorEngine, GroupDelivery};
use bcs_dist_model::*;
use bcs_service_api::{
    port::{dist_agent::*, dist_group_agent::*, repo::distributed::node_history::PinnedHistory},
    types::{a2a::A2aUpdateMode, a2a_bot::{A2aBinding, A2aInterface}},
};
use futures::{StreamExt, stream};
use rig::*;
use serde_json::{Value, json};
use std::sync::{Arc, atomic::{AtomicUsize, Ordering}};
use support::*;

#[derive(Clone, Copy)]
enum Reply { Complete, Incomplete, Working, WorkingStatus, PendingStatus }
struct Peer {
    reply: Reply,
    streaming: bool,
    starts: AtomicUsize,
    queries: AtomicUsize,
}
struct Route { url: String, peer: Arc<Peer> }
#[async_trait]
impl GroupAgentResolver for Route {
    async fn resolve(&self, a: &GroupCallAuthority, op: &GroupOperation) -> Result<ResolvedAgent, String> {
        assert_eq!(a.dispatch, g_did());
        assert_eq!(a.binding, g_pin(true, false));
        if let GroupOperation::Query(RemoteQuery::ByTask(task)) = op {
            assert_eq!(task, &remote());
        }
        Ok(ResolvedAgent {
            interface: A2aInterface {
                url: self.url.clone(), tenant: None, protocol_version: "1.0".into(),
                binding: A2aBinding::JsonRpc,
                update_mode: if self.peer.streaming { A2aUpdateMode::Stream } else { A2aUpdateMode::Poll },
            },
            bearer: None, extensions: vec![],
        })
    }
}
fn task(state: &str, product: Option<&str>) -> Value {
    let mut task = json!({"id":remote().task_id,"contextId":remote().context_id,"status":{"state":state}});
    if let Some(product) = product {
        task["artifacts"] = json!([{"artifactId":"answer","parts":[{"text":product}]}]);
    }
    task
}
async fn rpc(State(peer): State<Arc<Peer>>, Json(request): Json<Value>) -> Response {
    let envelope = |result| json!({"jsonrpc":"2.0","id":request["id"],"result":result});
    if request["method"] == "GetTask" {
        peer.queries.fetch_add(1, Ordering::SeqCst);
        if matches!(peer.reply, Reply::Complete) {
            return Json(json!({"jsonrpc":"2.0","id":request["id"],"error":{"code":-32001,"message":"task forgotten"}})).into_response();
        }
        return Json(envelope(task("TASK_STATE_COMPLETED", Some("queried product")))).into_response();
    }
    assert!(request["method"] == "SendMessage" || request["method"] == "SendStreamingMessage");
    peer.starts.fetch_add(1, Ordering::SeqCst);
    let first = match peer.reply {
        Reply::Complete => json!({"task":task("TASK_STATE_COMPLETED", Some("initial product"))}),
        Reply::Incomplete => json!({"task":task("TASK_STATE_COMPLETED", None)}),
        Reply::Working => json!({"task":task("TASK_STATE_WORKING", Some("not a product yet"))}),
        Reply::WorkingStatus | Reply::PendingStatus => json!({"statusUpdate":{
            "taskId":remote().task_id,"contextId":remote().context_id,"status":{"state":"TASK_STATE_WORKING"},"final":false
        }}),
    };
    if !peer.streaming { return Json(envelope(first)).into_response(); }
    let mut frames = vec![format!("data: {}\n\n", envelope(first))];
    if matches!(peer.reply, Reply::WorkingStatus) {
        // This frame is already buffered, but is not the initial response.
        frames.push(format!("data: {}\n\n", envelope(json!({"task":task("TASK_STATE_COMPLETED", Some("later stream product"))}))));
    }
    // Never close the stream: the Connector must not wait for EOF or a follow-up.
    let body = stream::iter(frames.into_iter().map(Ok::<_, std::io::Error>))
        .chain(stream::pending());
    ([("content-type", "text/event-stream")], axum::body::Body::from_stream(body)).into_response()
}
async fn loopback(reply: Reply, streaming: bool) -> (Arc<dyn DistGroupAgentClientPort>, Arc<Peer>, tokio::task::JoinHandle<()>) {
    let peer = Arc::new(Peer { reply, streaming, starts: AtomicUsize::new(0), queries: AtomicUsize::new(0) });
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", 0)).await.unwrap();
    let url = format!("http://{}", listener.local_addr().unwrap());
    let app = Router::new().route("/", post(rpc)).with_state(peer.clone());
    let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    let client = Arc::new(A2aGroupAgentClient::new(
        Arc::new(Route { url, peer: peer.clone() }),
        bcs_route_security::OutboundUrlGuard::new(false, true), None,
    ));
    (client, peer, server)
}
async fn start(group: &GroupRig, client: Arc<dyn DistGroupAgentClientPort>) -> Running {
    let mut spec = group_spec();
    spec.request = Payload::Inline(json!({"schema_version":1,"generation":1,"attempt":1,"node":GROUP_NODE,"parts":[RoundPart::Text { text: "review this".into() }],"upstream":{}}));
    assert!(group.create_spec(spec).await);
    group.notify().await;
    let engine = ConnectorEngine::with_group_delivery(group.rig.config.clone(), group.ports(), GroupDelivery { client, history: group.history.clone() }).unwrap();
    let looped = engine.clone();
    let task = tokio::spawn(async move { looped.run().await });
    Running { engine, task }
}
async fn final_text(group: &GroupRig) -> String {
    let events = group.events().await;
    assert_eq!(events.len(), 1);
    assert_eq!(events[0].1.kind, AgentEventKind::Final, "{:?}", events[0].1.payload);
    let Payload::Inline(payload) = &events[0].1.payload else { panic!("inline answer") };
    assert!(payload["result_digest"].is_string());
    assert_eq!(group.doc().await["execution"]["node_responses"].as_array().unwrap().len(), 1);
    payload["artifacts"][0]["parts"][0]["text"].as_str().unwrap().to_owned()
}
async fn complete_first(streaming: bool) {
    let group = GroupRig::new(GroupPlan::default()).await;
    let (client, peer, server) = loopback(Reply::Complete, streaming).await;
    let running = start(&group, client).await;
    until("initial Completed Task is durably completed without querying", || async { group.phase().await == "ended" }).await;
    assert_eq!(final_text(&group).await, "initial product");
    assert_eq!(peer.starts.load(Ordering::SeqCst), 1);
    assert_eq!(peer.queries.load(Ordering::SeqCst), 0);
    assert_eq!(group.doc().await["execution"]["node_input_delivery"], "delivered");
    assert!(group.rig.agent.calls().is_empty());
    running.task.abort(); server.abort();
}
#[tokio::test]
async fn completed_unary_task_survives_a_peer_that_forgets_it() { complete_first(false).await; }
#[tokio::test]
async fn completed_first_stream_task_does_not_wait_for_stream_end() { complete_first(true).await; }

async fn fallback(reply: Reply, streaming: bool) {
    let group = GroupRig::new(GroupPlan::default()).await;
    let (client, peer, server) = loopback(reply, streaming).await;
    let running = start(&group, client).await;
    until("incomplete or working initial response queries its exact task", || async { group.phase().await == "ended" }).await;
    assert_eq!(final_text(&group).await, "queried product");
    assert_eq!(peer.starts.load(Ordering::SeqCst), 1);
    assert_eq!(peer.queries.load(Ordering::SeqCst), 1);
    running.task.abort(); server.abort();
}
#[tokio::test]
async fn incomplete_completed_task_falls_back_to_query() { fallback(Reply::Incomplete, false).await; }
#[tokio::test]
async fn working_task_with_artifacts_falls_back_to_query() { fallback(Reply::Working, false).await; }
#[tokio::test]
async fn filtered_working_status_must_not_promote_a_later_buffered_final() { fallback(Reply::WorkingStatus, true).await; }
#[tokio::test]
async fn filtered_working_status_must_not_wait_for_a_later_event() { fallback(Reply::PendingStatus, true).await; }

#[tokio::test]
async fn initial_product_retries_blob_writes_without_querying_the_peer() {
    use bcs_service_api::port::repo::distributed::common::StoreError;
    let group = GroupRig::new(GroupPlan::default()).await;
    group.blobs.fail_put(2, StoreError::NotApplied { code: "busy".into() });
    let (client, peer, server) = loopback(Reply::Complete, false).await;
    let running = start(&group, client).await;
    until("initial product survives evidence-store retry", || async { group.phase().await == "ended" }).await;
    assert_eq!(final_text(&group).await, "initial product");
    assert_eq!(peer.queries.load(Ordering::SeqCst), 0);
    assert_eq!(group.blobs.puts.load(Ordering::SeqCst), 3);
    running.task.abort(); server.abort();
}
#[tokio::test]
async fn initial_product_is_not_published_when_evidence_cannot_be_persisted() {
    use bcs_service_api::port::repo::distributed::common::StoreError;
    let group = GroupRig::new(GroupPlan::default()).await;
    group.blobs.fail_put(1, StoreError::Invalid { code: "permanent_blob_failure".into() });
    let (client, peer, server) = loopback(Reply::Complete, false).await;
    let running = start(&group, client).await;
    until("evidence persistence attempted", || async { group.blobs.puts.load(Ordering::SeqCst) == 1 }).await;
    settle().await;
    assert!(group.events().await.is_empty());
    assert_eq!(group.phase().await, "sending", "persist the only product before ancillary acceptance metadata");
    assert!(group.doc().await["execution"]["remote"].is_null());
    assert_eq!(peer.queries.load(Ordering::SeqCst), 0);
    running.task.abort(); server.abort();
}

struct EventClient { first: Option<RemoteEvent>, queries: AtomicUsize }
#[async_trait]
impl DistGroupAgentClientPort for EventClient {
    async fn start(&self, _: &GroupCallAuthority, _: StableSendRequest, _: PinnedHistory) -> SendOutcome {
        let events = match &self.first {
            Some(event) => stream::iter([Ok(event.clone())]).chain(stream::pending()).boxed(),
            None => stream::pending().boxed(),
        };
        SendOutcome::Accepted { remote: remote(), events: Some(events) }
    }
    async fn query(&self, _: &GroupCallAuthority, query: RemoteQuery) -> QueryOutcome {
        assert_eq!(query, RemoteQuery::ByTask(remote()));
        self.queries.fetch_add(1, Ordering::SeqCst);
        found(TaskStatus::Completed, completed_answer())
    }
    async fn cancel(&self, _: &GroupCallAuthority, _: &RemoteTaskRef, _: RequestId) -> CancelOutcome { panic!("unexpected cancel") }
}
#[tokio::test]
async fn only_an_immediately_available_complete_product_of_the_same_remote_task_is_used() {
    for mismatch in ["task", "context", "parts", "pending"] {
        let group = GroupRig::new(GroupPlan::default()).await;
        let mut event = RemoteEvent { remote: remote(), event_id: None, cursor: None, kind: AgentEventKind::Final, payload: Payload::Inline(completed_answer()) };
        if mismatch == "task" { event.remote.task_id = "other-task".into(); }
        if mismatch == "context" { event.remote.context_id = Some("other-context".into()); }
        if mismatch == "parts" {
            event.payload = Payload::Inline(json!({"state":"completed","artifacts":[
                {"artifactId":"partial","parts":[{"text":"first part"},{"file":"unsupported"}]}
            ]}));
        }
        let client = Arc::new(EventClient { first: (mismatch != "pending").then_some(event), queries: AtomicUsize::new(0) });
        let running = start(&group, client.clone()).await;
        until("invalid or pending first event uses query instead", || async { group.phase().await == "ended" }).await;
        assert_eq!(client.queries.load(Ordering::SeqCst), 1, "{mismatch}");
        assert_eq!(final_text(&group).await, "review answer");
        running.task.abort();
    }
}
