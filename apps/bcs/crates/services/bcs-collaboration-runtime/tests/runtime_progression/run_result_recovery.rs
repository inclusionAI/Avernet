use super::*;
use bcs_service_api::{CancelStateMachineRunCommand, CreatorRunAccess, RunResultCommand,
    RunResultOutcome as Outcome, RunResultPath as Path};
use bcs_service_api::port::repo::{EventRepoPort, RunResultStatus as Status, RunResultUpdate as Update,
    StateMachineEventfulTransition, TerminateStateMachineRun};

struct ResultSink {
    path: Path,
    outcomes: Mutex<VecDeque<ServiceResult<Outcome>>>,
    calls: Mutex<Vec<(RunResultCommand, Path)>>,
    decisions: AtomicUsize,
}

impl ResultSink {
    fn new(path: Path, outcomes: Vec<Outcome>) -> Arc<Self> {
        Arc::new(Self { path, outcomes: Mutex::new(outcomes.into_iter().map(Ok).collect()), calls: Mutex::default(),
            decisions: AtomicUsize::new(0) })
    }
}

#[async_trait]
impl StateMachineResultPublisherPort for ResultSink {
    async fn publish_state_machine_result(&self, _: StateMachineResultPublishCommand) -> ServiceResult<()> {
        Err(ServiceError::DeliveryNotSent { code: "publication_rejected", retryable: false })
    }
    async fn run_result_path(&self, _: &RunResultCommand) -> ServiceResult<Path> {
        self.decisions.fetch_add(1, Ordering::SeqCst);
        Ok(self.path)
    }
    async fn publish_run_result(&self, cmd: RunResultCommand, path: Path, lookup_only: bool)
        -> ServiceResult<Outcome> {
        assert!(!lookup_only);
        self.calls.lock().await.push((cmd, path));
        self.outcomes.lock().await.pop_front().expect("unexpected Run result replay")
    }
}

pub(super) async fn chat(h: &Harness, yaml: String) -> StartStateMachineRunCommand {
    let mut participants = test_group().participants;
    let mut human = Participant::human("human_1001", ParticipantRole::Observer);
    human.mode = Some(ParticipantMode::Present);
    participants.push(human);
    let session = h.sessions.create_or_reactivate(CreateOrReactivateCommand {
        group_id: "group-1".into(), session_id: None,
        params: NewSessionParams { session_kind: SessionKind::Chat, participants, ..Default::default() },
    }).await.unwrap().session;
    let mut start = command(yaml, false);
    start.session_id = Some(session.id);
    start.caller_id = Some("driver-bot".into());
    start
}

fn cancel(run: &StateMachineRun) -> CancelStateMachineRunCommand {
    CancelStateMachineRunCommand { run_id: run.run_id.clone(), reason: Some("private cancellation sentinel".into()) }
}

fn body(command: &RunResultCommand) -> Value {
    assert!(!command.content.contains("sentinel"));
    assert_eq!(command.creator_bot_id, "driver-bot");
    serde_json::from_str(command.content.strip_prefix("[State Machine Run Result]\n").unwrap()).unwrap()
}

#[derive(Default)]
struct Factory(StdMutex<Vec<String>>);
impl EventRecordFactoryPort for Factory {
    fn prepare(&self, event: NewEvent) -> Result<Option<AppendEventRecord>, EventRecordError> {
        if matches!(event.event_type.as_str(), "state_machine.run.failed" | "state_machine.run.aborted" | "state_machine.node.retry_scheduled") {
            self.0.lock().unwrap().push(event.event_id.clone());
        }
        Ok(Some(AppendEventRecord { recorded_at: event.occurred_at.clone(), event,
            retention_until_ms: u64::MAX, env: "test".into() }))
    }
}

