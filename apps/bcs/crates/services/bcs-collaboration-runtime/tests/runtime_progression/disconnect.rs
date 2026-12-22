use super::*;
use bcs_service_api::StateMachineDispatchStatus as Status;

const BOT: &str = "driver-bot";

struct Connections {
    bot: &'static str,
    current: StdMutex<Option<&'static str>>,
    reconnect_after_probe: AtomicBool,
    accepted: Arc<RecordingDelivery>,
    direct: AtomicUsize,
    send_error: StdMutex<Option<ServiceError>>,
    pause: AtomicBool,
    enqueued: Notify,
    release: Notify,
}

#[async_trait]
impl BotDeliveryPort for Connections {
    async fn is_available(&self, _: &BotDeliveryTarget) -> bool {
        self.current.lock().unwrap().is_some()
    }

    async fn connection_identity(&self, target: &BotDeliveryTarget) -> Option<String> {
        assert_eq!(target.bot_id(), self.bot);
        let mut current = self.current.lock().unwrap();
        let id = current.map(str::to_string);
        if self.reconnect_after_probe.swap(false, Ordering::SeqCst) { *current = Some("b"); }
        id
    }

    async fn deliver_on_connection(&self, cmd: BotDeliveryCommand, connection: &str) -> ServiceResult<BotDeliveryResult> {
        assert_eq!(self.connection_identity(&cmd.target).await.as_deref(), Some(connection));
        if let Some(error) = self.send_error.lock().unwrap().take() {
            *self.current.lock().unwrap() = Some("b");
            return if matches!(error, ServiceError::DeliveryNotSent { .. }) {
                Ok(BotDeliveryResult { target_bot_id: self.bot.into(), delivered: false, error: Some(error) })
            } else {
                Err(error)
            };
        }
        let result = self.accepted.deliver(cmd).await;
        if self.pause.swap(false, Ordering::SeqCst) {
            self.enqueued.notify_one();
            self.release.notified().await;
        }
        result
    }

    async fn deliver(&self, cmd: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
        self.direct.fetch_add(1, Ordering::SeqCst);
        if !self.is_available(&cmd.target).await {
            return Err(ServiceError::BotNotConnected(self.bot.into()));
        }
        self.accepted.deliver(cmd).await
    }
}

async fn setup() -> (Harness, Arc<Connections>, Arc<RecordingResultPublisher>) {
    let (h, io, sink, _) = setup_with_runs().await;
    (h, io, sink)
}

async fn setup_with_runs() -> (Harness, Arc<Connections>, Arc<RecordingResultPublisher>, Arc<FaultyRuns>) {
    setup_for(test_group(), BOT).await
}

