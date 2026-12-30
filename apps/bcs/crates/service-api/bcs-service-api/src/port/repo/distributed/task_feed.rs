use super::common::*;
use async_trait::async_trait;
use bcs_dist_model::*;
use futures::stream::BoxStream;

#[derive(Debug, Clone, PartialEq)]
pub struct PublishCommittedWorking {
    pub source: EffectSource,
    pub previous: Option<EventId>,
    pub event: OutputEvent,
    pub snapshot: TaskSnapshot,
}

#[derive(Debug, Clone, PartialEq)]
pub struct AppendCommittedEvents {
    pub source: EffectSource,
    pub previous: Option<EventId>,
    pub events: Vec<OutputEvent>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AppendOutcome {
    Appended,
    AlreadyApplied,
    ContentConflict,
    OutOfOrder,
}

#[derive(Debug, Clone, PartialEq)]
pub struct PublishCommittedSnapshot {
    pub source: EffectSource,
    pub snapshot: TaskSnapshot,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PublishOutcome {
    Published,
    AlreadyApplied,
    Superseded { source_commit: CommitSeq },
    ContentConflict,
}

#[async_trait]
pub trait TaskPublisherPort: Send + Sync {
    /// Verify effect provenance and the current owner when requested. For initial Working,
    /// a Worker may finish the exact locally confirmed effect, including a retry after
    /// handoff. Its event ID and task snapshot CAS also apply on retry. A text Delta
    /// may use local confirmation only on its first attempt. Cold replay uses durable evidence.
    fn verifies_current_owner(&self) -> bool { false }

    /// Append the initial Working event after its committed predecessor, then
    /// publish its covering task snapshot. A retry can finish either write
    /// from the same committed effect.
    async fn publish_working(&self, request: PublishCommittedWorking)
        -> Result<IdempotentWrite, StoreError>;
    /// Retain events and replay evidence for the Session lifetime. Resume partial
    /// batches in order and require matching evidence for AlreadyApplied.
    async fn append(&self, request: AppendCommittedEvents) -> Result<AppendOutcome, StoreError>;
    /// Output of the live Delta at the commit's consumed Inbox position.
    /// The provider still verifies the exact committed effect before publishing.
    async fn append_delta(&self, request: AppendCommittedEvents) -> Result<AppendOutcome, StoreError> {
        self.append(request).await
    }
    /// Atomically publish state/content/coverage, ordered by ORIGINAL source commit.
    async fn publish(
        &self,
        request: PublishCommittedSnapshot,
    ) -> Result<PublishOutcome, StoreError>;
}

#[derive(Debug, Clone, PartialEq)]
pub enum RestoredTask {
    Final(TaskView),
    Live { view: TaskView, cursor: TaskCursor },
}

impl RestoredTask {
    pub fn into_view(self) -> TaskView {
        match self {
            Self::Final(view) | Self::Live { view, .. } => view,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ResumeCheck {
    Valid,
    Gap,
    InvalidScope,
}

#[derive(Debug, Clone, PartialEq)]
pub enum FollowItem {
    Events {
        read_at_ms: Option<i64>,
        replay_through: Option<EventId>,
        items: Vec<OutputEvent>,
        next: TaskCursor,
    },
    Gap,
}

#[async_trait]
pub trait TaskReaderPort: Send + Sync {
    /// Read the atomic published cut, including immutable identity and frozen
    /// output limits needed when Worker first admits a task to its checkpoint.
    /// Loading a snapshot grants no publication authority.
    async fn load_snapshot(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<TaskSnapshot>, StoreError>;
    /// Optional Worker hint for the exact publication completed in this session ownership.
    /// Implementations return None on eviction or mismatch. Public reads still load current storage.
    fn locally_published_snapshot(
        &self,
        _scope: &TaskScope,
        _tid: &Tid,
        _owner: &SessionOwnership,
        _source_commit: CommitSeq,
    ) -> Option<TaskSnapshot> { None }
    /// Point lookup only. A subscription must use restore to establish its cursor.
    async fn get_view(&self, scope: &TaskScope, tid: &Tid) -> Result<Option<TaskView>, StoreError> {
        Ok(self.restore(scope, tid).await?.map(RestoredTask::into_view))
    }
    /// Fold snapshot S and events (S,H] into one consistent view. Preserve the
    /// first events when the initial snapshot has no coverage.
    async fn restore(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<RestoredTask>, StoreError>;
    /// Restore the view and, where supported, resume from the stream tail
    /// observed in the same cut. This can omit rows such as Thinking updates
    /// that are excluded from the snapshot. Providers without a distinct tail
    /// cursor use their normal restore cut.
    async fn restore_at_stream_tail(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<RestoredTask>, StoreError> {
        self.restore(scope, tid).await
    }
    /// Restore the admission cut for a streaming send, including a fast producer.
    async fn restore_at_start(
        &self,
        scope: &TaskScope,
        tid: &Tid,
    ) -> Result<Option<RestoredTask>, StoreError> {
        self.restore(scope, tid).await
    }
    async fn validate_resume(
        &self,
        scope: &TaskScope,
        cursor: &TaskCursor,
    ) -> Result<ResumeCheck, StoreError>;
    /// Validate gaps at delivery time, not only before the read. No per-event task read.
    fn follow(
        &self,
        scope: TaskScope,
        after: TaskCursor,
    ) -> BoxStream<'static, Result<FollowItem, StoreError>>;
}
