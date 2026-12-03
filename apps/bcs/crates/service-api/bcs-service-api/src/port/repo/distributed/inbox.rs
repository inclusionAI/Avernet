use super::common::*;
use async_trait::async_trait;
use bcs_dist_model::*;
use serde::{Deserialize, Serialize};
use std::{num::NonZeroU32, time::Duration};

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AdmitRequest {
    /// Trusted authenticated scope; checked against the immutable SessionSpec.
    pub scope: TaskScope,
    pub input: InputEnvelope,
    pub create_session: Option<SessionSpec>,
    pub create_task: Option<TaskSnapshot>,
}

/// Identifies one semantic report across Connector holders. Captured before payload offload.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ConnectorEventIdentity {
    pub round: Option<u64>,
    pub state: String,
}
#[derive(Debug, Clone, PartialEq)]
pub struct ConnectorAdmission {
    pub input: InputEnvelope,
    pub identity: ConnectorEventIdentity,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AdmitOutcome {
    Accepted(AdmissionReceipt),
    Duplicate(AdmissionReceipt),
    ContentConflict,
    Quarantined,
}

#[derive(Debug, Clone, PartialEq)]
pub struct AppendAgentEvent {
    pub sid: Sid,
    pub tid: Tid,
    pub event: AgentEvent,
}

#[async_trait]
pub trait InboxProducerPort: Send + Sync {
    /// Read the single scoped admission document. A record is not a success
    /// receipt: callers must still confirm/repair via admit.
    /// Unsupported legacy providers fail explicitly rather than pretend absent.
    async fn lookup(&self, _scope: &TaskScope, _id: &InputId) -> Result<Option<AdmitRequest>, StoreError> {
        Err(StoreError::Invalid { code: "admission_lookup_unsupported".into() })
    }

    /// Report an existing dispatch into its frozen Session scope. A replay from another
    /// holder can carry different payload bytes; the first accepted report wins.
    async fn admit_connector(
        &self,
        _request: ConnectorAdmission,
    ) -> Result<AdmitOutcome, StoreError> {
        Err(StoreError::Invalid {
            code: "connector_admission_unsupported".into(),
        })
    }

    /// Optional shared scan-budget profile used by Worker startup validation.
    fn scan_budget_profile(&self) -> Option<super::budget::ScanBudgetProfile> {
        None
    }
    /// Success requires recoverable input, initial task/spec and durable activation,
    /// including recoverable discovery without relying on optional wake delivery.
    /// Retry completes partial activation before returning Duplicate. Conflicting
    /// content under the same scoped InputId never returns success. Critical
    /// Agent InputId uses the provider's documented stable did/remote-event ID
    /// algorithm and is verified before journaling; holder/sequence are excluded.
    async fn admit(&self, request: AdmitRequest) -> Result<AdmitOutcome, StoreError>;
    /// Intermediate events only; retry keeps (did, holder epoch, seq) unchanged.
    /// Repeating the same content returns the original position; conflicting
    /// content for that identity fails.
    /// Success also requires activation, even if no notification can be delivered.
    async fn append_stream(&self, request: AppendAgentEvent) -> Result<InboxPos, StoreError>;
    /// The Connector already confirmed a Delta in this dispatch and holder epoch.
    /// This hint affects notification batching only, never append or discovery.
    async fn append_followup_delta(&self, request: AppendAgentEvent) -> Result<InboxPos, StoreError> {
        self.append_stream(request).await
    }
}

/// Ephemeral acknowledgement identity; not serializable or a recovery cursor.
/// ```compile_fail
/// use bcs_service_api::port::repo::distributed::inbox::DeliveryReceipt;
/// fn persist(receipt: DeliveryReceipt) { let _ = serde_json::to_string(&receipt); }
/// ```
#[derive(Debug, PartialEq, Eq)]
pub struct DeliveryReceipt {
    pub backend: BackendId,
    pub consumer_generation: String,
    pub opaque: String,
}

#[derive(Debug)]
pub struct SessionBatch {
    pub sid: Sid,
    pub entries: Vec<InputEnvelope>,
    /// May advance across duplicate physical records even when entries is empty.
    pub read_through: InboxPos,
    pub delivery: DeliveryReceipt,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SessionFeedFailure {
    pub sid: Sid,
    pub error: StoreError,
}

#[derive(Debug)]
pub struct FeedBatch {
    pub sessions: Vec<SessionBatch>,
    pub hints: Vec<Sid>,
    /// Failed sessions are suspended until watch rebuilds from durable consumed.
    /// The caller must handle these failures; other sessions remain readable.
    pub failures: Vec<SessionFeedFailure>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReadLimits {
    pub max_sessions: NonZeroU32,
    pub max_entries: NonZeroU32,
    pub max_bytes: NonZeroU32,
}

#[async_trait]
pub trait ShardFeedPort: Send {
    /// None means earliest retained required input, never "tail only".
    async fn watch(&mut self, sid: Sid, after: Option<InboxPos>) -> Result<(), StoreError>;
    /// If supported, validate the current commit, confirm its optional delivery,
    /// apply retention and install a watch at its consumed position as one operation.
    /// False means unsupported and must have no side effects. Errors may be retried.
    async fn resume_committed(
        &mut self, _proof: &CommitReceipt, _delivery: Option<&DeliveryReceipt>,
    ) -> Result<bool, StoreError> { Ok(false) }

