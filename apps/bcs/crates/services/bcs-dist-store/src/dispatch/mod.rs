//! Durable DispatchBoard over public document, index and stream plugins.
mod control;
mod indexed;
mod journal;
mod scan;
mod scan_scheduler;
mod storage;
use crate::{
    codec::{decode_json, encode_json},
    coordination::CoordinationStore,
    evidence::{EffectVerifier, completion_identity},
    layout::KeyLayout,
};
use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{
    common::*, dispatch::*, ownership::*, session::EffectKind,
};
use bcs_store_api::{
    StoreCapability, Version, Versioned, WriteOutcome, document::DocumentStorePlugin,
    json::JsonStorePlugin, stream::*, zset::*,
};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use std::{
    collections::BTreeMap,
    num::NonZeroU32,
    sync::Arc,
    time::{Duration, Instant},
};

/// Worker journals use exact document CAS; shared dispatch records use persistent object merge.
pub trait DispatchDocuments: DocumentStorePlugin + JsonStorePlugin {}
impl<T: DocumentStorePlugin + JsonStorePlugin> DispatchDocuments for T {}

#[derive(Clone)]
pub struct DispatchStores {
    pub scan_budget: Arc<dyn bcs_service_api::port::repo::distributed::budget::ScanBudgetPort>,
    pub documents: Arc<dyn DispatchDocuments>,
    pub streams: Arc<dyn StreamStorePlugin>,
    pub index: Arc<dyn ZSetStorePlugin>,
    pub membership: Arc<dyn MembershipPort>,
}
#[derive(Debug, Clone)]
pub struct DispatchConfig {
    /// Select at namespace creation. Every Worker and Supervisor must agree.
    pub journal_free: bool,
    pub command_streams: crate::command::CommandStreams,
    pub max_dispatches: usize,
    pub max_receipts: usize,
    pub receipt_bytes: usize,
    pub max_pending: usize,
    pub pending_bytes: usize,
    pub pool_size: usize,
    pub local_io: usize,
    pub io_timeout: Duration,
}
impl Default for DispatchConfig {
    fn default() -> Self {
        Self {
            journal_free: false,
            command_streams: crate::command::CommandStreams::new(NonZeroU32::MIN),
            max_dispatches: 1024,
            max_receipts: 256,
            receipt_bytes: 512 * 1024,
            max_pending: 64,
            pending_bytes: 512 * 1024,
            pool_size: 32,
            local_io: 8,
            io_timeout: Duration::from_millis(500),
        }
    }
}
#[derive(Clone)]
pub struct StoreDispatch {
    stores: DispatchStores,
    layout: KeyLayout,
    verifier: EffectVerifier,
    sessions: Option<Arc<CoordinationStore>>,
    last_create: Arc<std::sync::Mutex<Option<ConfirmedCreate>>>,
    config: DispatchConfig,
    io_slots: Arc<tokio::sync::Semaphore>,
    scans: scan_scheduler::ScanHandle,
    command_trims: Arc<crate::command::TrimCadence>,
    indexed_sweeps: Arc<indexed::SweepCadence>,
}
impl StoreDispatch {
    pub fn new(
        stores: DispatchStores,
        layout: KeyLayout,
        config: DispatchConfig,
    ) -> Result<Self, StoreError> {
        if config.max_dispatches == 0
            || config.max_dispatches > 1024
            || config.max_receipts < 16
            || config.max_receipts > 256
            || config.receipt_bytes < 128 * 1024
            || config.receipt_bytes > 512 * 1024
            || config.max_pending < 8
            || config.max_pending > 64
            || config.pending_bytes < 128 * 1024
            || config.pending_bytes > 512 * 1024
            || config.local_io == 0
            || config.local_io > 8
            || config.local_io > config.pool_size / 4
            || config.io_timeout.is_zero()
            || config.io_timeout > Duration::from_millis(500)
        {
            return Err(invalid("dispatch_config"));
        }
        crate::budget::validate_profile(&stores.scan_budget.profile(), config.pool_size)?;
        if !stores.documents.supports(StoreCapability::DocumentCas)
            || !stores.documents.supports(StoreCapability::PersistentJsonMerge)
            || !stores.index.supports(StoreCapability::ZSet)
            || !stores.streams.supports(StoreCapability::Stream)
        {
            return Err(unavailable("dispatch_capabilities"));
        }
        Ok(Self {
            verifier: EffectVerifier::new(stores.documents.clone(), layout.clone()),
            sessions: None,
            last_create: Arc::default(),
            stores,
            layout,
            io_slots: Arc::new(tokio::sync::Semaphore::new(config.local_io)),
            scans: scan_scheduler::ScanHandle::new(),
            command_trims: Arc::default(),
            indexed_sweeps: Arc::default(),
            config,
        })
    }

