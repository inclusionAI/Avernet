//! Drive the real holder and Inbox separately to control takeover and delivery order.
use super::*;
use bcs_service_api::{
    core::dist_connector::{DistConnectorCoreService, Report, ReportCursor},
    port::repo::distributed::{dispatch::*, inbox::InboxProducerPort, session::SessionStorePort},
};

pub(super) async fn begin(f: &Fixture, did: &Did) -> Box<dyn HeldDispatchPort> {
    let ClaimOutcome::Acquired(mut held) = f.queue.claim(DispatchClaimRequest {
        did: did.clone(),
        me: Instance { node: "connector".into(), incarnation: "one".into() },
        request_id: RequestId("claim".into()),
        partition: None,
    }).await.unwrap() else { panic!("dispatch already taken") };
    held.begin_send(SendOperation::Start { request_id: RequestId("send".into()) }).await.unwrap();
    held
}

pub(super) async fn accepted(mut held: Box<dyn HeldDispatchPort>, context_id: &str) {
    held.record_acceptance(AcceptanceEvidence {
        operation: SendOperation::Start { request_id: RequestId("send".into()) },
        remote: RemoteTaskRef { hitl: false, task_id: "remote".into(), context_id: Some(context_id.into()) },
    }).await.unwrap();
}

async fn accept(f: &Fixture, did: &Did, context_id: &str) {
    accepted(begin(f, did).await, context_id).await;
}

pub(super) async fn bind(f: &Fixture, tid: &Tid, context: &str, epoch: u64, seq: u64) {
    bind_dispatch(f, &Did(format!("{}.agent.1", tid.0)), context, epoch, seq).await;
}

async fn bind_dispatch(f: &Fixture, did: &Did, context: &str, epoch: u64, seq: u64) {
    bind_at(f, did, context, epoch, seq, 3000).await;
}

pub(super) async fn bind_at(
    f: &Fixture, did: &Did, context: &str, epoch: u64, seq: u64, enqueued_at_ms: i64,
) {
    let dispatch = f.dispatch.get(did).await.unwrap().unwrap();
    let Report::Key(report) = DistConnectorRules.report(
        &dispatch.view,
        &mut ReportCursor { enqueued_at_ms, holder_epoch: HolderEpoch(epoch), last_seq: InputSeq(seq - 1) },
        AgentEventKind::ContextBound { context_id: context.into() }, None, Payload::Inline(Value::Null),
    ) else { panic!("assignment must be reliable") };
    f.inbox.admit_connector(report).await.unwrap();
}

fn direct() -> SessionSpec {
    let mut spec = processor_support::expiring_spec();
    let agent = AgentId("analyst".into());
    let config = json!({"agent":agent});
    spec.mode_envelope.digest = bcs_dist_encoding::digest_json(&config);
    spec.mode_envelope.payload = Payload::Inline(config);
    spec.authorized_agents.push(AuthorizedAgent { agent });
    spec
}

async fn running() -> (Fixture, Tid, Did) {
    let f = Fixture::new(Arc::new(RunnerRegistry::new(DirectA2aRunner))).await;
    let tid = f.admit_for(direct(), "start").await;
    let did = Did(format!("{}.agent.1", tid.0));
    f.warm().await;
    lifecycle_support::until_status(&f, &f.processor, &tid, TaskStatus::Working).await;
    (f, tid, did)
}