    async fn unwatch(&mut self, sid: &Sid) -> Result<(), StoreError>;
    /// Event-driven readers must inspect only this watch (no sibling fallback).
    async fn next_for(&mut self, _sid: &Sid, _limits: ReadLimits) -> Result<FeedBatch, StoreError> {
        Err(StoreError::Invalid { code: "targeted_read_unsupported".into() })
    }
    /// Ordered within each session; physical duplicates are classified by provider.
    async fn next(
        &mut self,
        limits: ReadLimits,
        timeout: Duration,
    ) -> Result<FeedBatch, StoreError>;
}

/// A pending page was not read; retry from the same cursor when resources free up.
pub const PENDING_SCAN_DEFERRED: &str = "pending_scan_deferred";

/// Ephemeral position within one shard's disposable wake stream, never an Inbox ack.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WakePosition(pub u64, pub u64);
#[derive(Debug)]
pub struct WakePage {
    pub through: Option<WakePosition>,
    pub sids: Vec<Sid>,
}

#[async_trait]
pub trait InboxConsumerPort: Send + Sync {
    /// Older providers keep their existing scheduler until they support both wake and targeted read.
    fn supports_sid_wakes(&self) -> bool { false }
    async fn read_wakes(&self, _shard: ShardId, _after: Option<WakePosition>, _wait: Duration) -> Result<WakePage, StoreError> {
        Err(StoreError::Invalid { code: "shard_wake_unsupported".into() })
    }
    fn reader_resources(&self) -> Option<InboxReaderResources> {
        None
    }
    /// Unknown on legacy adapters; full phase-one assembly requires one shared identity.
    fn scan_budget_profile(&self) -> Option<super::budget::ScanBudgetProfile> {
        None
    }
    async fn open(&self, shard: ShardId) -> Result<Box<dyn ShardFeedPort>, StoreError>;
    async fn has_unconsumed(&self, sid: &Sid, after: Option<&InboxPos>)
    -> Result<bool, StoreError>;
    /// Validate committed coverage. Shared physical partitions can acknowledge
    /// only a contiguous committed prefix, never skip another session's work.
    async fn confirm_committed(
        &self,
        delivery: &DeliveryReceipt,
        proof: &CommitReceipt,
    ) -> Result<(), StoreError>;
    async fn trim_committed(&self, proof: &CommitReceipt) -> Result<(), StoreError>;
    /// Includes future deadlines. Takeover must activate these sessions, not just seal.
    /// `limit` is an upper bound: budgets may reduce the page size. Follow `next`
    /// even if fewer items were returned. `NotApplied` with `PENDING_SCAN_DEFERRED`
    /// means no page was read and `after` must be retried.
    async fn enumerate_pending(
        &self,
        shard: ShardId,
        page: PageRequest,
    ) -> Result<Page<Sid>, StoreError>;
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct InboxReaderResources {
    pub max_document_bytes: usize,
    pub max_readers: usize,
    pub max_watches: usize,
    pub max_receipts: usize,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScheduleToken {
    pub sid: Sid,
    pub owner_epoch: WorkerEpoch,
    pub opaque: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ScheduleObservation {
    Observed(ScheduleToken),
    Fenced,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SettleSession {
    pub owner: SessionOwnership,
    pub observed: ScheduleToken,
    pub next_check: Option<TimestampMillis>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SettleOutcome {
    Applied,
    NeedsRecheck,
    Fenced,
}

/// Exact persisted outbox for which the worker completed a fenced settlement.
/// This is a recovery scheduling hint, never permission to skip replay on acquisition.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SettledHead {
    pub source_commit: CommitSeq,
    pub commit_id: CommitId,
    pub content_digest: Digest,
}

#[async_trait]
pub trait InboxSchedulingPort: Send + Sync {
    /// Read-only; providers can also certify staged discovery revisions for later cleanup.
    /// Older providers without a witness conservatively replay a retained batch.
    async fn settled_head(&self, _sid: &Sid) -> Result<Option<SettledHead>, StoreError> {
        Ok(None)
    }

    /// Unknown on legacy adapters; full phase-one assembly requires one shared identity.
    fn scan_budget_profile(&self) -> Option<super::budget::ScanBudgetProfile> {
        None
    }
    /// Install/confirm the monotonic scheduling owner fence BEFORE checking work.
    async fn observe(&self, owner: &SessionOwnership) -> Result<ScheduleObservation, StoreError>;
    /// Atomic token AND owner check. Every admitted batch invalidates prior tokens,
    /// including no-op due-time changes. NeedsRecheck requires a fresh decision.
    async fn settle(&self, request: SettleSession) -> Result<SettleOutcome, StoreError>;
    /// Bounded, fair paging; busy low-score members must not starve other sessions.
    async fn due(
        &self,
        shard: ShardId,
        now: TimestampMillis,
        page: PageRequest,
    ) -> Result<Page<Sid>, StoreError>;
}
