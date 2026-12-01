//! Admission is stored in one scoped document keyed by `(scope, input_id)`.
//! Schedule EQ is the unique accept/close linearization point. All durable
//! records are retained; active membership provides durable discovery while the
//! wake stream is only an optional accelerator.
use super::{Clock, state::*, storage::*};
use crate::{capability, codec::encode_wake_entry, layout::KeyLayout};
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{common::StoreError, inbox::*};
use bcs_store_api::{
    StoreCapability, document::DocumentStorePlugin, stream::*, zset::*,
};
use std::{
    sync::{
        Arc,
        atomic::{AtomicU64, AtomicUsize, Ordering},
    },
    time::Duration,
};

#[derive(Debug, Clone)]
pub struct InboxProducerConfig {
    pub backend: BackendId,
    pub wake_trim_every: u64,
    pub wake_max_len: u64,
    pub max_input_bytes: usize,
    pub max_document_bytes: usize,
    pub max_watches: usize,
    pub max_readers: usize,
    pub max_receipts: usize,
    /// Shared store connection-pool capacity; scan IO is at most one quarter.
    pub connection_pool_size: usize,
}
impl InboxProducerConfig {
    pub fn new(backend: BackendId) -> Self {
        Self {
            backend,
            wake_trim_every: 128,
            wake_max_len: 4096,
            max_input_bytes: 64 * 1024,
            max_document_bytes: 960 * 1024,
            max_watches: 128,
            max_readers: 64,
            max_receipts: 256,
            connection_pool_size: 32,
        }
    }
    fn validate(&self) -> Result<(), StoreError> {
        if self.wake_trim_every == 0
            || self.backend.0.is_empty()
            || serde_json::to_vec(&self.backend.0).map_or(true, |b| b.len() > 256)
            || self.max_input_bytes == 0
            || self.max_input_bytes > 64 * 1024
            || self.max_document_bytes > 1024 * 1024
            || self.max_document_bytes < 256 * 1024
            || self.max_watches == 0
            || self.max_watches > 128
            || self.max_readers == 0
            || self.max_readers > 128
            || self.max_receipts == 0
            || self.max_receipts > 1024
            || self.connection_pool_size < 4
        {
            return Err(invalid("admission_configuration"));
        }
        Ok(())
    }
}
pub const LOG_GENERATION: &str = "1";
#[derive(Clone)]
pub struct StoreInboxProducer {
    pub(super) inner: Arc<Inner>,
}
pub(super) struct Inner {
    pub projection: Arc<dyn bcs_service_api::core::dist_projection::OutputProjectionCoreService>,
    pub documents: Arc<dyn DocumentStorePlugin>,
    pub zset: Arc<dyn ZSetStorePlugin>,
    pub stream: Arc<dyn StreamStorePlugin>,
    pub layout: KeyLayout,
    pub clock: Arc<dyn Clock>,
    pub config: InboxProducerConfig,
    pub io: tokio::sync::Semaphore,
    pub readers: Arc<tokio::sync::Semaphore>,
    pub watches: Arc<tokio::sync::Semaphore>,
    pub(super) streaming: super::streaming::Streaming,
    pub wake_appends: AtomicU64,
    pub slot_rotation: AtomicUsize,
    pub discovery_candidates: std::sync::Mutex<std::collections::VecDeque<super::discovery::Candidate>>,
    pub receipts: std::sync::Mutex<std::collections::BTreeMap<String, super::consumer::Delivery>>,
    pub receipt_sequence: AtomicU64,
    pub marker_backoff: std::sync::Mutex<std::collections::BTreeMap<String, std::time::Instant>>,
    pub scan_budget: Arc<dyn bcs_service_api::port::repo::distributed::budget::ScanBudgetPort>,
}
impl StoreInboxProducer {
    #[allow(
        clippy::too_many_arguments,
        reason = "injected storage and pure validation boundaries"
    )]
    pub fn new(
        scan_budget: Arc<dyn bcs_service_api::port::repo::distributed::budget::ScanBudgetPort>,
        projection: Arc<dyn bcs_service_api::core::dist_projection::OutputProjectionCoreService>,
        documents: Arc<dyn DocumentStorePlugin>,
        zset: Arc<dyn ZSetStorePlugin>,
        stream: Arc<dyn StreamStorePlugin>,
        layout: KeyLayout,
        clock: Arc<dyn Clock>,
        config: InboxProducerConfig,
    ) -> Result<Self, StoreError> {
        capability::require(&[
            (documents.as_ref(), StoreCapability::DocumentCas),
            (zset.as_ref(), StoreCapability::ZSet),
            (stream.as_ref(), StoreCapability::Stream),
        ])?;
        config.validate()?;
        crate::budget::validate_profile(&scan_budget.profile(), config.connection_pool_size)?;
        Ok(Self {
            inner: Arc::new(Inner {
                projection,
                documents,
                zset,
                stream,
                layout,
                clock,
                io: tokio::sync::Semaphore::new((config.connection_pool_size / 4).min(8)),
                readers: Arc::new(tokio::sync::Semaphore::new(config.max_readers)),
                watches: Arc::new(tokio::sync::Semaphore::new(config.max_watches)),
                config,
                streaming: Default::default(),
                wake_appends: AtomicU64::new(0),
                slot_rotation: AtomicUsize::new(0),
                discovery_candidates: std::sync::Mutex::new(Default::default()),
                receipts: std::sync::Mutex::new(Default::default()),
                receipt_sequence: AtomicU64::new(0),
                marker_backoff: Default::default(),
                scan_budget,
            }),
        })
    }
    pub async fn admission_decision(
        &self,
        scope: &TaskScope,
        input_id: &InputId,
    ) -> Result<Option<AdmitOutcome>, StoreError> {
        let key = self.inner.layout.admission(scope, input_id)?;
        let Some((_, record)) = self.admission_record(&key).await? else {
            return Ok(None);
        };
        Ok(record
            .decision
            .as_ref()
            .map(|d| self.outcome(&record, d, false)))
    }
    pub(super) fn outcome(&self, c: &AdmissionRecord, d: &Decision, new: bool) -> AdmitOutcome {
        match d {
            Decision::Rejected => return AdmitOutcome::Quarantined,
            Decision::ContentConflict => return AdmitOutcome::ContentConflict,
            Decision::Accepted => {}
        }
        let i = &c.request.input;
        let receipt = AdmissionReceipt {
            sid: i.sid.clone(),
            tid: i.tid.clone(),
            input_id: i.input_id.clone(),
            business_digest: i.business_digest.clone(),
        };
        if new {
            AdmitOutcome::Accepted(receipt)
        } else {
            AdmitOutcome::Duplicate(receipt)
        }
    }
    pub(super) fn position(&self, sid: &Sid, id: StreamId) -> InboxPos {
        InboxPos {
            sid: sid.clone(),
            token: ReplayToken {
                backend: self.inner.config.backend.clone(),
                generation: LogGeneration(LOG_GENERATION.into()),
                value: format!("{}-{}", id.major, id.minor),
            },
        }
    }
    pub(super) async fn wake(&self, sid: &Sid) -> Result<(), StoreError> {
        let shard = KeyLayout::shard_of(sid)?;
        let _permit = self.io_permit().await?;
        let action = async {
            self.inner.stream.append(
                &self.inner.layout.wake(shard), AppendId::Auto, &encode_wake_entry(sid),
            ).await?;
            if self.inner.wake_appends.fetch_add(1, Ordering::Relaxed)
                .is_multiple_of(self.inner.config.wake_trim_every)
            {
                self.inner.stream.trim(
                    &self.inner.layout.wake(shard), TrimPolicy::MaxLen(self.inner.config.wake_max_len),
                ).await?;
            }
            Ok::<_, bcs_store_api::StoreError>(())
        };
        tokio::time::timeout(Duration::from_millis(100), action).await
            .map_err(|_| unknown("scheduling_wake"))?
            .map_err(|e| crate::error::from_write(&e, "scheduling_wake"))
    }
}
#[async_trait]
impl InboxProducerPort for StoreInboxProducer {
    async fn lookup(&self, scope: &TaskScope, id: &InputId) -> Result<Option<AdmitRequest>, StoreError> {
        let key = self.inner.layout.admission(scope, id)?;
        self.admission_record(&key).await.map(|record| record.map(|(_, c)| c.request))
    }