    /// Share confirmed outbox evidence with the colocated Worker. A cache miss
    /// still verifies the durable checkpoint through the normal provider path.
    pub fn with_session_store(mut self, sessions: Arc<CoordinationStore>) -> Result<Self, StoreError> {
        if !sessions.shares_document_backend(&self.layout, self.stores.documents.as_ref()) {
            return Err(invalid("dispatch_session_backend"));
        }
        self.sessions = Some(sessions);
        Ok(self)
    }
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
struct Intent {
    identity: String,
    effect: EffectId,
    kind: EffectKind,
}
impl Intent {
    fn did(&self) -> Result<&Did, StoreError> {
        match &self.kind {
            EffectKind::CreateDispatch { spec } => Ok(&spec.did),
            EffectKind::RequestCancel { did, .. } | EffectKind::PushInput { did, .. } => Ok(did),
            _ => Err(invalid("dispatch_effect_kind")),
        }
    }
    fn critical(&self) -> bool {
        matches!(self.kind, EffectKind::RequestCancel { .. })
    }
}
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
enum ReceiptResult {
    Applied,
    Conflict,
    Superseded {
        outcome: FinalDispatchOutcome,
        evidence: String,
    },
}
#[derive(Debug, Clone, Serialize, Deserialize)]
struct Receipt {
    intent: Intent,
    result: ReceiptResult,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
struct Directory {
    did: Did,
    receipts: usize,
    bytes: usize,
}
// One immutable notification route and at most one clean directory snapshot
// per provider. Only an exact-version replacement can consume the snapshot.
struct ConfirmedCreate {
    did: Did,
    pool: PoolId,
    shard: ShardId,
    journal: Option<Versioned<Journal>>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
struct Journal {
    schema_version: u32,
    directory: Vec<Directory>,
    pending: Vec<Intent>,
}
impl Default for Journal {
    fn default() -> Self {
        Self {
            schema_version: 1,
            directory: vec![],
            pending: vec![],
        }
    }
}
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct ConnectorEvidence {
    finish_evidence: Option<String>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
struct Document {
    #[serde(flatten)]
    view: DispatchView,
    receipts: Vec<Receipt>,
    due: Option<TimestampMillis>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    connector: Option<ConnectorEvidence>,
}
impl Document {
    fn discard_confirmed(&mut self) {
        if let Some(last) = self.view.execution.confirmed_input_through {
            self.view.control.pending_input.retain(|p| p.seq > last);
        }
    }
    fn receipt(&self, intent: &Intent) -> Option<ReceiptResult> {
        self.receipts
            .iter()
            .find(|r| r.intent.effect == intent.effect)
            .map(|r| {
                if r.intent == *intent {
                    r.result.clone()
                } else {
                    ReceiptResult::Conflict
                }
            })
    }
    fn ended(&self) -> bool {
        self.view.execution.phase == DispatchPhase::Ended
    }
    fn final_outcome(&self) -> Option<FinalDispatchOutcome> {
        match self.view.execution.outcome {
            Some(DispatchOutcome::Completed) => Some(FinalDispatchOutcome::Completed),
            Some(DispatchOutcome::Failed) => Some(FinalDispatchOutcome::Failed),
            Some(DispatchOutcome::Canceled) => Some(FinalDispatchOutcome::Canceled),
            _ => None,
        }
    }
}
fn invalid(code: &str) -> StoreError {
    StoreError::Invalid { code: code.into() }
}
fn unavailable(code: &str) -> StoreError {
    StoreError::NotApplied { code: code.into() }
}
fn unknown(operation: &str) -> StoreError {
    StoreError::OutcomeUnknown {
        operation_id: operation.into(),
    }
}
fn after_write(error: StoreError, operation: &str) -> StoreError {
    match error {
        StoreError::NotApplied { .. } => unknown(operation),
        other => other,
    }
}
fn bytes<T: Serialize>(value: &T) -> Result<usize, StoreError> {
    serde_json::to_vec(value)
        .map(|v| v.len())
        .map_err(|_| invalid("dispatch_encoding"))
}
fn format(version: u32) -> Result<(), StoreError> {
    if version == 1 {
        Ok(())
    } else {
        Err(StoreError::UnsupportedFormat { format: version })
    }
}
struct Budget {
    start: Instant,
    attempts: u8,
}
impl Budget {
    fn new() -> Self {
        Self {
            start: Instant::now(),
            attempts: 0,
        }
    }
    async fn next(&mut self, id: &str) -> Result<(), StoreError> {
        if self.attempts >= 8 {
            return Err(unknown(id));
        }
        if self.attempts > 0 {
            tokio::time::sleep(
                Duration::from_millis((5u64 << (self.attempts - 1)).min(200)).min(self.remaining()),
            )
            .await;
        }
        if self.remaining().is_zero() {
            return Err(unknown(id));
        }
        self.attempts += 1;
        Ok(())
    }
    fn remaining(&self) -> Duration {
        Duration::from_millis(500).saturating_sub(self.start.elapsed())
    }
    async fn io<T>(
        &self,
        id: &str,
        f: impl Future<Output = Result<T, StoreError>>,
    ) -> Result<T, StoreError> {
        tokio::time::timeout(self.remaining(), f)
            .await
            .map_err(|_| unknown(id))?
            .map_err(|e| after_write(e, id))
    }
}
