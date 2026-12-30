use super::common::*;
use async_trait::async_trait;
use bcs_dist_model::*;
use std::{num::NonZeroU32, time::Duration};

#[derive(Debug, Clone, PartialEq)]
pub struct CreateCommittedDispatch {
    pub source: EffectSource,
    pub spec: DispatchSpec,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CommittedCancelIntent {
    pub source: EffectSource,
    pub did: Did,
    pub intent: CancelIntent,
}

#[derive(Debug, Clone, PartialEq)]
pub struct CommittedDispatchInput {
    pub source: EffectSource,
    pub did: Did,
    pub input: PendingInput,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ControlOutcome {
    Applied,
    AlreadyApplied,
    ContentConflict,
    SupersededTerminal {
        outcome: FinalDispatchOutcome,
        evidence: String,
    },
}

#[derive(Debug, Clone, PartialEq)]
pub struct DispatchRecord {
    pub view: DispatchView,
    pub revision: Revision,
    /// Retained evidence for the definitive terminal outcome. Unknown remote
    /// work has no terminal evidence; Supervisor must not fabricate an outcome.
    pub terminal_evidence: Option<String>,
}

#[async_trait]
pub trait DispatchControlPort: Send + Sync {
    /// Provider validates the current owner and head when requested before applying
    /// or repairing an effect, using the same read as outbox verification.
    fn verifies_current_owner(&self) -> bool { false }

    /// True if the last partial page has no outstanding IO on this shard.
    /// A supervisor may then visit another shard before fetching its continuation.
    fn scan_can_yield(&self, _shard: ShardId) -> bool { false }

