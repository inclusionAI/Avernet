//! Atomic canonical-message and managed-delivery persistence. No network I/O.

use async_trait::async_trait;
use bcs_domain::message_delivery::{DeliveryFlowKind, PersistedMessageDelivery};
use bcs_domain::{DeliveryType, NewMessage, PersistedMessage};

/// Bounded operational scans. Context and uncertain-attempt expiry are
/// independent of send dispatch.
#[derive(Debug, Clone, Copy)]
pub enum DeliveryWorkBatch { Expired, Control, Recovery }

/// Maximum delivery identities examined for schema-independent historical task resolution.
pub const TASK_HANDLE_HISTORY_LIMIT: usize = 256;

/// Indexed identity/lane reads; never an environment-wide working set.
#[derive(Debug, Clone)]
pub enum DeliveryLookup {
    Id(String),
    /// At most two DISTINCT retained dispatch task identities; hex prefix only.
    TaskPrefix { prefix: String, retained_after_ms: i64, legacy_intents: Vec<String> },
    /// One bounded round-trip for at most twenty normalized selectors. Exclude
    /// at most 256 known legacy intents BEFORE the uncertain-candidate LIMIT;
    /// these are suppression evidence, not additional lookup selectors.
    TaskPrefixes { prefixes: Vec<String>, retained_after_ms: i64, legacy_intents: Vec<String> },
    /// Bounded lookup for projection recovery; at most 8 identities.
    Ids(Vec<String>),
    Request(String),
    Run { bot: String, alias: String },
    /// Exact internal Run in one Bot/Session, at most two rows to detect
    /// ambiguity. Does not interpret transport/request aliases.
    CanonicalRun { bot: String, session: String, run: String },
    Bound(String),
    Lane { bot: String, session: String },
    /// At most one unfinished Send; Inject must not block legacy drain.
    BotPending(String),
    /// At most one unfinished Send in this Bot/session lane.
    LanePending { bot: String, session: String },
    /// At most 100 unbound contexts for drain cleanup after all Sends settle.
    BotPendingContexts(String),
    LanePendingContexts { bot: String, session: String },
    /// At most one live context: expiration filtering must precede LIMIT.
    LanePendingContextCarrier { bot: String, session: String, now_ms: i64 },
    Message(String),
    /// Unfinished Sends (Queued/Dispatching/Running/Unknown) of one Session,
    /// whoever the target Bot is, in `(source_message_id, delivery_id)` order
    /// after the `after` cursor. Keyset pages follow
    /// `idx_delivery_session_message`, so a full sweep walks the Session's
    /// index entries once. Bounded by `limit` (at most 500).
    SessionUnfinished { session: String, after: Option<(String, String)>, limit: usize },
    Successor { bot: String, session: String, after_seq: i64, exclude: String, now_ms: i64 },
}

#[derive(Debug, Clone, Default)]
pub struct DeliveryQueueStatistic {
    pub flow_kind: String,
    pub kind: String,
    pub status: String,
    pub wait_reason: String,
    pub count: u64,
    pub oldest_created_at_ms: Option<i64>,
}

/// Newest bounded ordinary metadata plus every required initialization context,
/// ordered by descending sequence/identity. Count is complete; bodies are not read.
pub struct BoundDeliveryContexts {
    pub rows: Vec<PersistedMessageDelivery>,
    pub total: u64,
}

#[derive(Debug, Clone)]
pub struct DeliveryAdmissionTarget {
    /// Application rejection committed atomically with other recipients.
    pub rejection: Option<DeliveryAdmissionRejection>,
    pub target_bot_id: String,
    pub kind: DeliveryType,
    pub max_queued: u32,
    pub semantic_projection_json: serde_json::Value,
    /// Caller-preassigned canonical run identity for this delivery
    /// (Send targets only). The sending flow assigns it BEFORE the
    /// durable admission commits so the run's operation binding and
    /// frozen producer facts exist before ANY queue worker can
    /// execute the row — a callback can never observe an admitted
    /// run without its trusted operation identity (spec §8.2).
    /// `None` lets the admission assign one (legacy producers).
    pub run_id: Option<String>,
}

#[derive(Debug, Clone, Copy)]
pub enum DeliveryAdmissionRejection {
    ProviderHeadersUnsupported,
    /// Target resolution failed before dispatch. Commit an unsent Failed row
    /// for this recipient while admitting its siblings; never retry or fall
    /// back to inline delivery. Store only the fixed code, not resolver text.
    TargetUnavailable,
}
impl DeliveryAdmissionRejection {
    pub fn code(self) -> &'static str {
        match self {
            Self::ProviderHeadersUnsupported => "delivery_provider_headers_unsupported",
            Self::TargetUnavailable => "delivery_target_unavailable",
        }
    }
}