#[tokio::test]
async fn simultaneous_cancel_late_callback_and_two_recoverers_share_one_event_and_one_send() {
    let (mut h, runs) = harness(&[]).await;
    let factory = Arc::new(Factory::default());
    h.runtime = h.runtime.with_event_record_factory(factory.clone());
    let run = h.runtime.start_state_machine_run(chat(&h, single_node_yaml()).await).await.unwrap().view.run;
    let (one, two) = tokio::join!(h.runtime.cancel_state_machine_run(cancel(&run)), h.runtime.cancel_state_machine_run(cancel(&run)));
    for result in [one, two] { assert_eq!(result.unwrap().run.status, StateMachineRunStatus::Aborted); }
    let mut count = 0;
    let ids = factory.0.lock().unwrap().clone();
    for id in ids {
        if let Some(record) = h.public_events.get_event(&id, "test").await.unwrap() {
            count += 1;
            assert_eq!(record.envelope.data["reason"], "user_aborted");
            assert!(!serde_json::to_string(&record.envelope).unwrap().contains("sentinel"));
        }
    }
    assert_eq!(count, 1);
    // Simulate a process dying immediately after the terminal transaction.
    install_runtime(&mut h, runs, &[]).await;
    let sink = ResultSink::new(Path::Managed, vec![Outcome::Queued { delivery_id: "existing".into() }]);
    h.runtime = h.runtime.with_result_publisher(sink.clone());
    let (a, b) = tokio::join!(h.runtime.recover_state_machine_run_results(None, 32),
        h.runtime.recover_state_machine_run_results(None, 32));
    assert!(a.unwrap().failures.is_empty() && b.unwrap().failures.is_empty());
    terminal(&h, 0, &run, "late artifact sentinel").await.unwrap();
    let c = h.store.run_results().unwrap().get_result(&run.run_id).await.unwrap().unwrap();
    assert_eq!(c.status, Status::Delivered);
    assert_eq!(c.progress.delivery_id.as_deref(), Some("existing"));
    assert_eq!(body(&c.command)["reason"], "user_aborted");
    assert_eq!(sink.calls.lock().await.as_slice(), &[(c.command, Path::Managed)]);
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Aborted);
    assert_eq!(h.runtime.recover_state_machine_run_results(None, 32).await.unwrap().scanned, 0);
}

