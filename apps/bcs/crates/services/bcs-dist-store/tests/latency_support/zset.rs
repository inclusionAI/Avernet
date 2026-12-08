use async_trait::async_trait;
use bcs_store_api::{zset::*, *};
use std::{sync::{Arc, atomic::{AtomicU64, AtomicUsize, Ordering}}, time::Duration};

pub struct DelayedZset {
    pub store: Arc<dyn ZSetStorePlugin>,
    pub active_write_ms: AtomicU64,
    pub range_ms: AtomicU64,
    pub range_calls: AtomicUsize,
}
impl StorePlugin for DelayedZset {
    fn pool_observation(&self) -> Option<StorePoolObservation> {
        self.store.pool_observation()
    }
    fn supports(&self, capability: StoreCapability) -> bool {
        self.store.supports(capability)
    }
}
#[async_trait]
impl ZSetStorePlugin for DelayedZset {
    async fn add(&self, key: &str, entries: &[ZSetEntry], mode: ZAddMode) -> StoreResult<u64> {
        if key.ends_with(":active") {
            tokio::time::sleep(Duration::from_millis(self.active_write_ms.load(Ordering::Relaxed))).await;
        }
        self.store.add(key, entries, mode).await
    }
    async fn remove(&self, key: &str, members: &[String]) -> StoreResult<u64> {
        self.store.remove(key, members).await
    }
    async fn range(&self, key: &str, range: &ZSetRange) -> StoreResult<Vec<ZSetEntry>> {
        self.range_calls.fetch_add(1, Ordering::Relaxed);
        tokio::time::sleep(Duration::from_millis(self.range_ms.load(Ordering::Relaxed))).await;
        self.store.range(key, range).await
    }
    async fn snapshot(&self, key: &str, range: &ZSetRange) -> StoreResult<ZSetSnapshot> {
        self.store.snapshot(key, range).await
    }
    async fn update_if_version(
        &self, key: &str, expected: Option<Version>, mutations: &[ZSetMutation],
    ) -> StoreResult<WriteOutcome> {
        self.store.update_if_version(key, expected, mutations).await
    }
}