    /// Unknown on legacy adapters; full phase-one assembly requires one shared identity.
    fn scan_budget_profile(&self) -> Option<super::budget::ScanBudgetProfile> {
        None
    }
    /// Success includes durable recheck registration, repaired on an existing row.
    /// Equal did with changed immutable content is a conflict, not successful NX.
    async fn create(&self, request: CreateCommittedDispatch)
    -> Result<IdempotentWrite, StoreError>;
    /// Monotonic intent: an authorized later request with a distinct ID shares
    /// an existing cancellation obligation without replacing its identity or
    /// resetting an observation. A retained successful request ID with different
    /// content conflicts. A new request against proven terminal state returns
    /// the terminal outcome and evidence; source/effect replay checks still apply.
    async fn request_cancel(
        &self,
        request: CommittedCancelIntent,
    ) -> Result<ControlOutcome, StoreError>;
    /// Deduplication survives dequeue, using retained identity/content evidence.
    async fn push_input(
        &self,
        request: CommittedDispatchInput,
    ) -> Result<ControlOutcome, StoreError>;
    async fn notify(&self, pool: &PoolId, did: &Did) -> Result<(), StoreError>;
    /// Sends the immediate hint after committed creation. Providers may log
    /// the append position here without logging each periodic re-notification.
    async fn notify_after_create(&self, pool: &PoolId, did: &Did) -> Result<(), StoreError> {
        self.notify(pool, did).await
    }
    async fn notify_after_replay(&self, pool: &PoolId, did: &Did) -> Result<(), StoreError> {
        self.notify_after_create(pool, did).await
    }
    async fn get(&self, did: &Did) -> Result<Option<DispatchRecord>, StoreError>;
    /// Unresolved remote cancellation/unknown sends remain supervised after task end.
    /// A last page ends a completed sweep. An unfinished scan returns a continuation,
    /// including when the scan budget defers IO. A caller can immediately start a new sweep.
    async fn scan_due(
        &self,
        shard: ShardId,
        now: TimestampMillis,
        page: PageRequest,
    ) -> Result<Page<Did>, StoreError>;
    /// Conditional recheck settlement; stale scans cannot erase newer obligations.
    async fn reschedule(
        &self,
        did: &Did,
        expected: Revision,
        at: TimestampMillis,
    ) -> Result<RecheckOutcome, StoreError>;
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum RecheckOutcome {
    Applied,
    NeedsRecheck,
    Ended,
}

pub enum ClaimOutcome {
    Acquired(Box<dyn HeldDispatchPort>),
    OwnedByMe(Holder),
    HeldByOther(Holder),
    Ended,
    NotFound,
    /// The claim carried a partition ownership proof that the current owner
    /// record does not confirm: another instance owns the partition now.
    NotOwner,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DispatchClaimRequest {
    pub did: Did,
    pub me: Instance,
    pub request_id: RequestId,
    /// The claimant's ownership of the dispatch's command partition, as
    /// granted by the partition owner record. With it, the claim succeeds
    /// only while that record still names exactly this claim, and may then
    /// take the call over from any other holder. Without it, only a holder
    /// proven dead may be taken over.
    pub partition: Option<super::ownership::ShardClaim>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ResumeOwnedDispatch {
    pub did: Did,
    pub previous: Holder,
    pub request_id: RequestId,
}

/// Read-only preflight for the exact immutable spec observed by the queue.
/// Return its stable start ID only for a ready request and a target that
/// guarantees durable deduplication of that request, including after restart.
#[async_trait]
pub trait FirstStartCheck: Send + Sync {
    async fn ready(&self, spec: &DispatchSpec) -> Option<RequestId>;
}

#[async_trait]
pub trait DispatchQueuePort: Send + Sync {
    /// Number of command partitions of a pool (the same for every pool).
    fn command_partitions(&self) -> u32;
    /// The command partition a dispatch's hints are posted to, `0..N`.
    fn partition_of(&self, did: &Did) -> u32;
    async fn claim(&self, request: DispatchClaimRequest) -> Result<ClaimOutcome, StoreError>;
    /// Optional one-write first claim. Older adapters use the two-step path.
    async fn claim_with_start(
        &self,
        request: DispatchClaimRequest,
        _check: &dyn FirstStartCheck,
    ) -> Result<ClaimOutcome, StoreError> {
        self.claim(request).await
    }
    /// Only after the local actor is stopped/joined. Atomically advances generation.
    async fn resume_owned(&self, request: ResumeOwnedDispatch) -> Result<ClaimOutcome, StoreError>;
    async fn notifications(
        &self,
        pool: PoolId,
        me: Instance,
    ) -> Result<Box<dyn CommandFeedPort>, StoreError>;
    /// Unfinished calls listed for one command partition of `pool`, oldest
    /// first, at most `limit`. May list too much (ended calls whose removal
    /// failed), never too little.
    async fn held_in(
        &self,
        pool: &PoolId,
        partition: u32,
        limit: NonZeroU32,
    ) -> Result<Vec<Did>, StoreError>;
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PartitionAssignment {
    /// Exact ownership claim (partition and epoch) for this assigned partition.
    pub claim: super::ownership::ShardClaim,
    /// Optional canonical stream cursor (`<major>-<minor>`) from a planned handoff.
    /// Applied only when the partition transitions to this assignment; ignored if
    /// this exact claim is already assigned.
    pub resume_cursor: Option<String>,
}

impl PartitionAssignment {
    /// The command partition number (`claim.shard.0`).
    pub fn partition(&self) -> u32 {
        self.claim.shard.0
    }
}

#[derive(Debug, PartialEq, Eq)]
pub struct CommandDelivery {
    pub hop: HopMetadata,
    pub compensation: bool,
    pub redelivered: bool,
    pub did: Did,
    pub backend: BackendId,
    pub consumer_generation: String,
    pub opaque: String,
}

#[async_trait]
pub trait CommandFeedPort: Send {
    /// Duplicate notifications and provider-specific redelivery are internal here.
    async fn receive(
        &mut self,
        max: NonZeroU32,
        timeout: Duration,
    ) -> Result<Vec<CommandDelivery>, StoreError>;
    /// Read only these partition assignments from now on (the ones this instance owns).
    /// Revoked partitions stop reading immediately; already-assigned partitions with
    /// the same `ShardClaim` keep their in-memory cursors and in-flight read.
    fn assign(&mut self, assignments: &[PartitionAssignment]);
    /// Synchronous local completion hook (zero store I/O). Marks `delivery` handled
    /// and returns the partition's current contiguous handled cursor (`<major>-<minor>`)
    /// bound to its currently assigned `ShardClaim`, if any.
    fn mark_handled(
        &mut self,
        delivery: &CommandDelivery,
    ) -> Option<(super::ownership::ShardClaim, String)> {
        let _ = delivery;
        None
    }
    /// Current contiguous handled cursor (`<major>-<minor>`) for `partition`,
    /// bound to the `ShardClaim` currently assigned to this feed. Zero store I/O.
    fn handled_cursor(
        &self,
        partition: u32,
    ) -> Option<(super::ownership::ShardClaim, String)> {
        let _ = partition;
        None
    }
}

#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum HolderError {
    #[error("dispatch holder lost")]
    Lost,
    #[error("invalid dispatch transition: {code}")]
    InvalidTransition { code: String },
    #[error(transparent)]
    Store(#[from] StoreError),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SendOperation {
    Start {
        request_id: RequestId,
    },
    Input {
        seq: InputSeq,
        request_id: RequestId,
    },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SendPermit {
    pub did: Did,
    pub holder: Holder,
    pub operation: SendOperation,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AcceptanceEvidence {
    pub operation: SendOperation,
    pub remote: RemoteTaskRef,
}

#[async_trait]
pub trait HeldDispatchPort: Send {
    fn view(&self) -> &DispatchView;
    fn holder(&self) -> &Holder;
    /// A one-use, process-local permit from a definitely successful combined
    /// claim. Never reconstruct this from a Sending read or an unknown reply.
    fn take_first_start(&mut self) -> Option<SendPermit> {
        None
    }
    async fn refresh(&mut self) -> Result<DispatchView, HolderError>;
    /// Persist possible-send intent before any network call. Every write fences holder.
    /// For Start, reject an expired deadline before granting a permit, including
    /// on a CAS retry; a permit granted earlier is not valid after the deadline.
    async fn begin_send(&mut self, operation: SendOperation) -> Result<SendPermit, HolderError>;
    async fn record_acceptance(
        &mut self,
        evidence: AcceptanceEvidence,
    ) -> Result<Option<CancelIntent>, HolderError>;
    /// Fill an accepted Task's missing context once. Fence the exact Task and
    /// reject replacement of a caller-supplied or previously observed context.
    async fn bind_context(&mut self, remote: RemoteTaskRef) -> Result<(), HolderError>;
    /// Persist a direct Message before reporting its binding or final result.
    /// A reply also confirms the next pending input in this same fenced write.
    async fn record_direct_message(
        &mut self,
        operation: SendOperation,
        message: DirectMessage,
    ) -> Result<(), HolderError>;
    /// Acknowledges a continuous prefix of definitively accepted inputs only.
    async fn confirm_input(
        &mut self,
        seq: InputSeq,
        evidence: AcceptanceEvidence,
    ) -> Result<IdempotentWrite, HolderError>;
    /// Retire a refused structured reply. An uncertain delivery must never use this path.
    async fn reject_input(&mut self, seq: InputSeq, message: Digest) -> Result<IdempotentWrite, HolderError>;
    async fn record_cancel(
        &mut self,
        observation: CancelObservation,
    ) -> Result<IdempotentWrite, HolderError> {
        self.record_cancel_response(observation, None).await
    }
    /// Validate the Task and store any newly learned context atomically with
    /// the cancellation observation. A takeover must see both or neither.
    async fn record_cancel_response(
        &mut self,
        observation: CancelObservation,
        remote: Option<RemoteTaskRef>,
    ) -> Result<IdempotentWrite, HolderError>;
    /// Unknown cannot be automatically promoted to an ended dispatch.
    async fn finish(
        &mut self,
        outcome: FinalDispatchOutcome,
        evidence: String,
    ) -> Result<IdempotentWrite, HolderError>;
}
