use super::*;
use bcs_service_api::port::repo::distributed::{admission::TerminalTaskEvidencePort, ownership::ShardLeasePort, session::{SessionStorePort, TaskPhase}};
use bcs_test_support::store_model::IO_MEASUREMENT_STAGE;
use tokio::sync::Notify;

fn answer() -> String {
    "0123456789".repeat(10)
}

struct StreamProbePeer {
    gate: Arc<Notify>,
    count: usize,
}

#[async_trait]
impl HttpDeliveryPeer for StreamProbePeer {
    fn validate_target(&self, _: &HttpCallTarget) -> bcs_service_api::ServiceResult<()> { Ok(()) }
    async fn send_message(&self, _: &HttpCallTarget, _: &a2a::SendMessageRequest) -> Result<a2a::SendMessageResponse, a2a::A2AError> {
        Err(a2a::A2AError::internal("unexpected unary send"))
    }
    async fn send_streaming_message(&self, _: &HttpCallTarget, request: &a2a::SendMessageRequest) -> Result<Events, a2a::A2AError> {
        self.gate.notified().await;
        let message = serde_json::to_value(&request.message).unwrap();
        let context = message.get("contextId").and_then(Value::as_str).unwrap_or(ASSIGNED);
        let tid = message["messageId"].as_str().unwrap();
        let text = answer();
        let deltas = if message["parts"][0]["text"] == "seed" { 0 } else { self.count };
        let mut events = Vec::new();
        events.push(
            json!({"task":{"id":tid,"contextId":context,"status":{"state":"TASK_STATE_WORKING"}}}),
        );
        for index in 0..deltas {
            let chunk = &text[index * text.len() / deltas..(index + 1) * text.len() / deltas];
            events.push(json!({"artifactUpdate":{"taskId":tid,"contextId":context,"artifact":{"artifactId":"out","parts":[{"text":chunk}]},"append":index>0,"lastChunk":index+1==deltas}}));
        }
        events.push(json!({"statusUpdate":{"taskId":tid,"contextId":context,"status":{"state":"TASK_STATE_COMPLETED","message":{"role":"ROLE_AGENT","messageId":"reply","parts":[{"text":text}]}}}}));
        let items: Vec<Result<a2a::StreamResponse, a2a::A2AError>> = events
            .into_iter()
            .map(|value| Ok(serde_json::from_value(value).unwrap()))
            .collect();
        Ok(Box::pin(stream::iter(items)))
    }
    async fn get_task(&self, _: &HttpCallTarget, _: &a2a::GetTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        Err(a2a::A2AError::internal("unexpected get_task"))
    }
    async fn cancel_task(&self, _: &HttpCallTarget, _: &a2a::CancelTaskRequest) -> Result<a2a::Task, a2a::A2AError> {
        Err(a2a::A2AError::internal("unexpected cancel_task"))
    }
    async fn subscribe_to_task(&self, _: &HttpCallTarget, _: &a2a::SubscribeToTaskRequest) -> Result<Events, a2a::A2AError> {
        Err(a2a::A2AError::internal("unexpected subscribe_to_task"))
    }
}