#[derive(Debug, Clone)]
pub struct DeliveryDisplayMessage {
    pub message_id: String,
    pub message: NewMessage,
    pub event: Option<super::AppendEventRecord>,
}

#[derive(Debug, Clone)]
pub struct AdmitMessageDeliveries {
    /// Optional final visible chat segment, written immediately before an
    /// internal run_reply or a chat_error projection in the same transaction.
    /// For chat_error this is the partial reply, not the error text; the primary
    /// error has no event. Ordinary Group errors never admit targets; a Task
    /// result error may carry one Send target whose semantic projection is the
    /// manager result, not the `chat_error` history row as Bot conversation input.
    pub display_message: Option<DeliveryDisplayMessage>,
    pub message_id: String,
    /// Ordinary canonical bodies use a text envelope. One-shot Group chat
    /// results may instead retain a StateMachine/Public string with Bot sender
    /// and nonempty Run identity; stores preserve that producer fact verbatim.
    pub message: NewMessage,
    pub flow_kind: DeliveryFlowKind,
    pub targets: Vec<DeliveryAdmissionTarget>,
    pub now_ms: i64,
    pub expire_at_ms: Option<i64>,
    /// Existing message.created event, when configured; committed atomically.
    /// Its public payload must use the safe history projection, not raw URLs.
    pub event: Option<super::AppendEventRecord>,
}

#[derive(Debug, Clone)]
pub struct DeliveryAdmissionResult {
    pub message: PersistedMessage,
    pub deliveries: Vec<PersistedMessageDelivery>,
    pub duplicate: bool,
}

#[derive(Debug, Clone)]
pub struct DeliveryCompareAndSet {
    pub expected_state_version: u64,
    pub delivery: PersistedMessageDelivery,
}

#[derive(Debug, thiserror::Error)]
pub enum MessageDeliveryRepoError {
    #[error("task history exceeds the lookup budget")]
    TaskHistoryLimit,
    /// A transient compare-and-set race (for example the Session sequence CAS
    /// losing to a concurrent admission). The transaction was rejected
    /// atomically, so the same admission may re-read state and be retried a
    /// bounded number of times. Distinct from [`Conflict`], which is a
    /// semantic rejection that repeats on every attempt.
    #[error("delivery state contention")]
    Contention,
    #[error("delivery state changed")]
    Conflict,
    #[error("invalid delivery operation: {0}")]
    Invalid(String),
    #[error("message delivery persistence failed: {0}")]
    Storage(String),
}

impl MessageDeliveryRepoError {
    /// Group Session row is gone (deleted while deliveries were pending).
    pub const CANONICAL_SESSION_MISSING: &'static str = "canonical_session_missing";
    /// Direct A2A Session registry row is gone.
    pub const SESSION_REGISTRY_MISSING: &'static str = "session_registry_missing";

    /// The Session an admission targets no longer exists. Deterministic:
    /// retrying the same admission can never succeed.
    pub fn is_session_missing(&self) -> bool {
        matches!(self, Self::Invalid(code)
            if code == Self::CANONICAL_SESSION_MISSING || code == Self::SESSION_REGISTRY_MISSING)
    }
}

#[cfg(test)]
mod repo_error_tests {
    use super::MessageDeliveryRepoError as E;

    #[test]
    fn session_missing_is_only_the_two_missing_codes() {
        assert!(E::Invalid(E::CANONICAL_SESSION_MISSING.into()).is_session_missing());
        assert!(E::Invalid(E::SESSION_REGISTRY_MISSING.into()).is_session_missing());
        assert!(!E::Invalid("other".into()).is_session_missing());
        assert!(!E::Storage(E::CANONICAL_SESSION_MISSING.into()).is_session_missing());
        assert!(!E::Conflict.is_session_missing());
    }
}

