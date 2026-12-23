//! Bot public-group policy core implementation.
//!
//! [`BotPolicyCore`] is a thin, DB-free coordination layer over
//! [`BotPolicyRepoPort`]: it bounds and validates batched reads, unions facts
//! across the requested environment, and delegates the authenticated
//! read/patch operations. It never seeds a policy from a read path — `facts`
//! and `blocking` call only `repo.facts`, so an uninitialized Bot remains
//! uninitialized until an authenticated GET or the maintenance backfill.
//!
//! A store result outside the requested batch, a duplicate id or a corrupt
//! policy row fails the whole read. Partial success is never returned.

use std::collections::HashSet;
use std::sync::Arc;

use async_trait::async_trait;
use bcs_service_api::core::bot_policy::BotPolicyCoreService;
use bcs_service_api::port::repo::bot_policy::BotPolicyRepoPort;
use bcs_service_api::types::bot_policy::{
    blocking_ids, BotPolicyFact, PolicyChange, PolicyWrite, POLICY_BATCH,
};
use bcs_service_api::{ServiceError, ServiceResult};

pub struct BotPolicyCore {
    repo: Arc<dyn BotPolicyRepoPort>,
}

impl BotPolicyCore {
    pub fn new(repo: Arc<dyn BotPolicyRepoPort>) -> Self {
        Self { repo }
    }
}

#[async_trait]
impl BotPolicyCoreService for BotPolicyCore {
    async fn facts(&self, ids: &[String]) -> ServiceResult<Vec<BotPolicyFact>> {
        let mut keys = ids.to_vec();
        keys.sort_unstable();
        keys.dedup();
        let mut out = Vec::with_capacity(keys.len());
        for batch in keys.chunks(POLICY_BATCH) {
            let mut seen = HashSet::new();
            for row in self.repo.facts(batch).await? {
                if batch.binary_search(&row.id).is_err() || !seen.insert(row.id.clone()) {
                    return Err(ServiceError::InternalError(
                        "invalid bot_policy result set".into(),
                    ));
                }
                out.push(row);
            }
        }
        Ok(out)
    }

    async fn blocking(&self, ids: &[String]) -> ServiceResult<Vec<String>> {
        let facts = self.facts(ids).await?;
        Ok(blocking_ids(ids, &facts))
    }

    async fn registration_epoch(&self, id: &str) -> ServiceResult<u64> {
        self.repo.registration_epoch(id).await
    }

    async fn ensure_at(&self, id: &str, epoch: u64) -> ServiceResult<PolicyWrite> {
        self.repo.ensure_at(id, epoch).await
    }

    async fn save_at(&self, change: &PolicyChange, epoch: u64) -> ServiceResult<PolicyWrite> {
        self.repo.save_at(change, epoch).await
    }
}