    fn scan_budget_profile(
        &self,
    ) -> Option<bcs_service_api::port::repo::distributed::budget::ScanBudgetProfile> {
        Some(self.inner.scan_budget.profile())
    }
    async fn admit(&self, request: AdmitRequest) -> Result<AdmitOutcome, StoreError> {
        match self.admit_scoped(request, None, None).await? {
            AdmissionResult::Outcome(outcome) => Ok(outcome),
            // The generic entry never drives a strict record (marker check
            // below); reaching staging here is an invariant break.
            AdmissionResult::Staged => Err(unknown("strict_admission_staged")),
        }
    }
    async fn admit_connector(
        &self,
        request: ConnectorAdmission,
    ) -> Result<AdmitOutcome, StoreError> {
        let spec = self
            .frozen_spec(&request.input.sid)
            .await?
            .ok_or_else(|| StoreError::NotApplied {
                code: "session_not_found".into(),
            })?;
        match self
            .admit_scoped(
                AdmitRequest {
                    scope: spec.scope.clone(),
                    input: request.input,
                    create_session: None,
                    create_task: None,
                },
                Some(request.identity),
                None,
            )
            .await?
        {
            AdmissionResult::Outcome(outcome) => Ok(outcome),
            AdmissionResult::Staged => Err(unknown("strict_admission_staged")),
        }
    }
    async fn append_stream(&self, request: AppendAgentEvent) -> Result<InboxPos, StoreError> {
        self.append_intermediate(request, false).await
    }
    async fn append_followup_delta(&self, request: AppendAgentEvent) -> Result<InboxPos, StoreError> {
        self.append_intermediate(request, true).await
    }

