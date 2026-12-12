use async_trait::async_trait;
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{budget::ScanBudgetProfile, common::*, dispatch::*};
use std::sync::{Arc, atomic::{AtomicUsize, Ordering}};

/// All persistence is native; only notification uses the delayed document store.
pub struct DelayedNotification {
    pub inner: Arc<bcs_dist_store::dispatch::StoreDispatch>,
    pub hints: Arc<bcs_dist_store::dispatch::StoreDispatch>,
    pub creates: AtomicUsize,
    pub creation_delay: std::time::Duration,
}
#[async_trait]
impl DispatchControlPort for DelayedNotification {
    fn scan_budget_profile(&self) -> Option<ScanBudgetProfile> {
        self.inner.scan_budget_profile()
    }
    async fn create(&self, r: CreateCommittedDispatch) -> Result<IdempotentWrite, StoreError> {
        self.creates.fetch_add(1, Ordering::SeqCst);
        tokio::time::sleep(self.creation_delay).await;
        self.inner.create(r).await
    }
    async fn request_cancel(&self, r: CommittedCancelIntent) -> Result<ControlOutcome, StoreError> {
        self.inner.request_cancel(r).await
    }
    async fn push_input(&self, r: CommittedDispatchInput) -> Result<ControlOutcome, StoreError> {
        self.inner.push_input(r).await
    }
    async fn notify(&self, p: &PoolId, d: &Did) -> Result<(), StoreError> {
        self.hints.notify(p, d).await
    }
    async fn get(&self, d: &Did) -> Result<Option<DispatchRecord>, StoreError> {
        self.inner.get(d).await
    }
    async fn scan_due(&self, s: ShardId, n: TimestampMillis, p: PageRequest) -> Result<Page<Did>, StoreError> {
        self.inner.scan_due(s, n, p).await
    }
    async fn reschedule(&self, d: &Did, r: Revision, n: TimestampMillis) -> Result<RecheckOutcome, StoreError> {
        self.inner.reschedule(d, r, n).await
    }
}
