use async_trait::async_trait;
use std::{sync::Arc, time::Duration};

pub struct SlowDocuments {
    pub inner: Arc<bcs_test_support::store_model::Model>,
    pub delay: Duration,
}
impl bcs_store_api::StorePlugin for SlowDocuments {
    fn pool_observation(&self) -> Option<bcs_store_api::StorePoolObservation> {
        self.inner.pool_observation()
    }
    fn supports(&self, c: bcs_store_api::StoreCapability) -> bool {
        self.inner.supports(c)
    }
}
#[async_trait]
impl bcs_store_api::document::DocumentStorePlugin for SlowDocuments {
    async fn read_document(
        &self,
        key: &str,
    ) -> bcs_store_api::StoreResult<Option<bcs_store_api::Versioned<serde_json::Value>>> {
        tokio::time::sleep(self.delay).await;
        self.inner.read_document(key).await
    }
    async fn create_document(
        &self,
        key: &str,
        value: &serde_json::Value,
    ) -> bcs_store_api::StoreResult<bcs_store_api::WriteOutcome> {
        tokio::time::sleep(self.delay).await;
        self.inner.create_document(key, value).await
    }
    async fn replace_document(
        &self,
        key: &str,
        version: bcs_store_api::Version,
        value: &serde_json::Value,
    ) -> bcs_store_api::StoreResult<bcs_store_api::WriteOutcome> {
        tokio::time::sleep(self.delay).await;
        self.inner.replace_document(key, version, value).await
    }
}

#[async_trait]
impl bcs_store_api::json::JsonStorePlugin for SlowDocuments {
    async fn get_json(
        &self,
        key: &str,
    ) -> bcs_store_api::StoreResult<Option<bcs_store_api::Versioned<serde_json::Value>>> {
        tokio::time::sleep(self.delay).await;
        self.inner.get_json(key).await
    }
    async fn get_paths(
        &self,
        key: &str,
        p: &[String],
    ) -> bcs_store_api::StoreResult<Option<bcs_store_api::json::JsonProjection>> {
        self.inner.get_paths(key, p).await
    }
    async fn mutate_json(
        &self,
        key: &str,
        c: bcs_store_api::WriteCondition,
        m: bcs_store_api::json::JsonMutation,
        e: bcs_store_api::Expiry,
    ) -> bcs_store_api::StoreResult<bcs_store_api::WriteOutcome> {
        self.inner.mutate_json(key, c, m, e).await
    }
}
