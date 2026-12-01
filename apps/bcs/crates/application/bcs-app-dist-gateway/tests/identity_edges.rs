//! Identity edges of the strict group entrance: a GroupA2a cancel derives
//! its durable input id through `group_cancel_input_id`, so a retry of the
//! same request replays the same admission while another request id gets
//! another record. Covered at the level of the public gateway use cases.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]

#[path = "../../../services/bcs-dist-gateway-store/tests/common/mod.rs"]
mod common;

use async_trait::async_trait;
use bcs_app_dist_gateway::{DistGateway, DistGatewayConfig, GroupGateway};
use bcs_dist_model::*;
use bcs_service_api::{
    application::{
        dist_gateway::*,
        principal::{BotActor, CallerContext},
    },
    port::{
        dist_agent::{DirectoryError, DistSessionDirectoryPort, FrozenSessionProposal},
        dist_output::{DistTaskOutputReaderPort, FormattedFollowItem},
        repo::distributed::{
            common::StoreError,
            group_listing::{GroupIndexPage, GroupIndexQuery, GroupListingPort},
            inbox::*,
            task_feed::{RestoredTask, ResumeCheck, TaskFilter},
        },
    },
};
use common::Ports;
use futures::stream::BoxStream;
use std::sync::Arc;

/// A `g`-namespace session: only published FSM groups freeze one of these.
const GROUP_SID: &str = "s0007.g0123456789abcdef";
const GROUP_TID: &str = "s0007.g0123456789abcdef.cli01";
const GROUP: &str = "grp-editors-01";

fn me() -> GatewayCaller {
    GatewayCaller {
        tenant: TenantId("t-ant".into()),
        caller: CallerContext::Bot(BotActor {
            bot_uuid: "pa-001".into(),
        }),
    }
}

fn scope() -> TaskScope {
    TaskScope {
        tenant: TenantId("t-ant".into()),
        principal: PrincipalId("bot:pa-001".into()),
    }
}

fn target() -> SessionTarget {
    SessionTarget::Group { group: GroupId(GROUP.into()) }
}

struct AllGrants;
#[async_trait]
impl GroupGrantService for AllGrants {
    async fn grants(&self, _: &GatewayCaller, _: &GroupId) -> GroupRoundGrants {
        GroupRoundGrants { published: true, invoke: true, read: true, cancel: true }
    }
}

struct NoListings;
#[async_trait]
impl GroupListingPort for NoListings {
    async fn first_page(
        &self,
        _: &TaskScope,
        _: &GroupId,
        _: &GroupIndexQuery,
    ) -> Result<GroupIndexPage, StoreError> {
        Err(StoreError::Invalid { code: "listing_script_unsupported".into() })
    }
    async fn continue_page(
        &self,
        _: &TaskScope,
        _: &GroupId,
        _: &PageToken,
        _: &[TaskStatus],
        _: bool,
    ) -> Result<GroupIndexPage, StoreError> {
        Err(StoreError::Invalid { code: "listing_script_unsupported".into() })
    }
}

/// A permissive directory: the cancel use case never consults it, the strict
/// seed writes its session through the inbox, not through a proposal here.
struct AnyDirectory;
#[async_trait]
impl DistSessionDirectoryPort for AnyDirectory {
    async fn authorize(&self, _: &TaskScope, _: &SessionTarget) -> Result<(), DirectoryError> {
        Ok(())
    }
    async fn resolve(
        &self,
        _: &TaskScope,
        _target: &SessionTarget,
    ) -> Result<FrozenSessionProposal, DirectoryError> {
        Err(DirectoryError::NotFound)
    }
}

fn seeded_reader(p: &Ports, seeded: &Tid) -> Arc<SeededGroupTaskReader> {
    Arc::new(SeededGroupTaskReader {
        inner: bcs_dist_worker::WorkerOutputReader::new(
            p.tasks.clone(),
            p.blobs.clone(),
            Arc::new(bcs_dist_a2a_output::A2aOutputAdapter),
        ),
        seeded: seeded.clone(),
    })
}

