//! restore, validate_resume and the session store over the store model.
#![allow(clippy::unwrap_used, clippy::expect_used, reason = "test assertions")]

mod common;

use bcs_dist_gateway_store::{GatewaySessionStore, WORKER_ONLY};
use bcs_dist_model::*;
use bcs_dist_store::codec::encode_json;
use bcs_service_api::port::repo::distributed::common::StoreError;
use bcs_service_api::port::repo::distributed::session::SessionStorePort;
use bcs_service_api::port::repo::distributed::task_feed::*;
use bcs_store_api::document::DocumentStorePlugin;
use bcs_store_api::{StoreCapability, StorePlugin};
use bcs_test_support::store_model::Model;
use common::*;
use std::sync::Arc;

fn tid() -> Tid {
    Tid(TID.into())
}

fn cursor_at(value: &str) -> TaskCursor {
    TaskCursor {
        sid: Sid(SID.into()),
        tid: tid(),
        token: ReplayToken {
            backend: BackendId("tbase".into()),
            generation: LogGeneration("1".into()),
            value: value.into(),
        },
    }
}

#[tokio::test]
async fn restore_returns_the_stored_snapshot_with_the_cursor_at_its_coverage() {
    let f = fixture();
    f.worker.create(&snapshot(TID, TaskStatus::Submitted, None, 1)).await;
    // Nothing covered yet: the cursor is before the first entry.
    let Some(RestoredTask::Live { view, cursor }) = f.reader.restore(&scope(), &tid()).await.unwrap() else {
        panic!("expected a live task");
    };
    assert_eq!(view.content.status, TaskStatus::Submitted);
    assert_eq!(view.covered_through, None);
    assert_eq!(cursor, cursor_at("0-0"));

    // Later entries are NOT folded into the view (decision 30).
    f.worker.append(&status_event(TID, eid(12, 1), TaskStatus::Working)).await;
    f.worker.publish(&snapshot(TID, TaskStatus::Working, Some(eid(12, 1)), 1)).await;
    f.worker.append(&text_event(TID, eid(13, 1), "later")).await;
    let Some(RestoredTask::Live { view, cursor }) = f.reader.restore(&scope(), &tid()).await.unwrap() else {
        panic!("expected a live task");
    };
    assert_eq!(view.covered_through, Some(eid(12, 1)));
    assert_eq!(cursor, cursor_at("12-1"));
}

#[tokio::test]
async fn restore_of_a_finished_or_expired_task_is_final() {
    let f = fixture();
    f.worker.create(&snapshot(TID, TaskStatus::Completed, Some(eid(9, 1)), 1)).await;
    assert!(matches!(
        f.reader.restore(&scope(), &tid()).await.unwrap(),
        Some(RestoredTask::Final(view)) if view.content.status == TaskStatus::Completed
    ));
    // After the task key expired the final record answers.
    f.worker.expire(TID).await;
    assert_eq!(f.reader.restore(&scope(), &tid()).await.unwrap(), None);
    f.results.put(final_record(TID));
    let Some(RestoredTask::Final(view)) = f.reader.restore(&scope(), &tid()).await.unwrap() else {
        panic!("expected the archived task");
    };
    assert_eq!(view.content.status, TaskStatus::Completed);
    assert_eq!(view.content.snapshot, final_record(TID).snapshot);
}

#[tokio::test]
async fn another_scope_sees_no_task() {
    let f = fixture();
    f.worker.create(&snapshot(TID, TaskStatus::Working, Some(eid(2, 1)), 1)).await;
    assert_eq!(f.reader.restore(&other_scope(), &tid()).await.unwrap(), None);
    assert_eq!(
        f.reader.validate_resume(&other_scope(), &cursor_at("2-1")).await.unwrap(),
        ResumeCheck::InvalidScope
    );
}

