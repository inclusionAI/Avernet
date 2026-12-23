#![allow(
    dead_code,
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "Inbox provider fixtures"
)]
use crate::common::*;
use bcs_dist_model::*;
use bcs_dist_projection::OutputProjectionService;
use bcs_dist_store::{
    archive::DbArchiveStore, inbox::*,
    layout::KeyLayout, task_feed::*,
};
use bcs_service_api::port::repo::distributed::{
    common::*, inbox::*, session::*,
};
use bcs_store_api::document::DocumentStorePlugin;
use std::sync::Arc;
pub struct Fixture {
    pub storage: Arc<Recorder>,
    pub layout: KeyLayout,
    pub inbox: StoreInboxProducer,
    pub feed: Arc<StoreTaskFeed>,
    pub owner: SessionOwnership,
}
impl Fixture {
    pub async fn new() -> Self {
        let storage = Arc::new(Recorder::default());
        let layout = KeyLayout::new("inbox", "test").unwrap();
        let inbox = StoreInboxProducer::new(
            Arc::new(
                bcs_dist_store::budget::SharedScanBudget::new(
                    bcs_dist_store::budget::ScanBudgetConfig::default(),
                )
                .unwrap(),
            ),
            Arc::new(OutputProjectionService),
            storage.clone(),
            storage.clone(),
            storage.clone(),
            layout.clone(),
            Arc::new(FixedClock(100)),
            InboxProducerConfig::new(BackendId("model".into())),
        )
        .unwrap();
        let db = Arc::new(bcs_db_local::LocalSqliteDbPlugin::new().unwrap());
        bcs_db_migrations::run_sqlite_migrations(db.as_ref())
            .await
            .unwrap();
        let archive = Arc::new(DbArchiveStore::new(db, storage.clone(), layout.clone()).unwrap());
        let feed = Arc::new(
            StoreTaskFeed::new(
                TaskFeedStores {
                    documents: storage.clone(),
                    streams: storage.clone(),
                    blobs: archive.clone(),
                    results: archive.clone(),
                },
                Arc::new(OutputProjectionService),
                layout.clone(),
                TaskFeedConfig::default(),
            )
            .unwrap(),
        );
        let owner = SessionOwnership {
            sid: Sid(SID.into()),
            shard: ShardId(42),
            owner: ShardOwner {
                instance: Instance {
                    node: "worker".into(),
                    incarnation: "one".into(),
                },
                epoch: WorkerEpoch(1),
            },
        };
        let checkpoint = Checkpoint {
            format_version: 1,
            commit_seq: CommitSeq(0),
            consumed: None,
            tasks: Default::default(),
            downstream_contexts: Default::default(),
            pending_cancel_did: None,
            runner_state: None,
            dispatch_seq: Default::default(),
            deadlines: vec![],
            deadline_history: Default::default(),
            view_drafts: Default::default(),
            last_event_id: None,
            outbox: None,
        };
        storage
            .create_document(
                &layout.ckpt(&owner.sid).unwrap(),
                &serde_json::to_value(CheckpointEnvelope {
                    owner: owner.owner.clone(),
                    checkpoint,
                    recovery: RecoveryMetadata {
                        takeover_streak: 0,
                        last_attempt: None,
                        last_active_at: TimestampMillis(0),
                    },
                })
                .unwrap(),
            )
            .await
            .unwrap();
        inbox.observe(&owner).await.unwrap();
        Self {
            storage,
            layout,
            inbox,
            feed,
            owner,
        }
    }
    pub async fn admit(&self, id: &str) -> AdmitOutcome {
        self.inbox.admit(request(id)).await.unwrap()
    }
}
pub fn request(id: &str) -> AdmitRequest {
    AdmitRequest {
        scope: scope(),
        input: user_input(id, "hello"),
        create_session: Some(spec("g")),
        create_task: Some(task()),
    }
}