    async fn admit_strict_cancel(&self, request: AdmitRequest) -> Result<AdmitOutcome, StoreError> {
        if !matches!(request.input.body, InputBody::Cancel { .. }) {
            return Err(invalid("strict_cancel_body"));
        }
        match self.admit_scoped(request, None, Some(StrictEntry::Cancel)).await? {
            AdmissionResult::Outcome(AdmitOutcome::Quarantined) => Err(strict_cancel_not_active()),
            AdmissionResult::Outcome(outcome) => Ok(outcome),
            AdmissionResult::Staged => Err(invalid("strict_cancel_staged")),
        }
    }

    async fn stage_strict_round(
        &self,
        request: AdmitRequest,
        round: StrictRoundIdentity,
    ) -> Result<StrictRoundStage, StoreError> {
        let outcome = self
            .admit_strict_round(
                request,
                StrictRound {
                    request_id: round.request_id,
                    generation: round.generation,
                },
            )
            .await?;
        Ok(match outcome {
            crate::group_admission::StrictOutcome::Staged => StrictRoundStage::Staged,
            crate::group_admission::StrictOutcome::Delivered(inner) => {
                StrictRoundStage::Delivered(inner)
            }
        })
    }
}

/// Terminal state of one admission visit: a public outcome, or a staged
/// strict record waiting for its checkpoint license.
pub(super) enum AdmissionResult {
    Outcome(AdmitOutcome),
    Staged,
}

enum StrictEntry {
    Start(StrictRound),
    Cancel,
}

fn advance_error(error: StoreError, op: &str) -> StoreError {
    match error {
        StoreError::NotApplied { ref code } if code == "inbox_schedule_full" => error,
        _ => unknown(op),
    }
}

fn strict_cancel_not_active() -> StoreError {
    StoreError::NotApplied { code: STRICT_CANCEL_NOT_ACTIVE.into() }
}

impl StoreInboxProducer {
    /// Same-message-key re-admission at a newer generation over a
    /// decided-Rejected strict record (the forfeited claim of a duel
    /// loser): the stale record is superseded wholesale by a fresh one and
    /// the caller advances it as a new admission (stage-then-deliver under
    /// the license gate). Live or undecided records are never superseded —
    /// their entry-isolation rules stay exactly as they were. Returns true
    /// when this call installed the fresh record.
    pub async fn supersede_rejected_strict(
        &self,
        key: &str,
        request: AdmitRequest,
        connector: Option<ConnectorEventIdentity>,
        round: &StrictRound,
    ) -> Result<bool, StoreError> {
        // The caller passes a prepared request: `prepare` already recomputed
        // the durable business digest in place.
        let op = request.input.input_id.0.clone();
        let mut budget = EqBudget::new();
        loop {
            budget.attempt(&op).await?;
            let Some((version, found)) = budget.io(&op, self.admission_record(key)).await?
            else {
                return Ok(false);
            };
            let supersedeable = found.start() && found.strict.as_ref().is_some_and(|previous| {
                found.decision.as_ref() == Some(&Decision::Rejected)
                    && previous.request_id == round.request_id
                    && round.generation > previous.generation
            });
            if !supersedeable {
                return Ok(false);
            }
            budget.io(&op, self.release_slot(key, &found)).await?;
            let (_, schedule) = budget
                .io(&op, self.schedule(&request.input.sid))
                .await?;
            let admission =
                self.new_admission(request.clone(), schedule.generation, connector.clone(), Some(round.clone()))?;
            if budget
                .io(&op, self.save_version(key, Some(version), &admission, &op))
                .await?
                .is_some()
            {
                return Ok(true);
            }
            // CAS lost: re-read and re-classify; a competitor superseded it.
        }
    }