#[tokio::test]
async fn resume_is_valid_only_at_or_after_coverage_of_a_running_task() {
    let f = fixture();
    f.worker.create(&snapshot(TID, TaskStatus::Working, Some(eid(12, 1)), 1)).await;
    f.worker.append(&status_event(TID, eid(12, 1), TaskStatus::Working)).await;
    f.worker.append(&text_event(TID, eid(13, 4), "newest")).await;
    let check = |value: &'static str| {
        let reader = &f.reader;
        async move { reader.validate_resume(&scope(), &cursor_at(value)).await.unwrap() }
    };
    assert_eq!(check("12-1").await, ResumeCheck::Valid);
    assert_eq!(check("13-4").await, ResumeCheck::Valid);
    // Before the coverage: those entries may be trimmed.
    assert_eq!(check("11-9").await, ResumeCheck::Gap);
    assert_eq!(check("not-a-position").await, ResumeCheck::Gap);
    // Beyond the newest entry: never handed out, so never followed.
    assert_eq!(check("13-5").await, ResumeCheck::Gap);
    assert_eq!(check("999999999-1").await, ResumeCheck::Gap);

    let mut other_backend = cursor_at("12-1");
    other_backend.token.backend = BackendId("other".into());
    assert_eq!(f.reader.validate_resume(&scope(), &other_backend).await.unwrap(), ResumeCheck::Gap);
    let mut other_generation = cursor_at("12-1");
    other_generation.token.generation = LogGeneration("2".into());
    assert_eq!(f.reader.validate_resume(&scope(), &other_generation).await.unwrap(), ResumeCheck::Gap);

    let mut foreign = cursor_at("12-1");
    foreign.tid = Tid("s0042.other.b21e".into());
    assert_eq!(f.reader.validate_resume(&scope(), &foreign).await.unwrap(), ResumeCheck::InvalidScope);
}

#[tokio::test]
async fn resume_on_a_finished_or_expired_task_is_a_gap() {
    let f = fixture();
    f.worker.create(&snapshot(TID, TaskStatus::Completed, Some(eid(9, 1)), 1)).await;
    assert_eq!(f.reader.validate_resume(&scope(), &cursor_at("9-1")).await.unwrap(), ResumeCheck::Gap);
    assert_eq!(f.reader.validate_resume(&scope(), &cursor_at("3-1")).await.unwrap(), ResumeCheck::Gap);
    f.worker.expire(TID).await;
    assert_eq!(f.reader.validate_resume(&scope(), &cursor_at("9-1")).await.unwrap(), ResumeCheck::Gap);
}

fn spec() -> SessionSpec {
    SessionSpec {
        context_mode: ContextMode::DownstreamAssigned, external_context_id: None,
        expires_at_ms: TimestampMillis(0),
        schema_version: 1,
        sid: Sid(SID.into()),
        shard: ShardId(42),
        scope: scope(),
        target: SessionTarget::Group { group: GroupId("grp-research-01".into()) },
        mode_envelope: ModeConfigEnvelope {
            mode: CollaborationMode::StateMachine,
            mode_version: 1,
            revision: "7".into(),
            digest: Digest("sha256:ab12".into()),
            payload: Payload::Inline(serde_json::json!({})),
        },
        authorized_agents: vec![],
        limits: SessionLimits {
            max_queued_tasks: 16,
            task_timeout_millis: 1_800_000,
            max_inline_bytes: 65_536,
        },
        digest: Digest("sha256:3f1a".into()),
        created_at: TimestampMillis(1),
    }
}

#[tokio::test]
async fn session_store_reads_the_spec_and_refuses_worker_operations() {
    let model = Arc::new(Model::default());
    let store = GatewaySessionStore::new(model.clone(), layout()).unwrap();
    let sid = Sid(SID.into());
    assert_eq!(store.get_spec(&sid).await.unwrap(), None);
    model
        .create_document(&layout().spec(&sid).unwrap(), &encode_json(&spec()).unwrap())
        .await
        .unwrap();
    assert_eq!(store.get_spec(&sid).await.unwrap(), Some(spec()));

    let refused = StoreError::NotApplied {
        code: WORKER_ONLY.into(),
    };
    assert_eq!(store.load(&sid).await, Err(refused));
}

struct NoJson(Model);
impl StorePlugin for NoJson {
    fn supports(&self, capability: StoreCapability) -> bool {
        capability != StoreCapability::DocumentCas && self.0.supports(capability)
    }
}

#[tokio::test]
async fn a_store_without_a_required_capability_is_refused_at_startup() {
    // `require` only asks `supports`, so a plugin that denies DocumentCas is enough.
    let plugin = NoJson(Model::default());
    let error = bcs_dist_store::capability::require(&[(&plugin, StoreCapability::DocumentCas)]).unwrap_err();
    assert_eq!(
        error,
        StoreError::NotApplied {
            code: "missing_store_capability:DocumentCas".into()
        }
    );
}