/// The plain gateway-store reader refuses strict sessions unless the test
/// harness installs the full group archive stack; the cancel identity path
/// only needs the admission view of the seeded strict task to be live.
struct SeededGroupTaskReader {
    inner: bcs_dist_worker::WorkerOutputReader,
    seeded: Tid,
}

#[async_trait]
impl DistTaskOutputReaderPort for SeededGroupTaskReader {
    async fn restore(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<RestoredTask>, StoreError> {
        if tid == &self.seeded {
            return Ok(Some(RestoredTask::Live {
                view: TaskView {
                    scope: scope.clone(),
                    sid: Sid(GROUP_SID.into()),
                    tid: self.seeded.clone(),
                    content: TaskContent {
                        status: TaskStatus::Submitted,
                        interactions: vec![],
                        snapshot: Payload::Inline(serde_json::json!({
                            "format_version": 1, "units": []
                        })),
                        result_ref: None,
                    },
                    covered_through: None,
                },
                cursor: TaskCursor {
                    sid: Sid(GROUP_SID.into()),
                    tid: self.seeded.clone(),
                    token: ReplayToken {
                        backend: BackendId("test".into()),
                        generation: LogGeneration("1".into()),
                        value: "seeded".into(),
                    },
                },
            }));
        }
        self.inner.restore(scope, tid).await
    }
    async fn validate_resume(
        &self,
        scope: &TaskScope,
        cursor: &TaskCursor,
    ) -> Result<ResumeCheck, StoreError> {
        self.inner.validate_resume(scope, cursor).await
    }
    fn follow(
        &self,
        scope: TaskScope,
        after: TaskCursor,
    ) -> BoxStream<'static, Result<FormattedFollowItem, StoreError>> {
        self.inner.follow(scope, after)
    }
    async fn list(
        &self,
        scope: &TaskScope,
        filter: TaskFilter,
        page: bcs_service_api::port::repo::distributed::common::PageRequest,
    ) -> Result<bcs_service_api::port::repo::distributed::common::Page<TaskView>, StoreError> {
        self.inner.list(scope, filter, page).await
    }
}

fn gateway(
    p: &Ports,
    reader: Arc<SeededGroupTaskReader>,
) -> (Arc<DistGateway>, GroupGateway) {
    use bcs_dist_gateway::DistGatewayCore;
    let core = DistGatewayCore::new(
        Arc::new(bcs_dist_worker::WorkerTaskAdmission::new(
            p.inbox.clone(),
            Arc::new(|| TimestampMillis(common::NOW)),
        )),
        reader,
        p.sessions.clone(),
    );
    let gateway = Arc::new(
        DistGateway::new(
            Arc::new(core),
            Arc::new(AnyDirectory),
            DistGatewayConfig::new(64),
        )
        .unwrap(),
    );
    let group = GroupGateway::new(
        gateway.clone(),
        Arc::new(AllGrants),
        Arc::new(NoListings),
        ShardId(7),
    );
    (gateway, group)
}

fn strict_spec(sid: &Sid) -> SessionSpec {
    SessionSpec {
        schema_version: SESSION_SCHEMA_VERSION,
        sid: sid.clone(),
        shard: sid.shard().unwrap(),
        scope: scope(),
        target: target(),
        mode_envelope: ModeConfigEnvelope {
            mode: CollaborationMode::StateMachine,
            mode_version: 1,
            revision: "7".into(),
            digest: Digest("sha256:mode".into()),
            payload: Payload::Inline(serde_json::json!({})),
        },
        authorized_agents: vec![],
        limits: SessionLimits {
            max_queued_tasks: 16,
            max_task_steps: 200,
            task_timeout_millis: 1_800_000,
            max_inline_bytes: 65_536,
        },
        digest: Digest("sha256:spec".into()),
        created_at: TimestampMillis(common::NOW),
    }
}

fn strict_task(tid: &Tid) -> TaskSnapshot {
    TaskSnapshot {
        deadline: None,
        schema_version: 1,
        scope: scope(),
        sid: Sid(GROUP_SID.into()),
        tid: tid.clone(),
        content: TaskContent {
            status: TaskStatus::Submitted,
            interactions: vec![],
            snapshot: Payload::Inline(serde_json::json!({"format_version": 1, "units": []})),
            result_ref: None,
        },
        output_limits: PHASE_ONE_OUTPUT_LIMITS,
        output_usage: OutputUsage::default(),
        snapshot_event_id: None,
        source_commit: CommitSeq(0),
        created_at: TimestampMillis(common::NOW),
        updated_at: TimestampMillis(common::NOW),
    }
}