    /// Zero-write fence for resumed generic entries: a session that became
    /// strictly claimed (a staged strict slot, or a committed strict license)
    /// never resumes a stranded generic admission record. Two bounded reads
    /// in the worst case; decided records never reach this fence.
    async fn fence_strict_claim(&self, sid: &Sid) -> Result<(), StoreError> {
        let (_, schedule) = self.schedule(sid).await?;
        let claimed = if schedule.strict_claimed || schedule.slots.values().any(|slot| slot.strict) {
            true
        } else {
            crate::group_admission::probe_strict_license(
                &self.inner.documents,
                &self.inner.layout,
                sid,
            )
            .await?
            .is_some()
        };
        if claimed {
            return Err(StoreError::NotApplied {
                code: "strict_claim_source".into(),
            });
        }
        Ok(())
    }

    /// Forfeit a CAS-losing strict round's staged claim. The record is fenced
    /// with a durable rejection (it can never again resume into a Start feed
    /// entry or decision) and its schedule slot is freed, so a duel loser
    /// leaves no resident claim and never burns the per-session slot budget.
    /// Idempotent; delivered or already-fenced records are left untouched.
    pub async fn abandon_strict_start(
        &self,
        request: AdmitRequest,
        round: StrictRound,
    ) -> Result<(), StoreError> {
        self.abandon_strict_id(&request.scope, &request.input.input_id, &request.input.sid, &request.input.tid, round).await
    }

    pub(super) async fn abandon_strict_id(&self, scope: &TaskScope, id: &InputId, sid: &Sid, tid: &Tid, round: StrictRound) -> Result<(), StoreError> {
        let key = self.inner.layout.admission(scope, id)?;
        let op = id.0.as_str();
        let mut budget = EqBudget::new();
        loop {
            budget.attempt(op).await?;
            let Some((v, mut record)) = budget
                .io(op, self.admission_record(&key))
                .await? else { return Ok(()); };
            // Identity is scoped by the admission key (scope + input id);
            // sid/tid/round re-check the stored record against this round.
            // The business digest is deliberately not compared here: `prepare`
            // recomputes it from the stored wire, and the abandonment path
            // passes the caller's digest-bearing request straight through.
            let same = record.start()
                && record.strict.as_ref() == Some(&round)
                && &record.request.input.sid == sid
                && &record.request.input.tid == tid;
            if !same {
                return Ok(());
            }
            if record.decision == Some(Decision::Rejected) {
                return self.release_slot(&key, &record).await;
            }
            if record.decision.is_some() { return Ok(()); }
            record.decision = Some(Decision::Rejected);
            match budget.io(op, self.save_version(&key, Some(v), &record, op)).await? {
                Some(_) => {
                    // Free the strict slot: decided records release cleanly
                    // through the same schedule CAS path the Done flow uses.
                    self.release_slot(&key, &record).await?;
                    return Ok(());
                }
                None => continue,
            }
        }
    }

    /// Strict-group entry: stages the repairable pre-writes and, once the
    /// checkpoint license covers this exact request id/generation/Tid,
    /// delivers the Start feed entry exactly once. Never callable through
    /// the generic (`InboxProducerPort::admit`) path.
    pub async fn admit_strict_round(
        &self,
        mut request: AdmitRequest,
        round: StrictRound,
    ) -> Result<crate::group_admission::StrictOutcome, StoreError> {
        // First-identity adoption: every license-repair rebuild pass carries
        // no session pre-write, so it adopts the record's staged
        // `create_session` instead of failing the digest equality with the
        // record's first construction (plan T2: a retry keeps the first
        // identity and configuration).
        if request.create_session.is_none() {
            let key = self
                .inner
                .layout
                .admission(&request.scope, &request.input.input_id)?;
            if let Some((_, existing)) = self.admission_record(&key).await? {
                request.create_session = existing.request.create_session.clone();
            }
        }
        if !matches!(request.input.body, InputBody::User { .. }) {
            return Err(invalid("strict_start_body"));
        }
        match self.admit_scoped(request, None, Some(StrictEntry::Start(round))).await? {
            AdmissionResult::Outcome(outcome) => {
                Ok(crate::group_admission::StrictOutcome::Delivered(outcome))
            }
            AdmissionResult::Staged => Ok(crate::group_admission::StrictOutcome::Staged),
        }
    }