async fn setup_for(fixture: Group, bot: &'static str)
    -> (Harness, Arc<Connections>, Arc<RecordingResultPublisher>, Arc<FaultyRuns>) {
    let (mut h, runs) = harness(&[]).await;
    let io = Arc::new(Connections {
        bot, reconnect_after_probe: AtomicBool::new(false), direct: AtomicUsize::new(0),
        current: StdMutex::new(Some("a")), accepted: h.delivery.clone(), pause: AtomicBool::new(false),
        send_error: StdMutex::new(None), enqueued: Notify::new(), release: Notify::new(),
    });
    let group = Arc::new(GroupStore::new());
    group.upsert(fixture).await.unwrap();
    let sink = Arc::new(RecordingResultPublisher::default());
    h.runtime = test_runtime!(h.definitions.clone(), h.store.clone(), runs.clone(), h.store.clone(), group,
        h.sessions.clone(), io.clone(), noop_judge()).with_websocket_dispatch_pinning()
        .with_result_publisher(sink.clone());
    (h, io, sink, runs)
}

fn opted_in(attempts: i32) -> String {
    single_node_yaml().replace("max_attempts: 3", &format!("max_attempts: {attempts}"))
        .replace("graph_mode: acyclic", "graph_mode: acyclic\n    extensions: {bcs_ws_worker_wait_ms: 15000}")
}

async fn start(h: &Harness, attempts: i32) -> StateMachineRun {
    let yaml = opted_in(attempts);
    h.runtime.start_state_machine_run(run_result_recovery::chat(h, yaml).await).await.unwrap().view.run
}

#[tokio::test]
async fn conformance_connection_loss_waits_for_acceptance_and_notifies_once() {
    let (h, io, sink) = setup().await;
    io.pause.store(true, Ordering::SeqCst);
    let (run, _) = tokio::join!(start(&h, 1), async {
        io.enqueued.notified().await;
        *io.current.lock().unwrap() = Some("b");
        h.runtime.handle_bot_disconnect("other-bot", "a", &|| false).await.unwrap();
        h.runtime.handle_bot_disconnect(BOT, "old", &|| false).await.unwrap();
        let (a, b, ()) = tokio::join!(
            h.runtime.handle_bot_disconnect(BOT, "a", &|| false),
            h.runtime.handle_bot_disconnect(BOT, "a", &|| false),
            async {
                // The grace expires before the acceptance write. A Delivering
                // checkpoint must neither fail nor lose the disconnect fact.
                tokio::time::sleep(Duration::from_millis(2100)).await;
                assert!(sink.results.lock().await.is_empty());
                io.release.notify_one();
            });
        a.unwrap();
        b.unwrap();
    });
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Failed);
    assert_eq!(io.direct.load(Ordering::SeqCst), 0);
    assert_eq!(h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap().status, Status::Delivered);
    terminal(&h, 0, &run, "late output").await.unwrap();
    recover(&h).await;
    let calls = sink.results.lock().await;
    assert_eq!(calls.len(), 1);
    let result: Value = serde_json::from_str(calls[0].content.lines().nth(1).unwrap()).unwrap();
    assert_eq!(result["reason"], "node_failed");
    assert_eq!(result["attempt"], 0);
    assert_eq!(result["node_id"], "answer");
    assert!(h.store.get_node_run(&run.run_id, "answer").await.unwrap().unwrap().artifact_text.is_none());
}

#[tokio::test]
async fn callback_during_grace_wins_and_disconnect_cannot_revive_run() {
    let (h, io, sink) = setup().await;
    let run = start(&h, 1).await;
    *io.current.lock().unwrap() = Some("b");
    let (loss, _) = tokio::join!(h.runtime.handle_bot_disconnect(BOT, "a", &|| false), async {
        tokio::time::sleep(Duration::from_millis(50)).await;
        terminal(&h, 0, &run, "finished").await.unwrap();
    });
    loss.unwrap();
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Completed);
    assert_eq!(sink.commands.lock().await.len(), 1);
    assert!(sink.results.lock().await.is_empty());
}

#[tokio::test]
async fn ordinary_or_retryable_nodes_keep_the_original_request_across_reconnect() {
    for yaml in [single_node_yaml(), single_node_yaml().replace("max_attempts: 3", "max_attempts: 1"), opted_in(2)] {
        let (h, io, sink) = setup().await;
        let run = h.runtime.start_state_machine_run(run_result_recovery::chat(&h, yaml).await).await.unwrap().view.run;
        *io.current.lock().unwrap() = Some("b");
        h.runtime.handle_bot_disconnect(BOT, "a", &|| false).await.unwrap();
        let node = h.store.get_node_run(&run.run_id, "answer").await.unwrap().unwrap();
        assert_eq!((node.status, node.attempt), (StateMachineNodeStatus::Running, 0));
        assert_eq!(h.delivery.commands.lock().await.len(), 1);
        assert_eq!(io.direct.load(Ordering::SeqCst), 1);
        terminal(&h, 0, &run, "original callback").await.unwrap();
        assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Completed);
        assert!(sink.results.lock().await.is_empty());
    }
}

