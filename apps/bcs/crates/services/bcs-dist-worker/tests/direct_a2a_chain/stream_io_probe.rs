use super::*;
use bcs_service_api::port::repo::distributed::{ownership::ShardLeasePort, session::{SessionStorePort, TaskPhase}};
use bcs_test_support::store_model::IO_MEASUREMENT_STAGE;
use tokio::sync::Notify;

fn answer() -> String {
    "0123456789".repeat(10)
}

async fn stream_agent(
    State((gate, count)): State<(Arc<Notify>, usize)>,
    Json(request): Json<Value>,
) -> impl IntoResponse {
    assert_eq!(request["method"], "SendStreamingMessage");
    gate.notified().await;
    let message = &request["params"]["message"];
    let context = &message["contextId"];
    let tid = message["messageId"].as_str().unwrap();
    let text = answer();
    let deltas = if message["parts"][0]["text"] == "seed" {
        0
    } else {
        count
    };
    let mut events = Vec::new();
    events.push(
        json!({"task":{"id":tid,"contextId":context,"status":{"state":"TASK_STATE_WORKING"}}}),
    );
    for index in 0..deltas {
        let chunk = &text[index * text.len() / deltas..(index + 1) * text.len() / deltas];
        events.push(json!({"artifactUpdate":{"taskId":tid,"contextId":context,"artifact":{"artifactId":"out","parts":[{"text":chunk}]},"append":index>0}}));
    }
    events.push(json!({"statusUpdate":{"taskId":tid,"contextId":context,"status":{"state":"TASK_STATE_COMPLETED","message":{"role":"ROLE_AGENT","messageId":"reply","parts":[{"text":text}]}}}}));
    let wire: String = events
        .into_iter()
        .map(|result| {
            format!(
                "data: {}\n\n",
                json!({"jsonrpc":"2.0","id":request["id"],"result":result})
            )
        })
        .collect();
    ([("content-type", "text/event-stream")], Body::from(wire))
}

