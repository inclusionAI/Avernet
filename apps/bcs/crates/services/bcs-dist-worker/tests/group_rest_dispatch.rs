//! Strict REST admission, typed Worker and partition-owned Connector to the archived public answer.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "integration assertions"
)]
mod group_dispatch_support;
mod processor_support;
mod support;
use async_trait::async_trait;
use axum::{
    Router,
    body::Body,
    extract::Extension,
    http::{Method, Request, StatusCode},
};
use bcs_app_dist_gateway::{
    DistGateway, DistGatewayConfig, GroupDiscovery, GroupGateway, TargetDirectory,
};
use bcs_direct_a2a_runner::DirectA2aRunner;
use bcs_dist_gateway_http::{GROUPS_PREFIX, GatewayHttpConfig};
use bcs_dist_gateway_store::{GatewayStoreConfig, StoreTaskReader};
use bcs_dist_model::*;
use bcs_dist_runner_fsm::{FsmReducerRunner, FsmValidator, d0_capabilities};
use bcs_dist_store::{
    group_admission::*, group_artifact::*, inbox::Clock, node_history::DbNodeHistoryStore,
    workflow_revision::DbWorkflowRevisionStore,
};
use bcs_dist_worker::{RunnerRegistry, TargetRunners, WorkerOutputReader, WorkerTaskAdmission};
use bcs_service_api::{
    application::{
        dist_gateway::*,
        principal::{BotActor, CallerContext},
    },
    core::dist_fsm::FsmNodeBinding,
    port::{
        dist_agent::*,
        repo::distributed::{
            dispatch::DispatchControlPort,
            group_round::RoundBudgetProfile,
            node_history::{HistoryManifest, NodeHistoryRepoPort},
            ownership::ShardLeasePort,
            result::{ArchiveBudget, BlobStorePort},
        },
    },
};
use processor_support::Fixture;
use serde_json::{Value, json};
use std::sync::{
    Arc,
    atomic::{AtomicBool, Ordering},
};
use tower::ServiceExt;

struct Policy {
    published: AtomicBool,
}
fn scope() -> TaskScope {
    TaskScope {
        tenant: TenantId("tenant".into()),
        principal: PrincipalId("bot:caller".into()),
    }
}
#[async_trait]
impl DistSessionAuthorizerPort for Policy {
    async fn authorize(&self, s: &TaskScope, t: &SessionTarget) -> Result<(), DirectoryError> {
        if s == &scope()
            && matches!(t, SessionTarget::Group{group} if group.0=="editors")
            && self.published.load(Ordering::SeqCst)
        {
            Ok(())
        } else {
            Err(DirectoryError::AccessDenied)
        }
    }
}
#[async_trait]
impl GroupGrantService for Policy {
    async fn grants(&self, _: &GatewayCaller, group: &GroupId) -> GroupRoundGrants {
        GroupRoundGrants {
            published: self.published.load(Ordering::SeqCst) && group.0 == "editors",
            invoke: true,
            read: true,
            cancel: true,
        }
    }
}
async fn request(app: &Router, method: Method, path: &str, body: Value) -> (StatusCode, Value) {
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method(method)
                .uri(path)
                .header("content-type", "application/json")
                .body(if body.is_null() {
                    Body::empty()
                } else {
                    Body::from(body.to_string())
                })
                .unwrap(),
        )
        .await
        .unwrap();
    let status = response.status();
    let bytes = axum::body::to_bytes(response.into_body(), 1 << 20)
        .await
        .unwrap();
    (status, serde_json::from_slice(&bytes).unwrap())
}
fn message(id: &str, sid: Option<&str>) -> Value {
    let mut message = json!({"messageId":id,"role":"ROLE_USER","parts":[{"text":"research this"}]});
    if let Some(sid) = sid {
        message["contextId"] = json!(sid);
    }
    json!({"message":message,"configuration":{"blocking":false}})
}
#[tokio::test]
async fn published_group_runs_over_loopback_and_keeps_node_history_private() { public_group_story(Story::History).await; }