struct LegacyDelivery(Arc<RecordingDelivery>);

#[async_trait]
impl BotDeliveryPort for LegacyDelivery {
    async fn is_available(&self, _: &BotDeliveryTarget) -> bool { true }

    async fn deliver(&self, cmd: BotDeliveryCommand) -> ServiceResult<BotDeliveryResult> {
        self.0.deliver(cmd).await
    }
}

#[tokio::test]
async fn adapters_without_connection_pinning_still_dispatch_even_with_an_opt_in() {
    for yaml in [single_node_yaml(), opted_in(1)] {
        let (mut h, runs) = harness(&[]).await;
        let group = Arc::new(GroupStore::new());
        group.upsert(test_group()).await.unwrap();
        h.runtime = test_runtime!(h.definitions.clone(), h.store.clone(), runs, h.store.clone(), group,
            h.sessions.clone(), Arc::new(LegacyDelivery(h.delivery.clone())), noop_judge())
            .with_result_publisher(Arc::new(RecordingResultPublisher::default()));
        let run = h.runtime.start_state_machine_run(run_result_recovery::chat(&h, yaml).await).await.unwrap().view.run;
        let saved = h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap();
        assert_eq!(saved.status, Status::Delivered);
        assert_eq!(h.delivery.commands.lock().await.len(), 1);
        terminal(&h, 0, &run, "original callback").await.unwrap();
        assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Completed);
    }
}

#[tokio::test]
async fn opted_in_definition_cannot_pin_service_runs_or_creatorless_chat() {
    for service in [false, true] {
        let (h, io, _) = setup().await;
        let mut cmd = if service {
            command(opted_in(1), false)
        } else {
            run_result_recovery::chat(&h, opted_in(1)).await
        };
        cmd.caller_id = service.then(|| BOT.into());
        let run = h.runtime.start_state_machine_run(cmd).await.unwrap().view.run;
        assert_eq!(run.session_activation_count.is_some(), service);
        assert_eq!(io.direct.load(Ordering::SeqCst), 1);
        h.runtime.handle_bot_disconnect(BOT, "a", &|| false).await.unwrap();
        assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    }
}

#[tokio::test]
async fn offline_pending_dispatch_waits_without_lease_writes_and_demotion_is_not_a_failure() {
    let (h, io, sink) = setup().await;
    *io.current.lock().unwrap() = None;
    let run = start(&h, 1).await;
    h.runtime.handle_bot_disconnect(BOT, "a", &|| false).await.unwrap();
    for _ in 0..5 { recover(&h).await; }
    let pending = h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap();
    assert_eq!((pending.status, pending.lease_token), (Status::Pending, 0));
    assert!(h.delivery.commands.lock().await.is_empty());
    *io.current.lock().unwrap() = Some("b");
    recover(&h).await;
    let sent = h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap();
    assert_eq!(sent.status, Status::Delivered);
    assert_eq!(sent.payload, pending.payload);
    h.runtime.handle_bot_disconnect(BOT, "b", &|| true).await.unwrap();
    h.runtime.handle_bot_disconnect(BOT, "b", &|| false).await.unwrap();
    terminal(&h, 0, &run, "finished").await.unwrap();
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Completed);
    assert!(sink.results.lock().await.is_empty());
}

async fn offline_worker(wait: u64)
    -> (Harness, Arc<Connections>, Arc<RecordingResultPublisher>, StateMachineRun) {
    let group = session_collaboration_group(GroupStrategy::ManagerWorker);
    let (h, io, sink, _) = setup_for(group.clone(), "worker-bot").await;
    *io.current.lock().unwrap() = None;
    let session = h.sessions.create_or_reactivate(CreateOrReactivateCommand {
        group_id: group.id, session_id: None,
        params: NewSessionParams { session_kind: SessionKind::Chat, participants: group.participants, ..Default::default() },
    }).await.unwrap().session;
    let yaml = opted_in(1).replace("driver-bot", "worker-bot")
        .replace("bcs_ws_worker_wait_ms: 15000", &format!("bcs_ws_worker_wait_ms: {wait}"));
    let mut cmd = command(yaml, false);
    cmd.session_id = Some(session.id);
    cmd.caller_id = Some(BOT.into());
    let run = h.runtime.start_state_machine_run(cmd).await.unwrap().view.run;
    (h, io, sink, run)
}

