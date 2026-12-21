//! Admission is stored in one scoped document keyed by `(scope, input_id)`.
//! Schedule EQ is the unique accept/close linearization point. All durable
//! records are retained; active membership provides durable discovery while the
//! wake stream is only an optional accelerator.
use super::{Clock, state::*, storage::*};
use crate::{capability, codec::encode_wake_entry, coordination::CoordinationStore, layout::KeyLayout};
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{common::StoreError, inbox::*};
use bcs_store_api::{
    StoreCapability, document::DocumentStorePlugin, stream::*, zset::*,
};
use std::{
    num::NonZeroU64,
    sync::{
        Arc,
        atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering},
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
    pub(super) sessions: Option<Arc<CoordinationStore>>,
    pub(super) writer: Option<Arc<WriteGeneration>>,
}
pub(super) struct WriteGeneration {
    pub major: NonZeroU64,
    pub is_current: Box<dyn Fn() -> bool + Send + Sync>,
    pub fenced: AtomicBool,
    pub mutations: tokio::sync::RwLock<()>,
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
            sessions: None,
            writer: None,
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
                scan_budget,
            }),
        })
    }
    /// Reuse committed cursor evidence from the same storage and namespace.
    pub fn with_session_store(mut self, sessions: Arc<CoordinationStore>) -> Result<Self, StoreError> {
        if !sessions.shares_document_backend(&self.inner.layout, self.inner.documents.as_ref()) {
            return Err(invalid("inbox_session_backend"));
        }
        self.sessions = Some(sessions);
        Ok(self)
    }

    /// Binds this runtime to a fixed Inbox major and its local write grant.
    /// The predicate may revoke this writer but must never authorize an older
    /// grant again after a takeover. Read cursors keep their existing format.
    pub fn with_write_generation(
        mut self,
        generation: NonZeroU64,
        is_current: impl Fn() -> bool + Send + Sync + 'static,
    ) -> Self {
        self.writer = Some(Arc::new(WriteGeneration {
            major: generation,
            is_current: Box::new(is_current),
            fenced: AtomicBool::new(false),
            mutations: tokio::sync::RwLock::default(),
        }));
        self
    }

    /// Revokes the scoped writer and waits for admitted Inbox write calls to
    /// leave the provider boundary. Clones and deferred wakes share closure.
    pub async fn close_writer(&self) {
        if let Some(writer) = &self.writer {
            writer.fenced.store(true, Ordering::Release);
            let _settled = writer.mutations.write().await;
        }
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
        let _permit = self.write_permit().await?;
        let action = async {
            self.inner.stream.append(
                &self.inner.layout.wake(shard), AppendId::Auto, &encode_wake_entry(sid),
            ).await?;
            if self.inner.wake_appends.fetch_add(1, Ordering::Relaxed)
                .is_multiple_of(self.inner.config.wake_trim_every)
                && self.check_writer().is_ok()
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
        self.admit_scoped(request, None).await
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
        self.admit_scoped(
            AdmitRequest {
                scope: spec.scope.clone(),
                input: request.input,
                create_session: None,
                create_task: None,
            },
            Some(request.identity),
        )
        .await
    }
    async fn append_stream(&self, request: AppendAgentEvent) -> Result<InboxPos, StoreError> {
        self.append_intermediate(request, false).await
    }
    async fn append_followup_delta(&self, request: AppendAgentEvent) -> Result<InboxPos, StoreError> {
        self.append_intermediate(request, true).await
    }
}

impl StoreInboxProducer {
    async fn admit_scoped(
        &self,
        mut request: AdmitRequest,
        connector: Option<ConnectorEventIdentity>,
    ) -> Result<AdmitOutcome, StoreError> {
        let expires_at_ms = match self.prepare(&mut request, connector.as_ref()).await {
            Ok(deadline) => deadline,
            Err(error) => {
                if matches!(&error, StoreError::Invalid { code } if code == "frozen_spec_conflict" || code == "frozen_task_conflict") {
                    return Ok(AdmitOutcome::ContentConflict);
                }
                if matches!(&error, StoreError::NotApplied { code } if code != "session_not_found")
                    || matches!(&error, StoreError::OutcomeUnknown { .. })
                {
                    return Err(unknown(&request.input.input_id.0));
                }
                return Err(error);
            }
        };
        let key = self
            .inner
            .layout
            .admission(&request.scope, &request.input.input_id)?;
        let op = request.input.input_id.0.clone();
        let digest = request.input.business_digest.clone();
        let existing = match self.admission_record(&key).await.map_err(|_| unknown(&op))? {
            Some((_, existing)) => existing,
            None => {
                if expires_at_ms.0 != 0 && let Some(task) = &request.create_task {
                    let timeout = task.deadline.ok_or_else(|| invalid("task_deadline_missing"))?.0
                        .checked_sub(task.created_at.0).ok_or_else(|| invalid("task_deadline_range"))?;
                    if self.inner.clock.now().0.max(task.created_at.0).saturating_add(timeout) > expires_at_ms.0 {
                        return Err(StoreError::NotApplied { code: "insufficient_session_lifetime".into() });
                    }
                }
                let (_, schedule) = self.schedule(&request.input.sid).await.map_err(|_| unknown(&op))?;
                let admission = self.new_admission(request, expires_at_ms, schedule.generation, connector)?;
                if let Some(written) = self.save_until(&key, None, &admission, &op, expires_at_ms).await? {
                    return self.advance_from(&key, true, Some((written, admission))).await.map_err(|_| unknown(&op));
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
        if existing.request.input.business_digest != digest {
            return Ok(AdmitOutcome::ContentConflict);
        }
        self.advance(&key, false).await.map_err(|_| unknown(&op))
    }
}