#[tokio::test]
async fn one_public_context_serves_more_than_56_terminal_rounds() { public_group_story(Story::Deadlines).await; }

#[tokio::test]
async fn unusable_synchronous_answer_does_not_repeat_a_remote_side_effect() {
    public_group_story(Story::InvalidAnswer).await;
}

#[tokio::test]
async fn initial_completed_task_is_published_to_get_and_sse_without_a_remote_read() {
    public_group_story(Story::InitialTask).await;
}

enum Story { History, Deadlines, InvalidAnswer, InitialTask }

async fn public_group_story(story: Story) {
    let both = TargetRunners::new(
        Arc::new(RunnerRegistry::new(DirectA2aRunner)),
        Arc::new(RunnerRegistry::new(FsmReducerRunner::d0())),
    );
    let mut f = Fixture::new(Arc::new(both)).await;
    open_group_request_namespace(f.model.as_ref(), &f.layout, ShardId(1))
        .await
        .unwrap();
    f.warm().await;
    let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(&*db)
        .await
        .unwrap();
    let policy = Arc::new(Policy {
        published: AtomicBool::new(true),
    });
    let catalog = Arc::new(
        DbWorkflowRevisionStore::new(
            db.clone(),
            Arc::new(FsmValidator),
            d0_capabilities(),
            policy.clone(),
        )
        .unwrap(),
    );
    let group = GroupId("editors".into());
    let attempts = if matches!(story, Story::InvalidAnswer) { 2 } else { 1 };
    let graph=serde_json::from_value(json!({"defaults":{"node_timeout_ms":30000,"max_attempts":attempts},"nodes":{"research":{"kind":"bot_task","display_name":"Research","instruction":"research","transitions":{"complete":{"targets":["review"]}}},"review":{"kind":"bot_task","display_name":"Review","instruction":"review","final_output":true}}})).unwrap();
    let binds = ["research", "review"].map(|n| FsmNodeBinding {
        node: CorrelationKey(n.into()),
        agent: AgentId(format!("bot-{n}")),
        binding_version: BindingVersion("v1".into()),
        isolated_memory: true,
        query_by_task: true,
        query_by_request: n == "review",
    });
    let limits = SessionLimits {
        max_queued_tasks: 8,
        max_task_steps: 64,
        task_timeout_millis: 60_000,
        max_inline_bytes: 65_536,
    };
    let (workflow, _) = catalog
        .publish(&scope(), &group, "flow", &graph, &binds, &limits)
        .await
        .unwrap();
    let directory = Arc::new(TargetDirectory::new(
        Arc::new(processor_support::Directory),
        catalog,
    ));
    let artifacts = Arc::new(
        GroupArtifactStore::new(
            db.clone(),
            f.model.clone(),
            f.layout.clone(),
            Arc::new(bcs_dist_a2a_output::JsonProjectionValidator),
            ArchiveBudget {
                version: 1,
                profile: RoundBudgetProfile::v1(),
            },
        )
        .unwrap()
        .with_publication_blobs(f.archive.clone()),
    );
    let history = Arc::new(DbNodeHistoryStore::new(db).unwrap());
    let claim = ShardLeasePort::current(&*f.coordination, ShardId(1))
        .await
        .unwrap()
        .unwrap()
        .claim;
    let rounds = Arc::new(
        StoreGroupRoundAdmission::with_artifacts(
            f.coordination.clone(),
            f.inbox.clone(),
            f.model.clone(),
            claim,
            f.layout.clone(),
            Default::default(),
            f.clock.clone(),
            artifacts.clone(),
        )
        .unwrap()
        .with_node_history(history.clone(), f.blobs.clone()),
    );
    f.processor = f
        .processor
        .with_group_rounds(rounds.clone(), artifacts.clone(), history.clone());
    let clock = f.clock.clone();
    let now = Arc::new(move || clock.now());
    let admission = WorkerTaskAdmission::with_rounds(
        f.inbox.clone(),
        rounds.clone(),
        f.coordination.clone(),
        now.clone(),
    )
    .with_node_history(history.clone(), f.blobs.clone())
    .unwrap();
    let mut config = GatewayStoreConfig::new(BackendId("model".into()));
    config.cursor_signing_key = Some(vec![42; 32]);
    config.now = now.clone();
    let reader = Arc::new(
        StoreTaskReader::with_group_archives(
            f.model.clone(),
            f.model.clone(),
            f.model.clone(),
            f.archive.clone(),
            f.layout.clone(),
            config,
            (artifacts, f.feed.clone()),
        )
        .unwrap()
        .with_group_projections(f.model.clone(), WorkerOutputReader::frozen_snapshot_formatter(f.archive.clone(), Arc::new(bcs_dist_a2a_output::A2aOutputAdapter)))
        .unwrap(),
    );
    let output = WorkerOutputReader::new(
        reader.clone(),
        f.archive.clone(),
        Arc::new(bcs_dist_a2a_output::A2aOutputAdapter),
    );
    let core = bcs_dist_gateway::DistGatewayCore::new(
        Arc::new(admission),
        Arc::new(output),
        f.coordination.clone(),
    );
    let gateway = Arc::new(
        DistGateway::new(Arc::new(core), directory.clone(), DistGatewayConfig::new(1)).unwrap().with_clock(now),
    );
    let strict = GroupGateway::new(gateway.clone(), policy.clone(), reader, ShardId(1));
    let discovery = GroupDiscovery::new(directory, policy.clone(), Default::default());
    let http = GatewayHttpConfig::new("http://localhost");
    let app = bcs_dist_gateway_http::router(gateway, http.clone())
        .merge(bcs_dist_gateway_http::group_router(
            Arc::new(strict),
            Arc::new(discovery),
            http,
        ))
        .layer(Extension(GatewayCaller {
            tenant: scope().tenant,
            caller: CallerContext::Bot(BotActor {
                bot_uuid: "caller".into(),
            }),
        }));
    let root = format!("{GROUPS_PREFIX}/editors");
    let route = format!("{root}/message:send");
    if matches!(story, Story::InvalidAnswer | Story::InitialTask) {
        let invalid = matches!(story, Story::InvalidAnswer);
        let nodes = Arc::new(group_dispatch_support::Nodes::default());
        nodes.empty_answer.store(invalid, Ordering::SeqCst);
        nodes.initial_task.store(!invalid, Ordering::SeqCst);
        let (client, server) = group_dispatch_support::loopback(nodes.clone()).await;
        let connector = group_dispatch_support::connector(&f, history, client);
        let process = tokio::spawn(async move { connector.run().await });
        let (status, response) = request(&app, Method::POST, &route, message("terminal-answer", None)).await;
        assert_eq!(status, StatusCode::OK, "{response}");
        let tid = response["task"]["id"].as_str().unwrap();
        let get = format!("{root}/tasks/{tid}");
        let (receive, expected) = if invalid { (None, "TASK_STATE_FAILED") } else {
            let subscription = app.clone().oneshot(Request::post(format!("{get}:subscribe"))
                .body(Body::empty()).unwrap()).await.unwrap();
            assert_eq!(subscription.status(), StatusCode::OK);
            (Some(tokio::spawn(axum::body::to_bytes(subscription.into_body(), 1 << 20))), "TASK_STATE_COMPLETED")
        };
        let terminal = tokio::time::timeout(std::time::Duration::from_secs(12), async {
            loop {
                f.step().await.unwrap();
                let (status, task) = request(&app, Method::GET, &get, Value::Null).await;
                assert_eq!(status, StatusCode::OK, "{task}");
                if task["status"]["state"] == expected { break task; }
                tokio::time::sleep(std::time::Duration::from_millis(10)).await;
            }
        }).await.expect("the original synchronous response must settle the round");
        if let Some(receive) = receive {
            let artifacts = terminal["artifacts"].as_array().unwrap();
            assert_eq!(artifacts.len(), 1);
            let artifact = &artifacts[0];
            assert_eq!(artifact["artifactId"], "review-first");
            assert_eq!(artifact["parts"], json!([{"text":"original review"}]));
            let body = tokio::time::timeout(std::time::Duration::from_secs(6), receive).await.unwrap().unwrap().unwrap();
            let frames: Vec<Value> = std::str::from_utf8(&body).unwrap().lines()
                .filter_map(|l| l.strip_prefix("data:")).map(|s| serde_json::from_str(s.trim()).unwrap()).collect();
            assert!(frames.iter().any(|f| &f["artifactUpdate"]["artifact"] == artifact), "{frames:?}");
            assert_eq!(frames.last().unwrap()["statusUpdate"]["status"]["state"], expected);
            assert!(nodes.reads.lock().unwrap().is_empty());
        }
        assert_eq!(nodes.wire.lock().unwrap().len(), if invalid { 1 } else { 2 });
        process.abort();
        server.abort();
        return;
    }
    if matches!(story, Story::Deadlines) {
        let mut context = None;
        for generation in 1..=58 {
            let (code, answer) = request(&app, Method::POST, &route, message(&format!("repeat-{generation}"), context.as_deref())).await;
            assert_eq!(code, StatusCode::OK, "round {generation}: {answer}");
            let sid = answer["task"]["contextId"].as_str().unwrap();
            if let Some(previous) = &context { assert_eq!(previous, sid); }
            context = Some(sid.to_owned());
            let tid = answer["task"]["id"].as_str().unwrap();
            // Expire before the first Worker dispatch. This walks the real
            // terminal/archive/next-license path without any remote timers.
            f.clock.0.fetch_add(60_001, Ordering::SeqCst);
            tokio::time::timeout(std::time::Duration::from_secs(12), async {
                loop {
                    f.step().await.unwrap();
                    let (status, task) = request(&app, Method::GET, &format!("{root}/tasks/{tid}"), Value::Null).await;
                    assert_eq!(status, StatusCode::OK, "{task}");
                    if task["status"]["state"] == "TASK_STATE_FAILED" { break; }
                    tokio::time::sleep(std::time::Duration::from_millis(3)).await;
                }
            }).await.unwrap_or_else(|_| panic!("round {generation} did not settle"));
        }
        return;
    }
    let card = format!("{root}/agent-card.json");
    let (status, result) = request(&app, Method::GET, &card, Value::Null).await;
    assert_eq!(status, StatusCode::OK, "{result}");
    assert_eq!(result["capabilities"]["streaming"], true);
    let first = message("first", None);
    let (status, result) = request(&app, Method::POST, &route, first.clone()).await;
    assert_eq!(status, StatusCode::OK, "{result}");
    let task = &result["task"];
    let sid = task["contextId"].as_str().unwrap();
    let tid = task["id"].as_str().unwrap();
    let get = format!("{root}/tasks/{tid}");
    assert_eq!(
        request(&app, Method::GET, &get, Value::Null).await.1["id"],
        tid
    );
    let list = request(&app, Method::GET, &format!("{root}/tasks"), Value::Null).await;
    assert_eq!(list.1["totalSize"], 1, "{list:?}");
    assert_eq!(list.1["tasks"][0]["id"], tid);
    assert_eq!(
        request(&app, Method::POST, &route, first.clone()).await.1["task"]["id"],
        tid
    );
    for (field, value) in [("historyLength", json!(1)), ("acceptedOutputModes", json!([])), ("waitTimeoutMillis", json!(10))] {
        let mut changed = first.clone(); changed["configuration"][field] = value;
        assert_eq!(request(&app, Method::POST, &route, changed).await.0, StatusCode::CONFLICT, "{field}");
    }
    let mut oversized = message("oversized", None);
    oversized["message"]["parts"][0]["text"] = json!("x".repeat(65_536));
    assert_eq!(request(&app, Method::POST, &route, oversized).await.0, StatusCode::PAYLOAD_TOO_LARGE);
    let busy = request(&app, Method::POST, &route, message("other", Some(sid))).await;
    assert_eq!(busy.0, StatusCode::CONFLICT, "{busy:?}");
    assert_eq!(busy.1["error"]["code"], "CONTEXT_BUSY");
    let rpc = json!({"jsonrpc":"2.0","id":"rpc","method":"GetTask","params":{"id":tid}});
    for path in ["/a2a/editors", "/a2a/agents/bot-research"] {
        let (_, result) = request(&app, Method::POST, path, rpc.clone()).await;
        assert_eq!(result["error"]["code"], -32001, "{result}");
    }
    policy.published.store(false, Ordering::SeqCst);
    assert_eq!(
        request(&app, Method::GET, &card, Value::Null).await.0,
        StatusCode::NOT_FOUND
    );
    assert_eq!(
        request(&app, Method::POST, &route, first).await.1["task"]["id"],
        tid
    );
    assert_eq!(
        request(&app, Method::POST, &route, message("denied", None))
            .await
            .0,
        StatusCode::FORBIDDEN
    );
    let did = Did(format!("{tid}.fsm:1:research:1"));
    let dispatch = tokio::time::timeout(std::time::Duration::from_secs(5), async {
        loop {
            f.step().await.unwrap();
            if let Some(rec) = f.dispatch.get(&did).await.unwrap() {
                break rec.view.spec;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("first committed dispatch");
    assert_eq!(dispatch.pool, PoolId("pool".into()));
    assert_eq!(dispatch.agent, binds[0].agent);
    assert_eq!(dispatch.source, binds[0].node);
    assert!(dispatch.downstream_context.is_none());
    let pin = dispatch.node_history.as_ref().unwrap();
    assert_eq!(pin.workflow, workflow);
    assert_eq!(pin.round.scope, scope());
    assert_eq!(pin.round.group, group);
    assert_eq!(pin.round.sid.0, sid);
    assert_eq!(pin.round.tid.0, tid);
    assert_eq!(pin.binding_version, binds[0].binding_version);
    let bytes = f.blobs.get(&pin.cut_manifest).await.unwrap().unwrap();
    assert_eq!(
        bcs_dist_encoding::blob_reference(&pin.cut_manifest.key, &bytes),
        pin.cut_manifest
    );
    let manifest: HistoryManifest = serde_json::from_slice(&bytes).unwrap();
    let cut = manifest.dispatch_cut(&dispatch, pin).unwrap();
    assert!(
        history
            .load_node_input(&pin.round, &pin.source, cut, &RoundBudgetProfile::v1())
            .await
            .unwrap()
            .entries
            .is_empty()
    );
    let nodes = Arc::new(group_dispatch_support::Nodes::default());
    let (client, server) = group_dispatch_support::loopback(nodes.clone()).await;
    bcs_test_support::contract::distributed::group_public::dist_group_agent_client_port_contract_tests(client.as_ref(), &bcs_service_api::port::dist_group_agent::GroupCallAuthority{dispatch:did,attempt:dispatch.attempt,binding:pin.clone()}).await.unwrap();
    let connector = group_dispatch_support::connector(&f, history, client);
    let engine = connector.clone();
    let process = tokio::spawn(async move { engine.run().await });
    let mut last = Value::Null;
    tokio::time::timeout(std::time::Duration::from_secs(20), async {
        loop {
            f.step().await.unwrap();
            let (code, read) = request(&app, Method::GET, &get, Value::Null).await;
            assert_eq!(code, StatusCode::OK, "{read}");
            last = read;
            if last["status"]["state"] == "TASK_STATE_COMPLETED" {
                break;
            }
            assert_ne!(last["status"]["state"], "TASK_STATE_FAILED", "{last}");
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
    })
    .await
    .unwrap_or_else(|_| {
        panic!(
            "no terminal proof, last={last} starts={:?} reads={:?}",
            nodes.starts.lock().unwrap(),
            nodes.reads.lock().unwrap()
        )
    });
    let (code, expanded) = request(&app, Method::GET, &format!("{root}/tasks?includeArtifacts=true"), Value::Null).await;
    assert_eq!(code, StatusCode::OK);
    let listed = expanded["tasks"].as_array().unwrap().iter().find(|row| row["id"] == tid).unwrap();
    assert_eq!(listed["artifacts"], last["artifacts"], "expanded cut must freeze the resolved GET projection");
    let products = last["artifacts"].as_array().unwrap();
    assert!(
        products.iter().any(|a| a["artifactId"] == "answer"
            && a["parts"] == json!([{"text":group_dispatch_support::product("review")}])),
        "{last}"
    );
    for i in 0..6 {
        let id = format!("batch-{i}");
        let part = products.iter().find(|a| a["artifactId"] == id).expect("batch artifact");
        assert_eq!(part["parts"][0]["text"].as_str().unwrap().len(), 50 * 1024);
    }
    assert!(!last.to_string().contains("private diagnostic"));
    use bcs_service_api::port::{
        dist_runtime::DistRuntimeControlPort, repo::distributed::group_round::GroupRoundRepoPort,
    };
    assert!(
        rounds
            .get(&pin.round)
            .await
            .unwrap()
            .unwrap()
            .terminal
            .is_some()
    );
    // A new licensed round replays each node's OWN interaction records only.
    policy.published.store(true, Ordering::SeqCst);
    let (code, next) = request(&app, Method::POST, &route, message("second", Some(sid))).await;
    assert_eq!(code, StatusCode::OK, "{next}");
    let next_tid = next["task"]["id"].as_str().unwrap();
    assert_ne!(next_tid, tid);
    let mut repaired = false;
    let mut load_tid = String::new();
    let uncertain_did = Did(format!("{next_tid}.fsm:2:review:1"));

    tokio::time::timeout(std::time::Duration::from_secs(20), async {
        loop {
            f.step().await.unwrap();
            if !repaired && nodes.indexed.load(Ordering::SeqCst) {
                use bcs_dist_worker::supervisor::{
                    DispatchSupervisor, SupervisorConfig, SupervisorPorts,
                };
                use bcs_service_api::port::repo::distributed::dispatch::DispatchQueuePort;
                use bcs_store_api::zset::ZSetStorePlugin;
                let state = f.dispatch.get(&uncertain_did).await.unwrap().unwrap();
                let handoff = state.view.execution.verification.unwrap();
                assert!(handoff.claim.is_some());
                assert!(matches!(handoff.key, VerificationKey::ByRequest { .. }));
                let partition = f.queue.partition_of(&uncertain_did);
                let pool = PoolId("pool".into());
                let key = f.layout.partition_verification(&pool, partition).unwrap();
                assert_eq!(
                    f.model
                        .remove(&key, std::slice::from_ref(&uncertain_did.0))
                        .await
                        .unwrap(),
                    1
                );
                f.clock.0.store(handoff.next_due.0, Ordering::SeqCst);
                let clock = f.clock.clone();
                let mut supervisor = DispatchSupervisor::new(
                    SupervisorPorts {
                        dispatch: f.dispatch.clone(),
                        sessions: f.coordination.clone(),
                        inbox: f.inbox.clone(),
                        membership: f.coordination.clone(),
                        scan_budget: f.scan_budget.clone(),
                        now: Arc::new(move || clock.now()),
                    },
                    SupervisorConfig {
                        shards: vec![ShardId(1)],
                        ..Default::default()
                    },
                )
                .unwrap();
                loop {
                    let report = supervisor.tick().await;
                    if report.verification_repairs > 0 {
                        break;
                    }
                    tokio::time::sleep(std::time::Duration::from_millis(5)).await;
                }
                assert!(
                    f.queue
                        .due_verifications(&pool, partition, std::num::NonZeroU32::MIN)
                        .await
                        .unwrap()
                        .contains(&uncertain_did)
                );
                let (code, load) =
                    request(&app, Method::POST, &route, message("capacity", None)).await;
                assert_eq!(code, StatusCode::OK, "{load}");
                load_tid = load["task"]["id"].as_str().unwrap().to_owned();
                *nodes.block_start.lock().unwrap() = Some(load_tid.clone());
                loop {
                    f.step().await.unwrap();
                    if nodes.normal_busy.load(Ordering::SeqCst) {
                        break;
                    }
                    tokio::time::sleep(std::time::Duration::from_millis(5)).await;
                }
                repaired = true;
                nodes.allow_index.notify_one();
            }
            let (code, task) = request(
                &app,
                Method::GET,
                &format!("{root}/tasks/{next_tid}"),
                Value::Null,
            )
            .await;
            assert_eq!(code, StatusCode::OK, "{task}");
            if task["status"]["state"] == "TASK_STATE_COMPLETED" {
                break;
            }
            assert_ne!(task["status"]["state"], "TASK_STATE_FAILED", "{task}");
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("next strict round");
    assert!(
        repaired,
        "the supervisor repaired the missing verifier hint"
    );
    assert_eq!(
        request(&app, Method::GET, &get, Value::Null).await.1,
        last,
        "old archived result changed"
    );
    assert_eq!(nodes.index_attempts.load(Ordering::SeqCst), 2);
    nodes.allow_normal.notify_one();
    tokio::time::timeout(std::time::Duration::from_secs(15), async {
        loop {
            f.step().await.unwrap();
            let (_, t) = request(
                &app,
                Method::GET,
                &format!("{root}/tasks/{load_tid}"),
                Value::Null,
            )
            .await;
            if t["status"]["state"] == "TASK_STATE_COMPLETED" {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
    })
    .await
    .expect("other session must finish");
    connector
        .drain(std::time::Duration::from_secs(3))
        .await
        .unwrap();
    process.await.unwrap().unwrap();
    let starts = nodes.starts.lock().unwrap();
    assert_eq!(
        starts
            .iter()
            .map(|a| a.binding.source.0.as_str())
            .collect::<Vec<_>>(),
        [
            "research", "review", "research", "review", "research", "review"
        ]
    );
    assert_eq!(nodes.reads.lock().unwrap().as_slice(), starts.as_slice());
    let wire = nodes.wire.lock().unwrap();
    assert_eq!(wire.len(), 6);
    for (i, (a, m)) in starts.iter().zip(wire.iter()).enumerate() {
        let parts = m["parts"].as_array().unwrap();
        assert_eq!(parts[0], json!({"text":"research this"}));
        let history = &parts.last().unwrap()["data"]["nodeHistory"]["entries"];
        assert_eq!(
            history.as_array().unwrap().len(),
            if (2..4).contains(&i) { 2 } else { 0 }
        );
        let other = if a.binding.source.0 == "review" {
            "research"
        } else {
            "review"
        };
        assert!(
            !history
                .to_string()
                .contains(&format!("{other} private diagnostic"))
        );
        if (2..4).contains(&i) {
            assert!(
                history
                    .to_string()
                    .contains(&format!("{} private diagnostic", a.binding.source.0))
            );
        }
        if a.binding.source.0 == "review" {
            let upstream = &parts[1]["data"]["upstream"];
            assert!(upstream.to_string().contains("research output"));
            assert!(!upstream.to_string().contains("private diagnostic"));
        }
    }
    server.abort();
}