#[tokio::test]
async fn ordinary_offline_dispatch_keeps_the_adapters_original_rejection() {
    let (h, io, _) = setup().await;
    *io.current.lock().unwrap() = None;
    let yaml = single_node_yaml().replace("max_attempts: 3", "max_attempts: 1");
    let cmd = run_result_recovery::chat(&h, yaml).await;
    assert!(h.runtime.start_state_machine_run(cmd).await.is_err());
    assert_eq!(io.direct.load(Ordering::SeqCst), 1);
    assert!(h.store.list_running_runs(None, 1).await.unwrap().is_empty());
}

#[tokio::test]
async fn offline_worker_wait_rechecks_the_connection_under_claim() {
    for reconnect in [false, true] {
        let (h, io, sink, run) = offline_worker(250).await;
        let pending = h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap();
        assert_eq!((pending.status, pending.lease_token), (Status::Pending, 0));
        assert_eq!(pending.payload.deadline_ms - pending.payload.started_at_ms, 60_000);
        tokio::time::sleep(Duration::from_millis(260)).await;
        let now = bcs_protocol::now_ms();
        let owner = h.store.claim_node_dispatch(&run.run_id, "answer", 0, "other".into(), now, now + 5000).await.unwrap().unwrap();
        recover(&h).await;
        assert!(sink.results.lock().await.is_empty());
        assert!(h.store.release_node_dispatch(&owner).await.unwrap());
        io.reconnect_after_probe.store(reconnect, Ordering::SeqCst);
        recover(&h).await;
        recover(&h).await;
        let saved = h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap();
        assert_eq!(saved.payload, pending.payload);
        assert!(saved.lease_owner.is_none());
        let status = h.store.get_run(&run.run_id).await.unwrap().unwrap().status;
        let notices = sink.results.lock().await;
        if reconnect {
            assert_eq!(io.direct.load(Ordering::SeqCst), 0);
            assert_eq!((saved.status, status), (Status::Delivered, StateMachineRunStatus::Running));
            assert_eq!(h.delivery.commands.lock().await.len(), 1);
            assert!(notices.is_empty());
        } else {
            assert_eq!((saved.status, status), (Status::Failed, StateMachineRunStatus::Failed));
            assert!(h.delivery.commands.lock().await.is_empty());
            assert_eq!(notices.len(), 1);
            let result: Value = serde_json::from_str(notices[0].content.lines().nth(1).unwrap()).unwrap();
            assert_eq!(result["reason"], "node_failed");
            assert_eq!(result["node_id"], "answer");
        }
    }
}

#[tokio::test]
async fn worker_wait_rejects_invalid_values_and_never_shortens_creator_wait() {
    let (h, io, sink) = setup().await;
    *io.current.lock().unwrap() = None;
    let yaml = |value: &str| single_node_yaml().replace("max_attempts: 3", "max_attempts: 1")
        .replace("graph_mode: acyclic", &format!("graph_mode: acyclic\n    extensions: {{bcs_ws_worker_wait_ms: {value}}}"));
    for value in ["0", "-1", "true", "'1000'"] {
        let cmd = run_result_recovery::chat(&h, yaml(value)).await;
        let error = h.runtime.start_state_machine_run(cmd).await.unwrap_err();
        assert!(error.to_string().contains("bcs_ws_worker_wait_ms"), "{error}");
    }
    let cmd = run_result_recovery::chat(&h, yaml("1")).await;
    let run = h.runtime.start_state_machine_run(cmd).await.unwrap().view.run;
    tokio::time::sleep(Duration::from_millis(10)).await;
    recover(&h).await;
    let pending = h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap();
    assert_eq!((pending.status, pending.lease_token), (Status::Pending, 0));
    assert!(sink.results.lock().await.is_empty());
}