#[tokio::test]
async fn timeout_scanner_retries_group_read_errors_without_losing_the_creator_notice() {
    let (mut h, _) = harness(&[]).await;
    let start = chat(&h, frontend_human_input_yaml().replace("60000", "1")).await;
    let started = h.runtime.start_state_machine_run(start).await.unwrap().view;
    let run = &started.run.run_id;
    let deadline = started.nodes.iter().find_map(|n| n.timeout_deadline_ms).unwrap();
    tokio::time::sleep(Duration::from_millis(deadline.saturating_sub(bcs_protocol::now_ms()) + 5)).await;

    // Only the group read fails. An empty SQLite schema exercises the real
    // repository's error path while the Run and session stores remain writable.
    let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
    let groups = Arc::new(GroupStore::with_repo(Arc::new(bcs_group_store::MySqlGroupStore::sqlite(db, "test".into()))));
    let sink = ResultSink::new(Path::Direct, vec![Outcome::Delivered]);
    let scanner = test_runtime!(h.definitions.clone(), h.store.clone(), h.store.clone(), h.store.clone(),
        groups, h.sessions.clone(), h.delivery.clone(), noop_judge()).with_result_publisher(sink.clone());
    let scan = scanner.process_expired_node_timeouts(10, 0).await;
    assert_eq!(h.store.get_run(run).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    assert!(scan.is_err());
    assert_eq!(h.store.get_node_run(run, "review").await.unwrap().unwrap().status, StateMachineNodeStatus::Running);
    assert!(h.store.run_results().unwrap().get_result(run).await.unwrap().is_none());
    assert!(sink.calls.lock().await.is_empty());

    h.runtime = h.runtime.with_result_publisher(sink.clone());
    assert_eq!(h.runtime.process_expired_node_timeouts(10, 0).await.unwrap(), 1);
    assert_eq!(h.runtime.process_expired_node_timeouts(10, 0).await.unwrap(), 0);
    assert_eq!(h.store.get_run(run).await.unwrap().unwrap().status, StateMachineRunStatus::Failed);
    let calls = sink.calls.lock().await;
    assert_eq!(calls.len(), 1);
    assert_eq!(body(&calls[0].0)["reason"], "human_timeout");
}

#[tokio::test]
async fn human_timeout_survives_failure_between_node_and_terminal_writes() {
    let (mut h, runs) = harness(&[]).await;
    let start = chat(&h, frontend_human_input_yaml().replace("60000", "1")).await;
    let run = h.runtime.start_state_machine_run(start).await.unwrap().view.run;
    tokio::time::sleep(Duration::from_millis(5)).await;
    runs.fail_run_failure.store(true, Ordering::SeqCst);
    assert!(h.runtime.process_expired_node_timeouts(10, 0).await.is_err());
    assert!(h.store.get_node_attempt_failure(&run.run_id, "review", 0).await.unwrap().unwrap().human_timeout);
    assert!(h.store.run_results().unwrap().get_result(&run.run_id).await.unwrap().is_none());
    install_runtime(&mut h, runs, &[]).await;
    let sink = ResultSink::new(Path::Direct, vec![Outcome::Delivered]);
    h.runtime = h.runtime.with_result_publisher(sink.clone());
    recover(&h).await;
    recover(&h).await;
    let calls = sink.calls.lock().await;
    assert_eq!(calls.len(), 1);
    let result = body(&calls[0].0);
    assert_eq!(result["reason"], "human_timeout");
    assert_eq!(result["node_id"], "review");
    assert_eq!(result["attempt"], 0);
}

#[tokio::test]
async fn conformance_only_the_creator_can_observe_a_still_waiting_attempt() {
    let (h, runs) = harness(&[]).await;
    let yaml = single_node_yaml().replace("max_attempts: 3", "max_attempts: 1");
    let run = h.runtime.start_state_machine_run(chat(&h, yaml).await).await.unwrap().view.run;
    let permission = |bot: &str| h.runtime.get_session_state_machine_permission_snapshot(
        SessionStateMachinePermissionCommand {
            session_id: run.session_id.clone(),
            caller_bot_id: bot.into(),
        },
    );
    let other = serde_json::to_value(permission("other-bot").await.unwrap()).unwrap();
    assert_eq!(other["reason_code"], "caller_not_session_member");
    assert!(other.get("active_creator_node").is_none());
    let live = permission("driver-bot").await.unwrap();
    let original = serde_json::to_value(&live.permission).unwrap();
    let mut wire = serde_json::to_value(live).unwrap();
    assert_eq!(wire["active_run_id"], run.run_id);
    assert_eq!(wire.as_object_mut().unwrap().remove("active_creator_node").unwrap(),
        json!({"node_id": "answer", "attempt": 0}));
    assert_eq!(wire, original);

    // Commit the failed attempt and interrupt the following Run transition.
    runs.fail_run_failure.store(true, Ordering::SeqCst);
    let id = h.delivery.commands.lock().await[0].run_id.clone();
    let callback = bcs_service_api::HandleBotTerminalEventCommand {
        bot_id: "driver-bot".into(), run_id: id.clone(), event_type: "chat.event".into(),
        event_payload: json!({"run_id": id, "state": "error"}),
        state: ChatEventState::Error, bcs_session_id: Some(run.session_id.clone()),
    };
    assert!(h.runtime.handle_bot_terminal_event(callback).await.is_err());
    assert!(h.store.get_node_attempt_failure(&run.run_id, "answer", 0).await.unwrap().is_some());
    assert_eq!(h.store.get_run(&run.run_id).await.unwrap().unwrap().status, StateMachineRunStatus::Running);
    let failed = serde_json::to_value(permission("driver-bot").await.unwrap()).unwrap();
    assert_eq!(failed, original);
}

#[tokio::test]
async fn conformance_creator_summary_preserves_human_input_privacy_and_checks_live_session() {
    let (h, _) = harness(&[]).await;
    let mut start = chat(&h, frontend_human_input_yaml().replace("60000", "1")).await;
    let submission = "15898ead-ecc9-41b7-8190-336558a047d6";
    start.input = json!({"submission_id": submission, "word": "secret-word-sentinel"});
    let run = h.runtime.start_state_machine_run(start).await.unwrap().view.run;
    let access = CreatorRunAccess { run_id: run.run_id.clone(), caller_bot_id: "driver-bot".into() };
    let other = CreatorRunAccess { caller_bot_id: "other-bot".into(), ..access.clone() };
    assert!(matches!(h.runtime.get_creator_run_result(access.clone()).await,
        Err(CollaborationRuntimeError::RunNotFound(_))));
    assert!(matches!(h.runtime.verify_creator_submission(other.clone(), submission).await,
        Err(CollaborationRuntimeError::Forbidden(_))));
    assert!(matches!(h.runtime.verify_creator_submission(access.clone(), "not-a-uuid").await,
        Err(CollaborationRuntimeError::InvalidRequest(_))));
    let wrong = "15898ead-ecc9-41b7-8190-336558a047d7";
    assert!(matches!(h.runtime.verify_creator_submission(access.clone(), wrong).await,
        Err(CollaborationRuntimeError::RunNotFound(_))));
    let receipt = h.runtime.verify_creator_submission(access.clone(), submission).await.unwrap();
    assert_eq!(serde_json::to_value(receipt).unwrap(), json!({
        "created_by":"driver-bot", "group_id":"group-1", "session_id":run.session_id, "run_id":run.run_id
    }));
    tokio::time::sleep(Duration::from_millis(5)).await;
    h.runtime.process_expired_node_timeouts(10, 0).await.unwrap();
    let projection = h.runtime.get_creator_run_result(access.clone()).await.unwrap();
    let saved = h.store.run_results().unwrap().get_result(&run.run_id).await.unwrap().unwrap();
    let mut expected = body(&saved.command);
    expected["group_id"] = json!(run.group_id);
    expected["session_id"] = json!(run.session_id);
    expected["creator_bot_id"] = json!("driver-bot");
    assert_eq!(serde_json::to_value(projection).unwrap(), expected);
    assert_eq!(expected["reason"], "human_timeout");
    assert!(matches!(h.runtime.get_state_machine_run_with_access(StateMachineRunAccessCommand {
        run_id: run.run_id.clone(), authenticated_human: None,
    }).await, Err(CollaborationRuntimeError::Unauthenticated)));
    assert!(matches!(h.runtime.get_creator_run_result(other).await,
        Err(CollaborationRuntimeError::Forbidden(_))));
    h.sessions.complete_if_running(&run.session_id, None, None).await.unwrap().unwrap();
    assert!(matches!(h.runtime.get_creator_run_result(access.clone()).await,
        Err(CollaborationRuntimeError::Forbidden(_))));
    assert!(matches!(h.runtime.verify_creator_submission(access, submission).await,
        Err(CollaborationRuntimeError::Forbidden(_))));
}

#[tokio::test]
async fn direct_unknown_and_managed_conflicts_are_terminal() {
    for (path, outcome, status) in [
        (Path::Direct, Outcome::Unknown, Status::Unknown),
        (Path::Managed, Outcome::Conflict, Status::Failed),
        (Path::Managed, Outcome::Rejected, Status::Failed),
        (Path::Managed, Outcome::Ineligible, Status::Skipped),
    ] {
        let (mut h, _) = harness(&[]).await;
        let sink = ResultSink::new(path, vec![outcome]);
        h.runtime = h.runtime.with_result_publisher(sink.clone());
        let run = h.runtime.start_state_machine_run(chat(&h, single_node_yaml()).await).await.unwrap().view.run;
        h.runtime.cancel_state_machine_run(cancel(&run)).await.unwrap();
        assert_eq!(h.runtime.recover_state_machine_run_results(None, 32).await.unwrap().scanned, 0);
        assert_eq!(h.store.run_results().unwrap().get_result(&run.run_id).await.unwrap().unwrap().status, status);
        assert_eq!(sink.calls.lock().await.len(), 1);
    }
}

#[tokio::test]
async fn unavailable_capacity_waits_then_reuses_original_route_and_payload() {
    let (mut h, _) = harness(&[]).await;
    let sink = ResultSink::new(Path::Managed, vec![Outcome::Deferred, Outcome::Queued { delivery_id: "one".into() }]);
    h.runtime = h.runtime.with_result_publisher(sink.clone());
    let run = h.runtime.start_state_machine_run(chat(&h, single_node_yaml()).await).await.unwrap().view.run;
    h.runtime.cancel_state_machine_run(cancel(&run)).await.unwrap();
    let blocked = h.runtime.recover_state_machine_run_results(None, 32).await.unwrap();
    assert_eq!((blocked.scanned, blocked.reconciled), (1, 0));
    tokio::time::sleep(Duration::from_millis(1010)).await;
    assert_eq!(h.runtime.recover_state_machine_run_results(None, 32).await.unwrap().reconciled, 1);
    let calls = sink.calls.lock().await;
    assert_eq!(calls.len(), 2);
    assert_eq!(calls[0], calls[1]);
    assert_eq!(sink.decisions.load(Ordering::SeqCst), 1);
}

// Commit an old terminal intent through the real Run CAS without sleeping for 91 seconds.
async fn old_result(h: &Harness, status: StateMachineRunStatus, path: Option<Path>) -> RunResultCommand {
    let at = bcs_protocol::now_ms() - 91_000;
    let aborted = status == StateMachineRunStatus::Aborted;
    let run = StateMachineRun {
        run_id: "old-result".into(), root_run_id: None, rerun_of: None, definition_id: "example".into(),
        definition_version: 1, group_id: "group-1".into(), group_version: 1, session_id: "original-chat".into(),
        session_activation_count: None, created_by: Some("driver-bot".into()), status: StateMachineRunStatus::Running,
        input: json!({}), opening_message_override: None, output: None, error: None,
        created_at: at - 1, updated_at: at - 1, completed_at: None,
    };
    let command = RunResultCommand {
        run_id: run.run_id.clone(), group_id: run.group_id.clone(), session_id: run.session_id.clone(),
        creator_bot_id: "driver-bot".into(), created_at_ms: at,
        content: format!("[State Machine Run Result]\n{}", json!({
            "run_id": run.run_id, "workflow": "example", "status": status, "completed_nodes": [],
            "reason": if aborted { "user_aborted" } else { "startup_failed" },
            "node_id": null, "attempt": null,
        })),
    };
    h.store.create_run(run, vec![]).await.unwrap();
    assert!(h.store.commit_eventful_transition(StateMachineEventfulTransition::TerminateRun(TerminateStateMachineRun {
        run_id: command.run_id.clone(), status, explicit_cancel: aborted, completed_at_ms: at,
        error: None, event: None, startup: None, result: Some((command.clone(), vec![])),
    })).await.unwrap());
    if let Some(path) = path {
        let repo = h.store.run_results().unwrap();
        let lease = repo.claim_result(&command.run_id, "previous".into(), at, at + 10_000).await.unwrap().unwrap();
        repo.advance_result(&lease, Update::Begin(path), at).await.unwrap().unwrap();
    }
    command
}

#[tokio::test]
async fn old_managed_results_survive_restarts_and_keep_the_original_command_and_path() {
    for status in [StateMachineRunStatus::Failed, StateMachineRunStatus::Aborted] {
        for path in [None, Some(Path::Managed)] {
            let (mut h, runs) = harness(&[]).await;
            let cmd = old_result(&h, status, path).await;
            // A saved Managed path must survive a policy change to Direct.
            let policy = if path.is_some() { Path::Direct } else { Path::Managed };
            let sink = ResultSink::new(policy, vec![Outcome::Queued { delivery_id: "one".into() }]);
            for scanned in [1, 0] {
                install_runtime(&mut h, runs.clone(), &[]).await;
                h.runtime = h.runtime.with_result_publisher(sink.clone());
                let page = h.runtime.recover_state_machine_run_results(None, 32).await.unwrap();
                assert_eq!(page.scanned, scanned);
                assert!(page.failures.is_empty());
            }
            let c = h.store.run_results().unwrap().get_result(&cmd.run_id).await.unwrap().unwrap();
            assert_eq!(c.status, Status::Delivered);
            assert_eq!(c.progress.delivery_id.as_deref(), Some("one"));
            assert_eq!(h.store.get_run(&cmd.run_id).await.unwrap().unwrap().status, status);
            assert_eq!(sink.calls.lock().await.as_slice(), &[(cmd, Path::Managed)]);
            assert_eq!(sink.decisions.load(Ordering::SeqCst), usize::from(path.is_none()));
        }
    }
}

#[tokio::test]
async fn old_managed_errors_and_capacity_deferrals_back_off_across_restart() {
    for unavailable in [false, true] {
        let (mut h, runs) = harness(&[]).await;
        let cmd = old_result(&h, StateMachineRunStatus::Failed, Some(Path::Managed)).await;
        let sink = ResultSink::new(Path::Managed, vec![]);
        sink.outcomes.lock().await.push_back(if unavailable { Err(injected()) } else { Ok(Outcome::Deferred) });
        h.runtime = h.runtime.with_result_publisher(sink.clone());
        let before = bcs_protocol::now_ms();
        let page = h.runtime.recover_state_machine_run_results(None, 32).await.unwrap();
        assert_eq!(page.failures.len(), usize::from(unavailable));
        let c = h.store.run_results().unwrap().get_result(&cmd.run_id).await.unwrap().unwrap();
        assert_eq!(c.status, Status::Pending);
        assert!(c.progress.next_attempt_at_ms >= before + 8_000);
        assert_eq!(c.lease_until_ms, Some(c.progress.next_attempt_at_ms));
        assert!(c.lease_owner.is_none());
        install_runtime(&mut h, runs, &[]).await;
        h.runtime = h.runtime.with_result_publisher(sink.clone());
        let page = h.runtime.recover_state_machine_run_results(None, 32).await.unwrap();
        assert_eq!((page.scanned, page.reconciled), (1, 0));
        assert_eq!(sink.calls.lock().await.as_slice(), &[(cmd, Path::Managed)]);
    }
}

#[tokio::test]
async fn old_results_never_replay_direct_io_or_retry_a_terminal_queue_outcome() {
    for (path, reply, expected) in [
        (None, None, Status::Failed),
        (Some(Path::Direct), None, Status::Unknown),
        (Some(Path::Managed), Some(Outcome::Ineligible), Status::Skipped),
        (Some(Path::Managed), Some(Outcome::Unknown), Status::Unknown),
        (Some(Path::Managed), Some(Outcome::Conflict), Status::Failed),
        (Some(Path::Managed), Some(Outcome::Rejected), Status::Failed),
    ] {
        let (mut h, _) = harness(&[]).await;
        let cmd = old_result(&h, StateMachineRunStatus::Aborted, path).await;
        let policy = if path.is_none() { Path::Direct } else { Path::Managed };
        let sink = ResultSink::new(policy, reply.into_iter().collect());
        h.runtime = h.runtime.with_result_publisher(sink.clone());
        assert!(h.runtime.recover_state_machine_run_results(None, 32).await.unwrap().failures.is_empty());
        let c = h.store.run_results().unwrap().get_result(&cmd.run_id).await.unwrap().unwrap();
        assert_eq!(c.status, expected);
        assert_eq!(h.runtime.recover_state_machine_run_results(None, 32).await.unwrap().scanned, 0);
        assert_eq!(sink.calls.lock().await.len(), usize::from(path == Some(Path::Managed)));
    }
}

#[tokio::test]
async fn only_rejection_before_run_creation_can_release_a_submission() {
    use bcs_service_api::application::SessionRunStartError;
    let mut h = Harness::new(&[]).await;
    let sink = ResultSink::new(Path::Direct, vec![Outcome::Delivered]);
    h.runtime = h.runtime.with_result_publisher(sink.clone());
    let mut definition: Value = serde_yaml::from_str(&single_node_yaml()).unwrap();
    for field in ["api_version", "id", "version"] { definition.as_object_mut().unwrap().remove(field); }
    definition["participants"]["driver"].as_object_mut().unwrap().remove("bot_id");
    let mut cmd = StartSessionStateMachineRunCommand {
        session_id: chat(&h, single_node_yaml()).await.session_id.unwrap(),
        caller_bot_id: "other".into(), definition_yaml: serde_yaml::to_string(&definition).unwrap(),
        participant_bindings: BTreeMap::from([("driver".into(), RuntimeParticipantBinding {
            source: "manual".into(), bot_ids: vec!["driver-bot".into()], extensions: Default::default(),
        })]),
        opening_message: None, input: Value::Null, judge_available: false,
    };
    assert!(matches!(h.runtime.start_session_state_machine_run_with_receipt(cmd.clone()).await,
        Err(SessionRunStartError::Rejected(CollaborationRuntimeError::Forbidden(_)))));
    assert!(sink.calls.lock().await.is_empty());
    cmd.caller_bot_id = "driver-bot".into();
    h.definitions.fail_save.store(true, Ordering::SeqCst);
    let failure = h.runtime.start_session_state_machine_run_with_receipt(cmd).await.err().unwrap();
    assert!(matches!(failure, SessionRunStartError::Unconfirmed(_)), "{failure:?}");
    let calls = sink.calls.lock().await;
    assert_eq!(calls.len(), 1);
    assert_eq!(body(&calls[0].0)["reason"], "startup_failed");
}

#[tokio::test]
async fn startup_and_publication_have_separate_reasons_and_no_raw_errors() {
    for missing in [true, false] {
        let (mut h, _) = harness(&[]).await;
        let sink = ResultSink::new(Path::Direct, vec![Outcome::Delivered]);
        h.runtime = h.runtime.with_result_publisher(sink.clone());
        h.definitions.fail_save.store(missing, Ordering::SeqCst);
        let start = h.runtime.start_state_machine_run(chat(&h, single_node_yaml()).await).await;
        if missing {
            assert!(start.is_err());
        } else {
            terminal(&h, 0, &start.unwrap().view.run, "original output sentinel").await.unwrap();
        }
        let calls = sink.calls.lock().await;
        assert_eq!(calls.len(), 1);
        let result = body(&calls[0].0);
        assert_eq!(result["reason"], if missing { "startup_failed" } else { "publication_failed" });
        assert!(result["node_id"].is_null() && result["attempt"].is_null());
        if missing { assert_eq!(result["workflow"], "unknown"); }
    }
}

#[tokio::test]
async fn session_cleanup_never_impersonates_a_user_cancel() {
    let (mut h, _) = harness(&[]).await;
    let factory = Arc::new(Factory::default());
    h.runtime = h.runtime.with_event_record_factory(factory.clone()).with_result_publisher(ResultSink::new(Path::Direct, vec![]));
    let run = h.runtime.start_state_machine_run(chat(&h, single_node_yaml()).await).await.unwrap().view.run;
    h.runtime.cancel_session_runs(&run.session_id, "user_aborted").await.unwrap();
    let id = factory.0.lock().unwrap()[0].clone();
    let record = h.public_events.get_event(&id, "test").await.unwrap().unwrap();
    assert_eq!(record.envelope.data["reason"], "session_closed");
    assert!(h.store.run_results().unwrap().get_result(&run.run_id).await.unwrap().is_none());
}

#[tokio::test]
async fn provider_errors_are_private_and_only_exhausted_attempts_notify() {
    let (mut h, _) = harness(&[]).await;
    let factory = Arc::new(Factory::default());
    let frontend = Arc::new(RecordingFrontendDelivery::default());
    let sink = ResultSink::new(Path::Direct, vec![Outcome::Delivered]);
    h.runtime = h.runtime.with_event_record_factory(factory.clone()).with_frontend_delivery(frontend.clone())
        .with_result_publisher(sink.clone());
    let run = h.runtime.start_state_machine_run(chat(&h, single_node_yaml().replace("max_attempts: 3", "max_attempts: 2")).await).await.unwrap().view.run;
    for attempt in 0..2 {
        let id = h.delivery.commands.lock().await[attempt].run_id.clone();
        let callback = bcs_service_api::HandleBotTerminalEventCommand {
            bot_id: "driver-bot".into(), run_id: id.clone(), event_type: "chat.event".into(),
            event_payload: json!({"run_id": id, "state": "error", "message": {
                "content": [{"type": "text", "text": "private provider sentinel"}]}}),
            state: ChatEventState::Error, bcs_session_id: Some(run.session_id.clone()),
        };
        h.runtime.handle_bot_terminal_event(callback).await.unwrap();
        if attempt == 0 {
            assert!(sink.calls.lock().await.is_empty());
            assert!(h.store.run_results().unwrap().get_result(&run.run_id).await.unwrap().is_none());
        }
    }
    let ids = factory.0.lock().unwrap().clone();
    assert_eq!(ids.len(), 2);
    for id in ids {
        let record = h.public_events.get_event(&id, "test").await.unwrap().unwrap();
        assert_eq!(record.envelope.data["reason"], "node_failed");
        assert!(!serde_json::to_string(&record.envelope).unwrap().contains("sentinel"));
    }
    let frames = frontend.commands.lock().await;
    assert!(frames.iter().any(|frame| frame.event_json.contains("node_failed")));
    assert!(frames.iter().all(|frame| !frame.event_json.contains("sentinel")));
    let calls = sink.calls.lock().await;
    assert_eq!(calls.len(), 1);
    let value = body(&calls[0].0);
    assert_eq!(value["reason"], "node_failed");
    assert_eq!(value["attempt"], 1);
}