async fn drive(worker: &Fixture, app: &Router, id: &str, want: &str, stage: &'static str) -> Value {
    tokio::time::timeout(Duration::from_secs(180), async {
        loop {
            IO_MEASUREMENT_STAGE
                .scope("runtime", worker.runtime.tick())
                .await
                .unwrap();
            if let Err(error) = IO_MEASUREMENT_STAGE.scope(stage, worker.processor.tick()).await {
                assert!(
                    (std::env::var_os("PROBE_LOSE_BATCH_REPLY").is_some() || std::env::var_os("PROBE_LOSE_WORKING_REPLY").is_some())
                        && error.code == "store_outcome_unknown",
                    "{error:?}"
                );
                // The injected write succeeded. Drive the next supervised tick
                // so it resolves the stable commit id against the stored head.
            }
            let r = IO_MEASUREMENT_STAGE
                .scope("probe", rpc(app, "GetTask", json!({"id":id})))
                .await;
            assert_ne!(r["result"]["status"]["state"], "TASK_STATE_FAILED", "{r}");
            let required_key = if want == "TASK_STATE_WORKING" {
                format!(":task:{id}")
            } else {
                format!(":task-terminal-publish:{id}")
            };
            let published = worker.model.store_operations.lock().unwrap().iter().any(|row| {
                row.starts_with(stage)
                    && row.contains("|w|json.mutate_json|")
                    && row.ends_with(&required_key)
            });
            if published && r["result"]["status"]["state"] == want {
                return r["result"].clone();
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await
    .unwrap()
}

#[tokio::test]
async fn measure_stream_io() {
    let f = Fixture::with_coordination_documents(
        Arc::new(RunnerRegistry::new(DirectA2aRunner)),
        64,
        128,
        256,
        vec![ShardId(0)],
        |model| model,
        bcs_dist_store::task_feed::TaskFeedConfig {
            defer_append_head_update: std::env::var_os("PROBE_DEFER_HEAD").is_some(),
            compact_terminal_publication: std::env::var_os("PROBE_COMPACT_PUBLICATION").is_some(),
            ..Default::default()
        },
    )
    .await;
    f.model.measure_io.store(true, Ordering::Relaxed);
    f.publisher.combined_control.store(true, Ordering::SeqCst);
    let app = gateway(&f, Arc::new(Directory(AtomicBool::new(true))));
    let gate = Arc::new(Notify::new());
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", 0))
        .await
        .unwrap();
    let addr = listener.local_addr().unwrap();
    let count: usize = std::env::var("PROBE_DELTAS")
        .unwrap_or_else(|_| "0".into())
        .parse()
        .unwrap();
    let route = Router::new()
        .route("/rpc", post(stream_agent))
        .with_state((gate.clone(), count));
    let server = tokio::spawn(async move { axum::serve(listener, route).await.unwrap() });
    let client = A2aDistAgentClient::new(
        Arc::new(AgentRoute(format!("http://{addr}/rpc"))),
        OutboundUrlGuard::new(false, true),
        None,
    );
    let mut config = ConnectorConfig::new(
        Instance {
            node: "connector".into(),
            incarnation: "1".into(),
        },
        PoolId("pool".into()),
    );
    config.poll_interval = Duration::from_millis(30);
    config.receive_timeout = Duration::from_millis(30);
    config.control_address = "http://connector.example.test".into();
    let connector = ConnectorEngine::new(
        config,
        ConnectorPorts {
            now: {
                let clock = f.clock.clone();
                Arc::new(move || bcs_dist_store::inbox::Clock::now(clock.as_ref()))
            },
            queue: Arc::new(f.queue.clone()),
            inbox: f.inbox.clone(),
            agent: Arc::new(client),
            membership: f.coordination.clone(),
            partitions: f.partitions.clone(),
            peers: Arc::new(NoConnectorPeers),
            blobs: f.archive.clone(),
            rules: Arc::new(DistConnectorRules),
        },
    )
    .unwrap();
    let run = connector.clone();
    let process = tokio::spawn(async move { run.run().await });
    f.warm().await;
    let ownership = f.coordination.current(ShardId(0)).await.unwrap().unwrap().claim.owner;
    let mut context = None;
    for text in ["seed", "measure"] {
        f.model.store_operations.lock().unwrap().clear();
        let r = IO_MEASUREMENT_STAGE
            .scope("gateway", send(&app, text, context.as_deref(), None))
            .await;
        let tid = r["result"]["task"]["id"].as_str().unwrap();
        context = Some(
            r["result"]["task"]["contextId"]
                .as_str()
                .unwrap()
                .to_owned(),
        );
        drive(&f, &app, tid, "TASK_STATE_WORKING", "worker_start").await;
        gate.notify_one();
        tokio::time::timeout(Duration::from_secs(15), async {
            loop {
                if f.model
                    .store_operations
                    .lock()
                    .unwrap()
                    .iter()
                    .any(|s| s.contains("|zset.remove|") && s.ends_with(":held"))
                {
                    break;
                }
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
        })
        .await
        .unwrap();

        let lose_working = text == "measure" && std::env::var_os("PROBE_LOSE_WORKING_REPLY").is_some();
        if lose_working {
            f.sessions.lose_commit.store(true, Ordering::SeqCst);
        }
        let done = drive(&f, &app, tid, "TASK_STATE_COMPLETED", "worker_final").await;
        if lose_working {
            let lost = f.sessions.lost.lock().unwrap();
            assert_eq!(lost.len(), 1);
            assert!(lost[0].candidate.outbox.as_ref().unwrap().effects.is_empty());
            assert!(lost[0].candidate.tasks.iter().any(|t| t.phase == TaskPhase::Running));
        }
        assert_eq!(done["artifacts"][0]["parts"][0]["text"], answer());
        if text == "measure" && std::env::var_os("PROBE_TO_RELEASE").is_some() {
            let before = f.sessions.release_calls.load(Ordering::SeqCst);
            tokio::time::timeout(Duration::from_secs(30), async {
                while f.sessions.release_calls.load(Ordering::SeqCst) == before {
                    IO_MEASUREMENT_STAGE.scope("runtime", f.runtime.tick()).await.unwrap();
                    IO_MEASUREMENT_STAGE.scope("worker_cleanup", f.processor.tick()).await.unwrap();
                    tokio::time::sleep(Duration::from_millis(5)).await;
                }
            }).await.unwrap();
            let sid = Sid(context.clone().unwrap());
            let head = IO_MEASUREMENT_STAGE.scope("probe", f.sessions.load(&sid)).await.unwrap().unwrap();
            // The latest Worker retains Done and the confirmed outbox until
            // the next business commit, even after releasing local state.
            assert!(head.checkpoint.tasks.iter().any(|task| task.tid.0 == tid && task.phase == TaskPhase::Done));
            assert_eq!(head.owner, ownership);
        }
        if text == "seed" {
            for _ in 0..16 {
                f.step().await.unwrap();
                tokio::time::sleep(Duration::from_millis(5)).await;
            }
        } else {
            let current = IO_MEASUREMENT_STAGE.scope("probe", f.coordination.current(ShardId(0))).await.unwrap().unwrap();
            assert_eq!(current.claim.owner, ownership);
            let mut groups = std::collections::BTreeMap::<u64, usize>::new();
            let mut fragments = Vec::new();
            for row in f.model.probe_display_events.lock().unwrap().iter() {
                let event: OutputEvent = serde_json::from_value(row.clone()).unwrap();
                if event.tid.0 != tid {
                    continue;
                }
                if let OutputBody::Artifact { update, .. } = event.body {
                    *groups.entry(event.id.commit.0).or_default() += 1;
                    let payload = match update {
                        ArtifactUpdate::Upsert { content } => content,
                        ArtifactUpdate::AppendText { delta } => delta,
                        _ => panic!("unexpected output encoding"),
                    };
                    let Payload::Inline(value) = payload else {
                        panic!("expected inline text");
                    };
                    fragments.push(value.as_str().unwrap().to_owned());
                }
            }
            assert_eq!(fragments.concat(), answer());
            assert_eq!(fragments.len(), count.max(1));
            let lengths = groups.values().copied().collect::<Vec<_>>();
            println!("BATCHES|{lengths:?}");
            let log = f.model.store_operations.lock().unwrap().clone();
            for event in log {
                println!("TRACE|{event}");
            }
        }
    }
    connector.drain(Duration::from_secs(3)).await.unwrap();
    process.await.unwrap().unwrap();
    server.abort();
}
