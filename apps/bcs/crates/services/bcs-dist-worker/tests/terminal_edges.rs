//! Stop-barrier edges of the strict round's terminal commit spine (T7):
//! a round whose dispatch attempts never received a definitive stop proof at
//! the Done boundary must durably register its cancel intents and wait, and
//! a dispatch record that vanished from the registry is visible corruption,
//! never an empty attempt set.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "integration assertions")]

mod lifecycle_support;
mod processor_support;
mod support;
use async_trait::async_trait;
use bcs_app_dist_gateway::TargetDirectory;
use bcs_direct_a2a_runner::DirectA2aRunner;
use bcs_dist_model::*;
use bcs_dist_runner_fsm::{FsmReducerRunner, FsmValidator, d0_capabilities};
use bcs_dist_store::{
    dispatch::StoreDispatch,
    group_admission::{StoreGroupRoundAdmission, open_group_request_namespace},
    group_artifact::GroupArtifactStore,
    inbox::Clock,
    node_history::DbNodeHistoryStore,
    workflow_revision::DbWorkflowRevisionStore,
};
use bcs_dist_worker::{RunnerRegistry, TargetRunners, WorkerTaskAdmission};
use bcs_service_api::port::repo::distributed::ownership::ShardLeasePort;
use bcs_service_api::{
    core::dist_admission::{TaskAdmissionCommand, TaskAdmissionCoreService},
    core::dist_fsm::FsmNodeBinding,
    port::{
        dist_agent::{
            DirectoryError, DistSessionAuthorizerPort, DistSessionDirectoryPort,
            FrozenSessionProposal,
        },
        repo::distributed::{
            common::{IdempotentWrite, Page, PageRequest, Revision, StoreError},
            dispatch::{
                CommittedCancelIntent, CommittedDispatchInput, ControlOutcome,
                CreateCommittedDispatch, DispatchControlPort, DispatchRecord, RecheckOutcome,
            },
            result::ArchiveBudget,
            group_round::RoundBudgetProfile,
            group_round::GroupRoundRepoPort,
            inbox::{AdmitOutcome, InboxProducerPort},
            session::{Checkpoint, SessionStorePort, TaskPhase},
        },
    },
    types::dist_runtime::RuntimeError,
};
use processor_support::Fixture;
use std::{num::NonZeroU64, sync::{Arc, Mutex}};

struct AuthorizeAll;
#[async_trait]
impl DistSessionAuthorizerPort for AuthorizeAll {
    async fn authorize(&self, _: &TaskScope, _: &SessionTarget) -> Result<(), DirectoryError> {
        Ok(())
    }
}

fn scope() -> TaskScope {
    TaskScope {
        tenant: TenantId("tenant".into()),
        principal: PrincipalId("bot:caller".into()),
    }
}

/// Delegates every dispatch call to the store it wraps, hiding at most one
/// dispatch record to prove the barrier's missing-record corruption check.
struct HidingDispatch {
    inner: Arc<StoreDispatch>,
    hide: Mutex<Option<Did>>,
    hidden_gets: Mutex<Vec<Did>>,
}

#[async_trait]
impl DispatchControlPort for HidingDispatch {
    fn scan_budget_profile(
        &self,
    ) -> Option<bcs_service_api::port::repo::distributed::budget::ScanBudgetProfile> {
        self.inner.scan_budget_profile()
    }
    async fn create(
        &self,
        request: CreateCommittedDispatch,
    ) -> Result<IdempotentWrite, StoreError> {
        self.inner.create(request).await
    }
    async fn request_cancel(
        &self,
        request: CommittedCancelIntent,
    ) -> Result<ControlOutcome, StoreError> {
        self.inner.request_cancel(request).await
    }
    async fn push_input(
        &self,
        request: CommittedDispatchInput,
    ) -> Result<ControlOutcome, StoreError> {
        self.inner.push_input(request).await
    }
    async fn notify(&self, pool: &PoolId, did: &Did) -> Result<(), StoreError> {
        self.inner.notify(pool, did).await
    }
    async fn get(&self, did: &Did) -> Result<Option<DispatchRecord>, StoreError> {
        if self.hide.lock().unwrap().as_ref() == Some(did) {
            self.hidden_gets.lock().unwrap().push(did.clone());
            return Ok(None);
        }
        self.inner.get(did).await
    }
    async fn scan_due(
        &self,
        shard: ShardId,
        now: TimestampMillis,
        page: PageRequest,
    ) -> Result<Page<Did>, StoreError> {
        self.inner.scan_due(shard, now, page).await
    }
    async fn reschedule(
        &self,
        did: &Did,
        expected: Revision,
        at: TimestampMillis,
    ) -> Result<RecheckOutcome, StoreError> {
        self.inner.reschedule(did, expected, at).await
    }
}