async fn drive(worker: &Fixture, app: &Router, id: &str, want: &str, stage: &'static str, allow_unknown: bool) -> Value {
    tokio::time::timeout(Duration::from_secs(180), async {
        loop {
            IO_MEASUREMENT_STAGE
                .scope("runtime", worker.runtime.tick())
                .await
                .unwrap();
            if let Err(error) = IO_MEASUREMENT_STAGE.scope(stage, worker.processor.tick()).await {
                assert!(
                    (allow_unknown || std::env::var_os("PROBE_LOSE_BATCH_REPLY").is_some() || std::env::var_os("PROBE_LOSE_WORKING_REPLY").is_some())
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
            let required_key = format!(":task:{id}");
            let published = worker.model.store_operations.lock().unwrap().iter().any(|row| {
                row.starts_with(stage)
                    && row.contains("|w|json.mutate_json|")
                    && row.ends_with(&required_key)
            });
            if published && r["result"]["status"]["state"] == want {
                if want == "TASK_STATE_WORKING" {
                    return r["result"].clone();
                }
                // A stream row alone can make GetTask appear terminal. Finish
                // the measurement only when the same durable evidence used by
                // admission is recoverable, including the archived answer.
                let scope = TaskScope { tenant: TenantId("t".into()), principal: PrincipalId("bot:caller".into()) };
                let evidence = IO_MEASUREMENT_STAGE.scope("probe",
                    worker.feed.terminal_evidence(&scope, &Tid(id.to_owned()))).await.unwrap();
                if evidence.is_some() {
                    return r["result"].clone();
                }
            }
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await
    .unwrap()
}

#[tokio::test]
async fn measure_stream_io() {
    let count = std::env::var("PROBE_DELTAS").unwrap_or_else(|_| "0".into()).parse().unwrap();
    run_probe(count, false).await;
}

#[tokio::test]
async fn zero_delta_worker_write_and_replay() {
    run_probe(0, false).await;
    run_probe(0, true).await;
}

#[tokio::test]
async fn one_text_delta_uses_the_committed_checkpoint_and_replays_a_lost_reply() {
    run_probe(1, false).await;
    run_probe(1, true).await;
}

async fn run_probe(count: usize, lose_append: bool) {
    let f = Fixture::with_coordination_documents(
        Arc::new(RunnerRegistry::new(DirectA2aRunner)),
        64,
        128,
        256,
        vec![ShardId(0)],
        |model| model,
    )
    .await;
    f.model.measure_io.store(true, Ordering::Relaxed);
    f.publisher.combined_owner_check.store(true, Ordering::SeqCst);
    let app = gateway(&f, Arc::new(Directory(AtomicBool::new(true))));
    let gate = Arc::new(Notify::new());
    let client = A2aDistAgentClient::new(
        Arc::new(AgentRoute("http://127.0.0.1:9000/rpc".into())),
        Arc::new(StreamProbePeer { gate: gate.clone(), count }),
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
        if count == 0 && text == "measure" {
            let view = IO_MEASUREMENT_STAGE.scope("queued_get", rpc(&app, "GetTask", json!({"id":tid}))).await;
            assert_eq!(view["result"]["status"]["state"], "TASK_STATE_SUBMITTED", "{view}");
            let log = f.model.store_operations.lock().unwrap();
            let reads: Vec<_> = log.iter().filter(|op| op.starts_with("queued_get|")).collect();
            assert!(reads.iter().any(|op| op.contains(":task:")), "{reads:?}");
            assert!(reads.iter().all(|op| !op.contains("|stream.")), "{reads:?}");
        }
        context = Some(
            r["result"]["task"]["contextId"]
                .as_str()
                .unwrap()
                .to_owned(),
        );
        drive(&f, &app, tid, "TASK_STATE_WORKING", "worker_start", false).await;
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
        let inject_append = lose_append && text == "measure";
        if inject_append {
            f.publisher.lose_append.store(true, Ordering::SeqCst);
        }
        let done = drive(&f, &app, tid, "TASK_STATE_COMPLETED", "worker_final", inject_append).await;
        if inject_append {
            let requests = f.publisher.append_requests.lock().unwrap();
            let first_output = requests.iter().find(|r| r.events.iter().any(|e| e.tid.0 == tid)).unwrap();
            let same_effect = requests.iter().filter(|r| r.source.effect_id == first_output.source.effect_id).count();
            assert!(same_effect >= 2, "lost output reply must replay the same effect");
        }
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
            for row in f.model.probe_output_events.lock().unwrap().iter() {
                let event: OutputEvent = serde_json::from_value(row.clone()).unwrap();
                if event.tid.0 != tid {
                    continue;
                }
                if let OutputBody::Artifact { class: OutputClass::Output, update, .. } = event.body {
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
            if count == 1 && !inject_append {
                let before_delta_output: Vec<_> = log.iter()
                    .filter(|op| op.starts_with("worker_final|"))
                    .take_while(|op| !(op.contains("|stream.append|") && op.contains(":ev:")))
                    .collect();
                let commit = before_delta_output.iter().rposition(|op|
                    op.contains("|w|") && op.contains(":ckpt:")).expect("Delta checkpoint write");
                assert!(before_delta_output[commit + 1..].iter().all(|op| !op.contains(":ckpt:")),
                    "unexpected checkpoint read before publishing the committed Delta: {before_delta_output:?}");
            }
            if count == 0 && !lose_working {
                // The tick may first replay the preceding task. Start the count
                // when the Worker fetches this task's Start from the inbox.
                let start: Vec<_> = log.iter().filter(|op| op.starts_with("worker_start|"))
                    .skip_while(|op| !op.contains("|stream.range|") || !op.contains(":inbox:"))
                    .collect();
                assert_eq!(start.iter().filter(|op| op.contains("|r|")).count(), 3, "{start:?}");
                assert!(start.iter().all(|op| !op.contains(":spec:")), "{start:?}");
                assert_eq!(start.iter().filter(|op| op.contains("|w|")).count(), 6, "{start:?}");
                assert!(start.iter().all(|op| !op.contains(":effect-completion:")));
                assert!(log.iter().all(|op| !op.contains(":task-display-ev:")));
                assert!(log.iter().all(|op| !op.contains(":output-head:") && !op.contains(":dispatch-journal:")));
                if !inject_append {
                    let final_ops: Vec<_> = log.iter().filter(|op| op.starts_with("worker_final|")).collect();
                    let reads: Vec<_> = final_ops.iter().filter(|op| op.contains("|r|")).collect();
                    assert_eq!(reads.len(), 8, "{final_ops:?}");
                    assert_eq!(reads.iter().filter(|op| op.contains(":ckpt:")).count(), 4);
                    assert_eq!(reads.iter().filter(|op| op.contains(":inbox:")).count(), 3);
                    assert_eq!(reads.iter().filter(|op| op.contains(":admission:")).count(), 1);
                    assert_eq!(final_ops.iter().filter(|op| op.contains("|w|")).count(), 7);
                    assert!(final_ops.iter().all(|op| !op.contains(":effect-completion:")));
                    assert!(final_ops.iter().all(|op| !op.contains(":task-terminal-publish:")));
                }
            }
            if count == 0 && !lose_working {
                let mut start = log.iter().skip_while(|op| {
                    !op.starts_with("worker_start|w|json.mutate_json|") || !op.contains(":ckpt:")
                });
                assert!(start.next().is_some(), "Start must commit a checkpoint");
                let checkpoint_reads: Vec<_> = start
                    .take_while(|op| {
                        !op.starts_with("worker_final|w|json.mutate_json|") || !op.contains(":ckpt:")
                    })
                    .filter(|op| {
                        (op.starts_with("worker_start|r|") || op.starts_with("worker_final|r|"))
                            && op.contains(":ckpt:")
                    })
                    .collect();
                assert!(checkpoint_reads.is_empty(), "Start checkpoint rereads: {checkpoint_reads:?}");
            }
            for event in log {
                println!("TRACE|{event}");
            }
        }
    }
    connector.drain(Duration::from_secs(3)).await.unwrap();
    process.await.unwrap().unwrap();
}