    async fn admit_scoped(
        &self,
        mut request: AdmitRequest,
        connector: Option<ConnectorEventIdentity>,
        strict: Option<StrictEntry>,
    ) -> Result<AdmissionResult, StoreError> {
        if let Err(error) = self.prepare(&mut request, connector.as_ref(), matches!(strict, Some(StrictEntry::Start(_)))).await {
            if matches!(&error, StoreError::Invalid { code } if code == "frozen_spec_conflict" || code == "frozen_task_conflict") {
                return Ok(AdmissionResult::Outcome(AdmitOutcome::ContentConflict));
            }
            if matches!(&error, StoreError::NotApplied { code } if code != "session_not_found")
                || matches!(&error, StoreError::OutcomeUnknown { .. })
            {
                return Err(unknown(&request.input.input_id.0));
            }
            return Err(error);
        }
        let key = self
            .inner
            .layout
            .admission(&request.scope, &request.input.input_id)?;
        let op = request.input.input_id.0.clone();
        let sid = request.input.sid.clone();
        let digest = request.input.business_digest.clone();
        // A forfeited (decided-Rejected) strict claim is superseded by the
        // same message key at a newer generation: the loser's re-admission
        // retargets its own durable record instead of wedging at the entry
        // isolation (same rid, new round generation, old decision = Rejected).
        if let Some(StrictEntry::Start(round)) = &strict
            && self
                .supersede_rejected_strict(&key, request.clone(), connector.clone(), round)
                .await?
        {
            return self.advance(&key, true).await.map_err(|e| advance_error(e, &op));
        }
        let existing = match self.admission_record(&key).await.map_err(|_| unknown(&op))? {
            Some((_, existing)) => existing,
            None => {
                let (_, schedule) = self.schedule(&request.input.sid).await.map_err(|_| unknown(&op))?;
                // A staged slot or the single persistent claim fences a generic
                // (old JSON-RPC) admission is rejected here, before its
                // record is written and before any physical write.
                if strict.is_none()
                    && connector.is_none()
                    && (schedule.strict_claimed || schedule.slots.values().any(|slot| slot.strict))
                {
                    return Err(StoreError::NotApplied {
                        code: "strict_claim_source".into(),
                    });
                }
                let round = match &strict {
                    Some(StrictEntry::Start(round)) => Some(round.clone()),
                    Some(StrictEntry::Cancel) => Some(self.strict_cancel_round(&request).await?
                        .ok_or_else(strict_cancel_not_active)?),
                    None => None,
                };
                let admission = self.new_admission(request, schedule.generation, connector.clone(), round)?;
                if self.save(&key, None, &admission, &op).await? {
                    return self.advance(&key, true).await.map_err(|e| advance_error(e, &op));
                }
                // Another writer won create CAS. Use the same outcome as if
                // the first read had seen its record, so Worker can reconcile
                // differing server-generated initialization with caller intent.
                self.admission_record(&key)
                    .await
                    .map_err(|_| unknown(&op))?
                    .ok_or_else(|| unknown(&op))?
                    .1
            }
        };
        if existing.request.input.business_digest != digest
            && super::validation::request_digest(&existing.request, existing.connector.as_ref())? != digest
        {
            return Ok(AdmissionResult::Outcome(AdmitOutcome::ContentConflict));
        }
        // Each entry can repair only its own record and the first bound
        // identity wins. A cancel retry never adopts a new generation.
        match (&existing.strict, &strict) {
            (Some(stored), Some(StrictEntry::Start(round))) if stored == round && existing.start() => {}
            (Some(_), Some(StrictEntry::Cancel)) if !existing.start() => {}
            (Some(_), _) | (_, Some(_)) => {
                return Err(StoreError::NotApplied {
                    code: "strict_admission_entry".into(),
                });
            }
            (None, None) => {}
        }
        // An undecided record resumes its phase machine here, including the
        // Start stream append: a session strictly claimed since that record
        // stranded must never resume it. Decided records only replay their
        // terminal outcome and cannot produce new physical state.
        if strict.is_none() && connector.is_none() && existing.decision.is_none() {
            self.fence_strict_claim(&sid).await?;
        }
        self.advance(&key, false).await.map_err(|e| advance_error(e, &op))
    }
}