#[async_trait]
pub trait MessageDeliveryRepoPort: Send + Sync {
    /// Atomically admit a same-session initialization batch. Implementations
    /// must not fall back to sequential independent commits.
    async fn admit_batch(&self, _commands: Vec<AdmitMessageDeliveries>) -> Result<Vec<DeliveryAdmissionResult>, MessageDeliveryRepoError> {
        Err(MessageDeliveryRepoError::Invalid("atomic batch admission is unsupported".into()))
    }
    async fn bounded_contexts(&self, carrier: &str, limit: usize) -> Result<BoundDeliveryContexts, MessageDeliveryRepoError>;
    /// Implementations must filter at storage; no fallback to full history.
    async fn lookup(&self, scope: DeliveryLookup) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError>;
    async fn queued_bots(&self, after: &str, limit: usize) -> Result<Vec<String>, MessageDeliveryRepoError>;
    /// Complete active count, never a count of a limited page.
    async fn active_count(&self, bot: &str) -> Result<u64, MessageDeliveryRepoError>;
    /// True when another active Send or an earlier unfinished Send occupies
    /// the lane. Scalar EXISTS; the candidate itself is excluded.
    async fn lane_blocked(&self, row: &PersistedMessageDelivery) -> Result<bool, MessageDeliveryRepoError>;
    /// One oldest unfinished Send per lane, scalar projection only. Queued
    /// heads include backoff/expired entries so they cannot be overtaken.
    async fn queued_heads(&self, bot: &str, after_session: &str, limit: usize) -> Result<Vec<crate::core::message_delivery::DeliveryScheduleEntry>, MessageDeliveryRepoError>;
    /// Recovery uses an exclusive delivery-ID cursor. Expired and Control ignore
    /// `after`: successful actions leave the due set. Control reserves equal shares
    /// for dispatch timeout, run timeout, pending abort, and abort timeout, then
    /// lends unused capacity. Total <= min(limit, 200); deadlines sort before IDs
    /// within timeout classes. No global ordering across control classes.
    async fn work_batch(&self, kind: DeliveryWorkBatch, now_ms: i64, after: &str, limit: usize) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError>;
    /// `work_batch` that leaves out `exclude` (rows the scheduler has isolated),
    /// so they cannot keep occupying the slots of an ordered page. At most a
    /// few hundred ids. Stores without support ignore the exclusions.
    async fn work_batch_excluding(&self, kind: DeliveryWorkBatch, now_ms: i64, after: &str, limit: usize, exclude: &[String]) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError> {
        let _ = exclude;
        self.work_batch(kind, now_ms, after, limit).await
    }
    /// Low-frequency SQL aggregation; scrape callers must cache the result.
    async fn queue_statistics(&self) -> Result<Vec<DeliveryQueueStatistic>, MessageDeliveryRepoError>;
    /// Environment-scoped business policy; absence means disabled version zero.
    async fn load_policy(&self) -> Result<bcs_config_api::message_delivery::DeliveryPolicyRecord, MessageDeliveryRepoError> {
        Err(MessageDeliveryRepoError::Storage("delivery policy repository unavailable".into()))
    }
    /// Atomically replace exactly expected_version, incrementing by one.
    async fn replace_policy(&self, expected_version: u64, record: bcs_config_api::message_delivery::DeliveryPolicyRecord) -> Result<(), MessageDeliveryRepoError> {
        let _ = (expected_version, record);
        Err(MessageDeliveryRepoError::Storage("delivery policy repository unavailable".into()))
    }
    fn is_durable(&self) -> bool {
        false
    }
    /// Scheduler working set; production implementations filter in SQL so
    /// completed history does not grow the cost of every scheduling tick.
    async fn list_unfinished_deliveries(
        &self,
    ) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError> {
        use bcs_domain::message_delivery::MessageDeliveryStatus as Status;
        Ok(self
            .list_deliveries(None)
            .await?
            .into_iter()
            .filter(|row| {
                !matches!(
                    row.state.status,
                    Status::Completed
                        | Status::Failed
                        | Status::Cancelled
                        | Status::Expired
                        | Status::RejectedCapacity
                        | Status::Consumed
                        | Status::DiscardedContext
                )
            })
            .collect())
    }
    async fn get_delivery(
        &self,
        id: &str,
    ) -> Result<Option<PersistedMessageDelivery>, MessageDeliveryRepoError> {
        Ok(self
            .list_deliveries(None)
            .await?
            .into_iter()
            .find(|row| row.delivery_id == id))
    }
    /// Allocate the canonical sequence, append body/attachments, admit all
    /// targets and bind prior pending context in one transaction. Capacity
    /// rejection is a per-target durable outcome, not a transaction error.
    async fn admit(
        &self,
        command: AdmitMessageDeliveries,
    ) -> Result<DeliveryAdmissionResult, MessageDeliveryRepoError>;

    /// Scope is the store's configured env, never the current admission flags.
    async fn list_deliveries(
        &self,
        session_id: Option<&str>,
    ) -> Result<Vec<PersistedMessageDelivery>, MessageDeliveryRepoError>;

    /// Commit the primary transition and context changes together. If a Bot
    /// terminal has a canonical reply, its insertion/target admission belongs
    /// to this same transaction. Any version mismatch rolls everything back.
    async fn commit_transition(
        &self,
        changes: Vec<DeliveryCompareAndSet>,
        reply: Option<AdmitMessageDeliveries>,
    ) -> Result<Option<DeliveryAdmissionResult>, MessageDeliveryRepoError>;
}