#[tokio::test(start_paused = true)]
async fn takeover_restores_the_assignment_after_a_lost_checkpoint_response() {
    let (f, tid, did) = running().await;
    let agent = AgentId("analyst".into());
    accept(&f, &did, ASSIGNED).await;
    let before = f.checkpoint().await;
    bind(&f, &tid, ASSIGNED, 1, 1).await;
    let previous = f.dispatch.get(&did).await.unwrap().unwrap().view.execution.holder.unwrap();
    assert!(matches!(f.queue.resume_owned(ResumeOwnedDispatch {
        did: did.clone(), previous, request_id: RequestId("resume".into()),
    }).await.unwrap(), ClaimOutcome::Acquired(_)));
    bind(&f, &tid, ASSIGNED, 2, 1).await;
    f.sessions.lose_commit.store(true, Ordering::SeqCst);
    for _ in 0..32 {
        if let Err(error) = f.step().await {
            assert_eq!(error.code, "store_outcome_unknown");
            break;
        }
    }
    assert_eq!(f.sessions.lost.lock().unwrap().len(), 1);
    let bound = f.checkpoint().await;
    assert_ne!(bound.consumed, before.consumed);
    assert_eq!(bound.dispatch_seq[&did].sequence, InputSeq(1));
    assert_eq!(bound.downstream_contexts[&agent], ASSIGNED);
    assert_eq!(bound.tasks, before.tasks);
    assert_eq!(bound.runner_state, before.runner_state);
    assert!(bound.outbox.unwrap().effects.is_empty());
    assert_eq!(bound.dispatch_seq[&did].holder_epoch, HolderEpoch(1));
    output_cases::report_from(&f, &tid, HolderEpoch(2), 2,
        AgentEventKind::Terminal { status: TerminalStatus::Completed }, json!({"statusUpdate":{"status":{"state":"TASK_STATE_COMPLETED"}}})).await;
    let next = f.admit_for(direct(), "next").await;
    let next_did = Did(format!("{}.agent.1", next.0));
    let old = f.coordination.load(&direct().sid).await.unwrap().unwrap().owner;
    f.model.advance(Duration::from_secs(10));
    let (replacement, processor) = f.replacement(Arc::new(RunnerRegistry::new(DirectA2aRunner))).await;
    for _ in 0..4 {
        tokio::time::sleep(Duration::from_secs(1)).await;
        replacement.tick().await.unwrap();
    }
    for _ in 0..80 {
        replacement.tick().await.unwrap();
        processor.tick().await.unwrap();
        if let Some(record) = f.dispatch.get(&next_did).await.unwrap() {
            assert_ne!(f.coordination.load(&direct().sid).await.unwrap().unwrap().owner, old);
            assert_eq!(record.view.spec.downstream_context.as_deref(), Some(ASSIGNED));
            assert_eq!(f.snapshot(&tid).await.content.status, TaskStatus::Completed);
            return;
        }
    }
    panic!("replacement failed to launch the next dispatch")
}

#[tokio::test(start_paused = true)]
async fn stale_or_contradictory_reports_do_not_bind_or_advance_the_dispatch() {
    for (epoch, seq, reported) in [(1, 1, ASSIGNED), (2, 1, ASSIGNED), (1, 3, "wrong")] {
        let (f, tid, did) = running().await;
        accept(&f, &did, ASSIGNED).await;
        let start = f.checkpoint().await;
        output_cases::report_from(&f, &tid, HolderEpoch(1), 2,
            AgentEventKind::Stream, json!({"task":{"artifacts":[]}})).await;
        lifecycle_support::until_consumed_changes(&f, &f.processor, start.consumed).await;
        let before = f.checkpoint().await;
        assert_eq!(before.dispatch_seq[&did].sequence, InputSeq(2));
        bind(&f, &tid, reported, epoch, seq).await;
        lifecycle_support::until_consumed_changes(&f, &f.processor, before.consumed.clone()).await;
        let after = f.checkpoint().await;
        assert_ne!(after.consumed, before.consumed);
        assert!(after.downstream_contexts.is_empty());
        assert_eq!(after.dispatch_seq, before.dispatch_seq);
        assert_eq!(after.tasks, before.tasks);
        assert!(after.outbox.unwrap().effects.is_empty());
    }
}

