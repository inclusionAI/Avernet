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
    async fn get(&self, did: &Did) -> Result<Option<DispatchRecord>, StoreError>;
    /// Repair a verifier hint from the authoritative outstanding handoff. Pool
    /// and due come from the dispatch snapshot, not from inbound metadata.
    async fn index_verification(&self, _pool: &PoolId, _did: &Did, _due: TimestampMillis) -> Result<(), StoreError> {
        Err(StoreError::NotApplied { code:"verification_index_unsupported".into() })
    }
    /// Unresolved remote cancellation/unknown sends remain supervised after task end.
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
    /// Normal claims cannot grant a handle to a verification-mode dispatch.
    Verification,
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
    /// Bounded due hints in one owned command partition (never a global scan).
    async fn due_verifications(&self, _pool:&PoolId, _partition:u32, _limit:NonZeroU32) -> Result<Vec<Did>,StoreError> {
        Err(StoreError::NotApplied {code:"verification_index_unsupported".into()})
    }
    /// Exact pool, partition owner and due state are checked before advancing
    /// the independent verifier epoch. None grants no handle and no IO permit.
    async fn claim_verification(&self, _pool:&PoolId, _did:&Did, _proof:&super::ownership::ShardClaim, _max_backoff:Duration) -> Result<Option<Box<dyn HeldDispatchPort>>,StoreError> {
        Err(StoreError::NotApplied {code:"verification_claim_unsupported".into()})
    }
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

#[derive(Debug, PartialEq, Eq)]
pub struct CommandDelivery {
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
    /// Reliable takeover/no-action determination, NOT remote completion.
    async fn ack(&mut self, delivery: &CommandDelivery) -> Result<(), StoreError>;
    /// Read only these partitions from now on (the ones this instance owns).
    /// Reads already in flight may still deliver; the claim decides.
    fn assign(&mut self, partitions: &[u32]);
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
    /// Fresh group Start only. Compare-and-set Claimed -> Sending with the
    /// exact immutable proof. Sending never grants a new network permit,
    /// including to the same request after an ambiguous write or takeover.
    async fn begin_group_start(&mut self, _proof: SendProof) -> Result<SendPermit, HolderError> {
        Err(HolderError::InvalidTransition { code: "group_send_unsupported".into() })
    }
    /// Relinquish normal execution: handoff key/method and due are derived
    /// from the held dispatch and persisted together; no start is permitted
    /// after this CAS. A missing secondary index is repaired by supervision.
    async fn hand_off_verification(&mut self, _backoff:Duration) -> Result<(),HolderError> {
        Err(HolderError::InvalidTransition {code:"verification_unsupported".into()})
    }
    /// Bind a matching GetTask Completed observation before retrying a missing
    /// product. This is stop evidence, not a successful business result.
    async fn record_missing_group_product(&mut self, _remote: &RemoteTaskRef) -> Result<(), HolderError> {
        Err(HolderError::InvalidTransition { code: "group_result_recovery_unsupported".into() })
    }
    /// After refresh: None = no stop proof; Some = recovering the product,
    /// with true indicating that the store clock passed the dispatch deadline.
    fn group_product_deadline_elapsed(&self) -> Option<bool> { None }
    /// Record a definitive start observation. A strictly proven `NotSent`
    /// can reopen the same immutable attempt; ambiguous outcomes never do.
    async fn record_node_start(
        &mut self,
        _delivery: DeliveryState,
        _retry_not_sent: bool,
    ) -> Result<(), HolderError> {
        Err(HolderError::InvalidTransition { code: "node_start_unsupported".into() })
    }
    /// Persist the first real response for a stable interaction before
    /// admitting its public/reducer-facing event. Synthetic errors do not use this.
    async fn record_node_response(
        &mut self,
        _response: NodeResponseEvidence,
    ) -> Result<(), HolderError> {
        Err(HolderError::InvalidTransition { code: "node_response_unsupported".into() })
    }
    async fn record_acceptance(
        &mut self,
        evidence: AcceptanceEvidence,
    ) -> Result<Option<CancelIntent>, HolderError>;
    /// Acknowledges a continuous prefix of definitively accepted inputs only.
    async fn confirm_input(
        &mut self,
        seq: InputSeq,
        evidence: AcceptanceEvidence,
    ) -> Result<IdempotentWrite, HolderError>;
    async fn record_cancel(
        &mut self,
        observation: CancelObservation,
    ) -> Result<IdempotentWrite, HolderError>;
    /// Unknown cannot be automatically promoted to an ended dispatch.
    async fn finish(
        &mut self,
        outcome: FinalDispatchOutcome,
        evidence: String,
    ) -> Result<IdempotentWrite, HolderError>;
}