#[tokio::test]
async fn pin_lost_before_enqueue_recovers_only_a_provably_unsent_request() {
    let (h, io, sink) = setup().await;
    *io.send_error.lock().unwrap() = Some(ServiceError::DeliveryNotSent { code: "connection_lost", retryable: true });
    let run = start(&h, 1).await;
    let pending = h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap();
    assert_eq!(pending.status, Status::Pending);
    assert!(pending.lease_owner.is_none());
    assert!(h.delivery.commands.lock().await.is_empty());
    recover(&h).await;
    h.runtime.handle_bot_disconnect(BOT, "a", &|| false).await.unwrap();
    let sent = h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap();
    assert_eq!(sent.status, Status::Delivered);
    assert_eq!(sent.payload, pending.payload);
    assert_eq!(sent.lease_token, pending.lease_token + 1);
    terminal(&h, 0, &run, "current reply").await.unwrap();
    assert!(sink.results.lock().await.is_empty());

    let (h, io, _) = setup().await;
    *io.send_error.lock().unwrap() = Some(ServiceError::InternalError("receipt uncertain".into()));
    let cmd = run_result_recovery::chat(&h, opted_in(1)).await;
    assert!(h.runtime.start_state_machine_run(cmd).await.is_err());
    h.runtime.handle_bot_disconnect(BOT, "a", &|| false).await.unwrap();
    recover(&h).await;
    let run = h.store.list_running_runs(None, 1).await.unwrap().remove(0);
    let unknown = h.store.get_node_dispatch(&run.run_id, "answer", 0).await.unwrap().unwrap();
    assert_eq!(unknown.status, Status::Delivering);
    assert!(h.delivery.commands.lock().await.is_empty());
}

#[tokio::test]
async fn stalled_confirmation_does_not_block_other_verified_requests() {
    let (h, io, sink) = setup().await;
    let accepted = start(&h, 1).await;
    io.pause.store(true, Ordering::SeqCst);
    let (pending, _) = tokio::join!(start(&h, 1), async {
        io.enqueued.notified().await;
        let (loss, ()) = tokio::join!(h.runtime.handle_bot_disconnect(BOT, "a", &|| false), async {
            tokio::time::timeout(Duration::from_secs(5), async {
                while sink.results.lock().await.is_empty() {
                    tokio::time::sleep(Duration::from_millis(10)).await;
                }
            }).await.expect("confirmed request must progress while the other ACK is blocked");
            assert_eq!(h.store.get_run(&accepted.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Failed);
            io.release.notify_one();
        });
        loss.unwrap();
    });
    assert_eq!(h.store.get_run(&pending.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Failed);
    assert_eq!(sink.results.lock().await.len(), 2);
}

#[tokio::test]
async fn demotion_during_callback_grace_prevents_a_late_failure_write() {
    let (h, _, sink) = setup().await;
    let run = start(&h, 1).await;
    let demoted = AtomicBool::new(false);
    let lost = || demoted.load(Ordering::SeqCst);
    let (result, ()) = tokio::join!(biased;
        h.runtime.handle_bot_disconnect(BOT, "a", &lost),
        async { demoted.store(true, Ordering::SeqCst); }
    );
    result.unwrap();
    assert!(sink.results.lock().await.is_empty());
    let node = h.store.get_node_run(&run.run_id, "answer").await.unwrap().unwrap();
    assert_eq!((node.status, node.attempt), (StateMachineNodeStatus::Running, 0));
    terminal(&h, 0, &run, "finished").await.unwrap();
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Completed);
}

#[path = "disconnect_recovery.rs"]
mod disconnect_recovery;