#[tokio::test(start_paused = true)]
async fn bindings_are_independent_per_agent_and_the_first_assignment_wins() {
    use lifecycle_support::{Runner, Mode, dispatch_id, session, until_status, until_consumed_changes};
    for same_agent in [false, true] {
        let runner = Runner::new(Mode::Parallel);
        let f = Fixture::new(runner.clone()).await;
        let mut spec = session();
        let first = spec.authorized_agents[0].agent.clone();
        let second = AgentId("second".into());
        if !same_agent {
            spec.authorized_agents.push(AuthorizedAgent { agent: second.clone() });
        }
        let tid = f.admit_for(spec, "parallel").await;
        f.warm().await;
        until_status(&f, &f.processor, &tid, TaskStatus::Working).await;
        let other_did = Did(format!("{}.second", tid.0));
        for (did, context) in [(dispatch_id(&tid), "one"), (other_did, "two")] {
            let consumed = f.checkpoint().await.consumed;
            accept(&f, &did, context).await;
            bind_dispatch(&f, &did, context, 1, 1).await;
            let (_, logs) = bcs_test_support::capture_request_logs("bind",
                until_consumed_changes(&f, &f.processor, consumed)).await;
            let warnings = logs.iter().filter(|event| event["level"] == "WARN"
                && event["fields"]["did"] == did.0
                && event["fields"]["message"] == "Ignoring conflicting downstream context assignment");
            assert_eq!(warnings.count(), usize::from(same_agent && context == "two"));
        }
        let cp = f.checkpoint().await;
        let counts = f.processor.observations().await.unwrap();
        assert_eq!(counts.contexts_bound, if same_agent { 1 } else { 2 });
        assert_eq!(counts.context_conflicts, u64::from(same_agent));
        assert_eq!(runner.calls(), 1);
        assert_eq!(cp.downstream_contexts[&first], "one");
        assert_eq!(cp.downstream_contexts.get(&second).map(String::as_str),
            (!same_agent).then_some("two"));
        assert!(cp.outbox.unwrap().effects.is_empty());
    }
}

#[tokio::test]
async fn direct_message_context_is_reused_and_caller_provided_context_is_passed_unchanged() {
    use bcs_app_dist_gateway::external::ExternalSessionRouter;
    use bcs_dist_store::external_session::StoreExternalSessionDirectory;
    use bcs_service_api::application::dist_gateway::{DistGatewayService, SubmitInput};

    let f = Fixture::with_shards(
        Arc::new(RunnerRegistry::new(DirectA2aRunner)), 64, 128, 256, vec![ShardId(0)],
    ).await;
    let directory = Arc::new(Directory(AtomicBool::new(true)));
    let gw = gateway_service(&f, directory.clone(), 0);
    let app = gateway(&f, directory.clone());
    let router = ExternalSessionRouter::new(
        Arc::new(StoreExternalSessionDirectory::new("main", f.model.clone()).unwrap()),
        directory, 1, 0,
    );
    let caller = GatewayCaller {
        tenant: TenantId("t".into()),
        caller: CallerContext::Bot(BotActor { bot_uuid: "caller".into() }),
    };
    let target = SessionTarget::DirectAgent { agent: AgentId("analyst".into()) };
    let external = "s0023.caller/会话";
    let binding = router.claim(&caller, &target, external, "gz00a", TimestampMillis(1000)).await.unwrap();
    let calls = Calls::default();
    let engine = connector(&f, &calls);
    let running = engine.clone();
    let process = tokio::spawn(async move { running.run().await });
    f.warm().await;
    for reservation in [None, Some(binding)] {
        let mut session = reservation.as_ref().map(|r| r.sid.clone());
        for text in ["message", "first"] {
            let receipt = gw.submit(&caller, SubmitInput {
                external_session: reservation.clone(),
                target: target.clone(),
                message_id: RequestId(text.into()),
                session: session.clone(),
                task: None,
                content: Payload::Inline(json!(text)),
            }).await.unwrap();
            let sid = session.get_or_insert(receipt.sid.clone());
            assert_eq!(*sid, receipt.sid);
            let task = wait_for(&app, &f, &receipt.tid.0, "TASK_STATE_COMPLETED").await;
            let expected = if text == "message" { "answered" } else { "hello!" };
            assert_eq!(task["artifacts"][0]["parts"][0]["text"], expected);
            let public = gw.public_context_id(&caller, &target, sid).await.unwrap();
            let cp = f.coordination.load(sid).await.unwrap().unwrap().checkpoint;
            if reservation.is_some() {
                assert_eq!(public, external);
                assert_ne!(public, sid.0);
                assert!(cp.downstream_contexts.is_empty());
            } else {
                assert_eq!(public, sid.0);
                assert_eq!(cp.downstream_contexts[&AgentId("analyst".into())], ASSIGNED);
            }
        }
    }
    engine.drain(Duration::from_secs(3)).await.unwrap();
    process.await.unwrap().unwrap();
    let calls = calls.lock().unwrap();
    assert_eq!(calls.len(), 4);
    assert!(calls[0].get("contextId").is_none());
    assert_eq!(calls[1]["contextId"], ASSIGNED);
    assert_eq!(calls[2]["contextId"], external);
    assert_eq!(calls[3]["contextId"], external);
}