struct Rig {
    db: Arc<bcs_db_local::LocalSqliteDbPlugin>,
    f: Fixture,
    rounds: Arc<StoreGroupRoundAdmission>,
    hiding: Option<Arc<HidingDispatch>>,
    sid: Sid,
    tid: Tid,
    research: Did,
    review: Did,
}

fn final_payload(text: &str) -> serde_json::Value {
    serde_json::json!({
        "state": "completed",
        "artifacts": [{"artifactId": "answer", "parts": [{"text": text}]}]
    })
}

/// The full strict stack of the e2e REST harness, admitted through the
/// Worker's own strict entry instead of HTTP: SQLite migrations, the
/// published workflow catalog, the rounds registry with node history, and
/// the FSM reducer running the round's nodes. No connector runs: every
/// dispatch stays `Created` with no send proof, which is precisely the
/// stop-barrier input under test.
async fn rig(hiding: bool) -> Rig { rig_with_budget(hiding, RoundBudgetProfile::v1()).await }

async fn rig_with_budget(hiding: bool, profile: RoundBudgetProfile) -> Rig {
    let both = TargetRunners::new(
        Arc::new(RunnerRegistry::new(DirectA2aRunner)),
        Arc::new(RunnerRegistry::new(FsmReducerRunner::d0())),
    );
    let runners = Arc::new(both);
    let mut f = Fixture::new(runners.clone()).await;
    open_group_request_namespace(f.model.as_ref(), &f.layout, ShardId(1))
        .await
        .unwrap();
    f.warm().await;
    let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
    bcs_db_migrations::run_sqlite_migrations(db.as_ref()).await.unwrap();
    let catalog = Arc::new(
        DbWorkflowRevisionStore::new(
            db.clone(),
            Arc::new(FsmValidator),
            d0_capabilities(),
            Arc::new(AuthorizeAll),
        )
        .unwrap(),
    );
    let group = GroupId("editors".into());
    let graph = serde_json::from_value(serde_json::json!({
        "defaults": {"node_timeout_ms": 30_000},
        "nodes": {
            "research": {
                "kind": "bot_task", "display_name": "Research", "instruction": "research",
                "transitions": {"complete": {"targets": ["review"]}}
            },
            "review": {
                "kind": "bot_task", "display_name": "Review", "instruction": "review",
                "final_output": true
            }
        }
    }))
    .unwrap();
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
    catalog
        .publish(&scope(), &group, "flow", &graph, &binds, &limits)
        .await
        .unwrap();
    let artifacts = Arc::new(
        GroupArtifactStore::new(
            db.clone(),
            f.model.clone(),
            f.layout.clone(),
            Arc::new(bcs_dist_a2a_output::JsonProjectionValidator),
            ArchiveBudget {
                version: 1,
                profile,
            },
        )
        .unwrap()
        .with_publication_blobs(f.archive.clone()),
    );
    let history = Arc::new(DbNodeHistoryStore::new(db.clone()).unwrap());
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
    let clock = f.clock.clone();
    let now = Arc::new(move || clock.now());
    let admission = WorkerTaskAdmission::with_rounds(
        f.inbox.clone(),
        rounds.clone(),
        f.coordination.clone(),
        now,
    )
    .with_node_history(history.clone(), f.blobs.clone())
    .unwrap();
    f.processor = f
        .processor
        .with_group_rounds(rounds.clone(), artifacts.clone(), history.clone());
    let hidden = if hiding {
        let wrapper = Arc::new(HidingDispatch {
            inner: f.dispatch.clone(),
            hide: Mutex::new(None),
            hidden_gets: Mutex::new(vec![]),
        });
        f.processor = lifecycle_support::processor_with_dispatch(
            &f,
            runners.clone(),
            f.publisher.clone(),
            f.archive.clone(),
            wrapper.clone(),
        )
        .with_group_rounds(rounds.clone(), artifacts.clone(), history.clone());
        Some(wrapper)
    } else {
        None
    };
    let directory: Arc<dyn DistSessionDirectoryPort> =
        Arc::new(TargetDirectory::new(Arc::new(processor_support::Directory), catalog.clone()));
    let target = SessionTarget::Group { group: group.clone() };
    let proposal: FrozenSessionProposal =
        DistSessionDirectoryPort::resolve(directory.as_ref(), &scope(), &target)
            .await
            .unwrap();
    let sid = Sid("s0001.g0123456789abcdef".into());
    let tid = Tid(format!("{}.task-1", sid.0));
    let command = TaskAdmissionCommand {
        received_at: None,
        input: InputEnvelope {
            schema_version: 1,
            sid: sid.clone(),
            tid: tid.clone(),
            input_id: InputId("in-t1".into()),
            business_digest: Digest("sha256:t1".into()),
            body: InputBody::User {
                payload: Payload::Inline(serde_json::json!({"parts": [
                    {"text": "research this"}
                ]})),
            },
        },
        start_task: true,
        create_session: Some(proposal),
    };
    let outcome = admission.admit(&scope(), command).await.unwrap();
    assert!(matches!(outcome, AdmitOutcome::Accepted(_)), "{outcome:?}");
    Rig {
        db,
        f,
        rounds,
        hiding: hidden,
        sid,
        tid: tid.clone(),
        research: Did(format!("{}.fsm:1:research:1", tid.0)),
        review: Did(format!("{}.fsm:1:review:1", tid.0)),
    }
}