/// Admit the first task of the strict group session through the generic
/// inbox, seeding exactly what a licensed Worker bootstrap would have staged:
/// the frozen session definition and its create-once task.
async fn seed_group_session(p: &Ports) -> Tid {
    let sid = Sid(GROUP_SID.into());
    let tid = Tid(GROUP_TID.into());
    let receipt = p
        .inbox
        .admit(AdmitRequest {
            scope: scope(),
            input: InputEnvelope {
                schema_version: 1,
                sid: sid.clone(),
                tid: tid.clone(),
                input_id: InputId("ga:seed".into()),
                business_digest: Digest("sha256:seed-business".into()),
                body: InputBody::User {
                    payload: Payload::Inline(serde_json::json!({
                        "parts": [{"text": "research this"}]
                    })),
                },
            },
            create_session: Some(strict_spec(&sid)),
            create_task: Some(strict_task(&tid)),
        })
        .await
        .unwrap();
    let AdmitOutcome::Accepted(_) = receipt else {
        panic!("{receipt:?}")
    };
    tid
}

fn cancel(tid: &Tid, request_id: &str) -> CancelTask {
    CancelTask {
        target: target(),
        tid: tid.clone(),
        request_id: RequestId(request_id.into()),
        reason: None,
    }
}

#[tokio::test]
async fn a_strict_group_cancel_derives_a_stable_input_identity_per_request() {
    let p = ports();
    let tid = seed_group_session(&p).await;
    let (gateway, group) = gateway(&p, seeded_reader(&p, &tid));

    // The generic entrance never serves a strict session task.
    assert_eq!(
        gateway.cancel(&me(), cancel(&tid, "req-1")).await,
        Err(GatewayError::NotFound)
    );

    // The group entrance admits the cancel and replays the same record for
    // the same (task, request) identity.
    let first = group.cancel(&me(), cancel(&tid, "req-1")).await.unwrap();
    assert_eq!(group.cancel(&me(), cancel(&tid, "req-1")).await.unwrap(), first);

    // Another request id selects another record of the same task.
    let second = group.cancel(&me(), cancel(&tid, "req-2")).await.unwrap();
    assert_ne!(second.input_id, first.input_id);
    assert_eq!(second.tid, first.tid);
    assert_eq!(second.sid, Sid(GROUP_SID.into()));
    // Both strict identities hold exactly one durable admission record.
    for receipt in [&first, &second] {
        assert!(
            p.inbox.lookup(&scope(), &receipt.input_id).await.unwrap().is_some(),
            "the derived identity {:?} selects a durable record",
            receipt.input_id
        );
    }
}

#[tokio::test]
async fn a_strict_group_cancel_needs_the_frozen_group_target_and_grants() {
    let p = ports();
    let tid = seed_group_session(&p).await;
    let (_gateway, group) = gateway(&p, seeded_reader(&p, &tid));

    // A target other than the frozen group never reaches the cancel.
    let mut elsewhere = cancel(&tid, "req-3");
    elsewhere.target = SessionTarget::Group { group: GroupId("grp-other-01".into()) };
    assert_eq!(
        group.cancel(&me(), elsewhere).await,
        Err(GatewayError::NotFound)
    );

    // A caller without the cancel grant is refused by the same entrance.
    struct ReadOnly;
    #[async_trait]
    impl GroupGrantService for ReadOnly {
        async fn grants(&self, _: &GatewayCaller, _: &GroupId) -> GroupRoundGrants {
            GroupRoundGrants { published: true, invoke: true, read: true, cancel: false }
        }
    }
    let refused = GroupGateway::new(
        _gateway.clone(),
        Arc::new(ReadOnly),
        Arc::new(NoListings),
        ShardId(7),
    );
    assert_eq!(
        refused.cancel(&me(), cancel(&tid, "req-4")).await,
        Err(GatewayError::AccessDenied)
    );
}

fn ports() -> Ports {
    common::ports()
}