async fn checkpoint_of(f: &Fixture, sid: &Sid) -> Checkpoint {
    f.coordination.load(sid).await.unwrap().unwrap().checkpoint
}

/// One bounded runtime + processor visit.
async fn visit(f: &Fixture) -> Result<(), RuntimeError> {
    f.runtime.tick().await.unwrap();
    f.processor.tick().await
}

/// Reports the final event of one node dispatch exactly like the connector
/// does for a completed remote call: admitted under the stable critical
/// input identity, never as an anonymous stream event.
async fn report_final(f: &Fixture, did: &Did, text: &str) {
    use bcs_dist_connector::rules::DistConnectorRules;
    use bcs_service_api::core::dist_connector::DistConnectorCoreService;
    let record = f
        .dispatch
        .get(did)
        .await
        .unwrap()
        .unwrap_or_else(|| panic!("no durable record for {did:?}"));
    let report = DistConnectorRules.report(
        &record.view,
        &mut bcs_service_api::core::dist_connector::ReportCursor {
            holder_epoch: HolderEpoch(1),
            last_seq: InputSeq(0),
        },
        AgentEventKind::Final,
        None,
        Payload::Inline(final_payload(text)),
    );
    let bcs_service_api::core::dist_connector::Report::Key(mut terminal) = report else {
        panic!("a final report is a key admission")
    };
    if text.len() > 32 * 1024 {
        use bcs_service_api::port::repo::distributed::result::BlobStorePort;
        let bytes = serde_json::to_vec(&final_payload(text)).unwrap();
        let reference = bcs_dist_encoding::blob_reference("test-group-result", &bytes);
        f.blobs.put_immutable(reference.clone(), bytes).await.unwrap();
        let InputBody::Agent { event } = &mut terminal.input.body else { panic!("agent input") };
        event.payload = Payload::Ref(reference);
    }
    let outcome = InboxProducerPort::admit_connector(f.inbox.as_ref(), terminal).await.unwrap();
    assert!(matches!(outcome, AdmitOutcome::Accepted(_) | AdmitOutcome::Duplicate(_)));
}

#[allow(clippy::too_many_lines)]
#[tokio::test]
async fn an_unconfirmed_dispatch_registers_its_cancel_intent_and_waits() {
    let rig = rig(false).await;
    let (f, sid, tid) = (&rig.f, &rig.sid, &rig.tid);
    // The round's entry-node dispatch is durably created and never begun.
    let mut research = None;
    for _ in 0..300 {
        let _ = visit(f).await;
        if let Some(record) = f.dispatch.get(&rig.research).await.unwrap() {
            research = Some(record);
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    let Some(record) = research else {
        panic!("the strict round never created its dispatch");
    };
    assert_eq!(record.view.execution.phase, DispatchPhase::Created);
    assert!(record.view.execution.send_proof.is_none());
    assert!(record.view.control.cancel.is_none());

    // Both nodes complete through the connector-reported events; the
    // dispatches themselves stay Created, unconfirmed by any connector.
    report_final(f, &rig.research, "research output").await;
    for _ in 0..300 {
        let _ = visit(f).await;
        if f.dispatch.get(&rig.review).await.unwrap().is_some() {
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    assert!(
        f.dispatch.get(&rig.review).await.unwrap().is_some(),
        "the review node never dispatched"
    );
    use bcs_db_api::{DbPlugin, DbStatement};
    rig.db.execute(DbStatement::new("CREATE TRIGGER interrupt_archive BEFORE UPDATE OF state ON bcs_fsm_task_archives WHEN NEW.state='committed' BEGIN SELECT RAISE(ABORT, 'simulated interrupted finalization'); END")).await.unwrap();
    report_final(f, &rig.review, &"x".repeat(140 * 1024)).await;

    // The finalized task reaches the AwaitingResult boundary: the stop
    // barrier's window.
    let mut awaiting = false;
    for _ in 0..300 {
        let _ = visit(f).await;
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        let checkpoint = checkpoint_of(f, sid).await;
        if checkpoint
            .tasks
            .iter()
            .any(|t| matches!(t.phase, TaskPhase::AwaitingResult { .. }))
        {
            awaiting = true;
            break;
        }
    }
    assert!(awaiting, "the round never reached its Done boundary");
    let mut pinned = false;
    for _ in 0..100 {
        let _ = visit(f).await;
        if !rig.db.query(DbStatement::new("SELECT 1 FROM bcs_fsm_task_archives WHERE state='preparing'")).await.unwrap().is_empty() {
            pinned = true; break;
        }
    }
    assert!(pinned, "the failing transaction must leave the pin recoverable");
    rig.db.execute(DbStatement::new("DROP TRIGGER interrupt_archive")).await.unwrap();

    // The Done boundary registers the durable stop intent and waits: the
    // sealed dispatches have no definitive stop proof. Intents before
    // effects, a bounded recheck deadline, then Waiting.
    let mut registered_cancel = false;
    let mut stop_barrier_deadline = false;
    for _ in 0..100 {
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        let _ = visit(f).await;
        let checkpoint = checkpoint_of(f, sid).await;
        stop_barrier_deadline |= checkpoint
            .deadlines
            .iter()
            .any(|d| d.id.0.starts_with("stop-barrier-"));
        registered_cancel |= f
            .dispatch
            .get(&rig.research)
            .await
            .unwrap()
            .is_some_and(|r| r.view.control.cancel.is_some())
            && f
                .dispatch
                .get(&rig.review)
                .await
                .unwrap()
                .is_some_and(|r| r.view.control.cancel.is_some());
    }
    assert!(
        stop_barrier_deadline,
        "the barrier committed its bounded stop-barrier recheck deadline"
    );
    assert_eq!(rig.db.query(DbStatement::new("SELECT 1 FROM bcs_fsm_task_archives WHERE state='committed'")).await.unwrap().len(), 1);
    assert!(
        registered_cancel,
        "both unconfirmed dispatches carry a durable cancel intent"
    );
    // Across all those visits the licensed round stayed at its Done
    // boundary: no terminal authority was claimed over an unproven stop
    // set, and the task never crossed the AwaitingResult state.
    let checkpoint = checkpoint_of(f, sid).await;
    assert!(
        checkpoint
            .tasks
            .iter()
            .any(|t| matches!(t.phase, TaskPhase::AwaitingResult { .. })),
        "the unproven round never crossed its Done boundary"
    );
    assert!(
        rig.rounds
            .get(&RoundKey {
                scope: scope(),
                group: GroupId("editors".into()),
                sid: sid.clone(),
                tid: tid.clone(),
                generation: NonZeroU64::MIN,
            })
            .await
            .unwrap()
            .is_none_or(|view| view.terminal.is_none()),
        "no terminal may commit above an unproven stop set"
    );
}

#[tokio::test]
async fn a_dispatch_record_vanished_from_the_registry_is_visible_corruption() {
    let rig = rig(true).await;
    let hiding = rig.hiding.as_ref().unwrap();
    let (f, sid, _tid) = (&rig.f, &rig.sid, &rig.tid);
    // Drive the round to its Done boundary exactly like the waiting case.
    for _ in 0..300 {
        let _ = visit(f).await;
        if f.dispatch.get(&rig.research).await.unwrap().is_some() {
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    report_final(f, &rig.research, "research output").await;
    for _ in 0..300 {
        let _ = visit(f).await;
        if f.dispatch.get(&rig.review).await.unwrap().is_some() {
            break;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    report_final(f, &rig.review, "review output").await;
    let mut awaiting = false;
    for _ in 0..300 {
        let _ = visit(f).await;
        if checkpoint_of(f, sid)
            .await
            .tasks
            .iter()
            .any(|t| matches!(t.phase, TaskPhase::AwaitingResult { .. }))
        {
            awaiting = true;
            break;
        }
    }
    assert!(awaiting, "the round never reached its Done boundary");
    // A sealed attempt whose registry row vanished is corruption: the Done
    // boundary fails the visit, never reads "no attempts" as a stop proof.
    *hiding.hide.lock().unwrap() = Some(rig.review.clone());
    let mut barrier_corruption = None;
    for _ in 0..10 {
        if let Some(error) = visit(f).await.err() {
            barrier_corruption = Some(error);
            break;
        }
    }
    let error = barrier_corruption.expect("the missing record was not detected");
    assert_eq!(error.code, "barrier_dispatch_missing");
    assert!(
        !hiding.hidden_gets.lock().unwrap().is_empty(),
        "the barrier consulted the registry for its sealed attempts"
    );
}

#[tokio::test]
async fn oversized_intermediate_result_fails_before_dispatching_the_successor() {
    for (size, reason) in [(65536usize, "OutputQuotaExceeded"), (PHASE_ONE_MAX_INPUT_PAYLOAD_BYTES, "NODE_RESULT_TOO_LARGE")] {
        let rig = rig(false).await;
        for _ in 0..300 {
            let _ = visit(&rig.f).await;
            if rig.f.dispatch.get(&rig.research).await.unwrap().is_some() { break; }
        }
        report_final(&rig.f, &rig.research, &"x".repeat(size)).await;
        let mut failed = false;
        for _ in 0..300 {
            let _ = visit(&rig.f).await;
            let ckpt = checkpoint_of(&rig.f, &rig.sid).await;
            if let Some(finalized) = ckpt.tasks.iter().find_map(|t| t.finalization.as_ref()) {
                assert_eq!(finalized.record.status, TerminalStatus::Failed);
                assert_eq!(finalized.record.result, Payload::Inline(serde_json::json!({"code": reason})));
                failed = true; break;
            }
        }
        assert!(failed, "no bounded failure at {size}");
        assert!(rig.f.dispatch.get(&rig.review).await.unwrap().is_none());
    }
}

#[tokio::test]
async fn public_envelope_overflow_is_failed_before_saving_a_completed_record() {
    let profile = RoundBudgetProfile { public_frame_bytes: 1100, ..RoundBudgetProfile::v1() };
    let rig = rig_with_budget(false, profile).await;
    for (did, text) in [(&rig.research, "research".to_owned()), (&rig.review, "x".repeat(1050))] {
        for _ in 0..300 {
            let _ = visit(&rig.f).await;
            if rig.f.dispatch.get(did).await.unwrap().is_some() { break; }
        }
        report_final(&rig.f, did, &text).await;
    }
    for _ in 0..300 {
        let _ = visit(&rig.f).await;
        let ckpt = checkpoint_of(&rig.f, &rig.sid).await;
        if let Some(finalized) = ckpt.tasks.iter().find_map(|t| t.finalization.as_ref()) {
            assert_eq!(finalized.record.status, TerminalStatus::Failed);
            assert_eq!(finalized.record.result, Payload::Inline(serde_json::json!({"code": "PUBLIC_RESULT_TOO_LARGE"})));
            return;
        }
    }
    panic!("the oversized projection never reached the failed stop barrier");
}
