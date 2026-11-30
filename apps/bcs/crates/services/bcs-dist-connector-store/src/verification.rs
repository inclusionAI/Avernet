//! Partition-local due hints. The dispatch CAS, not the index, grants one
//! observe-only epoch and schedules its next visit. Uncertainty never ends it.
use super::*;
use bcs_dist_store::error::{from_read, from_write};
use bcs_service_api::port::repo::distributed::dispatch::HeldDispatchPort;
use bcs_store_api::zset::{ZAddMode, ZSetEntry, ZSetRange};
use std::ops::Bound;

pub(crate) struct PartitionFence {
    owners: Arc<dyn ShardLeasePort>,
    claim: ShardClaim,
}
impl PartitionFence {
    pub(crate) async fn current(&self) -> Result<bool, StoreError> {
        Ok(self
            .owners
            .current(self.claim.shard)
            .await?
            .is_some_and(|r| r.claim == self.claim))
    }
}
pub(crate) async fn index(
    shared: &Shared,
    pool: &PoolId,
    did: &Did,
    due: TimestampMillis,
) -> Result<(), StoreError> {
    let key = shared
        .layout
        .partition_verification(pool, shared.config.streams.partition_of(did))?;
    shared
        .zset
        .add(
            &key,
            &[ZSetEntry {
                member: did.0.clone(),
                score: due.0 as f64,
            }],
            ZAddMode::Upsert,
        )
        .await
        .map(|_| ())
        .map_err(|e| from_write(&e, &key))
}
impl StoreDispatchQueue {
    pub(super) async fn due_verifier_page(
        &self,
        pool: &PoolId,
        partition: u32,
        limit: NonZeroU32,
    ) -> Result<Vec<Did>, StoreError> {
        if partition >= self.command_partitions() {
            return Err(StoreError::Invalid {
                code: "partition_out_of_range".into(),
            });
        }
        let key = self.shared.layout.partition_verification(pool, partition)?;
        let page = self
            .shared
            .zset
            .range(
                &key,
                &ZSetRange {
                    min: Bound::Unbounded,
                    max: Bound::Included(self.shared.clock.now().0 as f64),
                    after: None,
                    limit: limit.min(NonZeroU32::new(64).unwrap_or(NonZeroU32::MIN)),
                },
            )
            .await
            .map_err(|e| from_read(&e))?;
        Ok(page.into_iter().map(|e| Did(e.member)).collect())
    }
    pub(super) async fn take_verifier(
        &self,
        pool: &PoolId,
        did: &Did,
        proof: &ShardClaim,
        max: Duration,
    ) -> Result<Option<Box<dyn HeldDispatchPort>>, StoreError> {
        if !self.owns_partition(did, proof).await? {
            return Ok(None);
        }
        let key = self
            .shared
            .layout
            .partition_verification(pool, proof.shard.0)?;
        let stale = || async {
            self.shared
                .zset
                .remove(&key, std::slice::from_ref(&did.0))
                .await
                .map_err(|e| from_write(&e, &key))?;
            Ok(None)
        };
        let Some(doc) = self.shared.read(did).await? else {
            return stale().await;
        };
        let v = &doc.view;
        if v.spec.pool != *pool || v.execution.phase == DispatchPhase::Ended {
            return stale().await;
        }
        let Some(handoff) = &v.execution.verification else {
            return stale().await;
        };
        if v.spec.node_history.is_none() || v.spec.attempt != handoff.attempt {
            return Err(StoreError::Invalid {
                code: "verification_dispatch_binding".into(),
            });
        }
        let now = self.shared.clock.now();
        if handoff.next_due > now {
            index(&self.shared, pool, did, handoff.next_due).await?;
            return Ok(None);
        }
        let max = u64::try_from(max.as_millis()).unwrap_or(u64::MAX).max(1);
        let delay = handoff.backoff_ms.clamp(1, max);
        // Keep epochs above normal report epochs, including across ownership moves.
        let epoch = handoff
            .claim
            .as_ref()
            .map(|c| c.epoch.0)
            .or_else(|| v.execution.holder.as_ref().map(|h| h.epoch.0))
            .unwrap_or(0)
            .checked_add(1)
            .ok_or_else(|| StoreError::Invalid {
                code: "verification_epoch_overflow".into(),
            })?;
        let claim = VerificationClaim {
            instance: proof.owner.instance.clone(),
            epoch: HolderEpoch(epoch),
        };
        let due = TimestampMillis(
            now.0
                .saturating_add(i64::try_from(delay).unwrap_or(i64::MAX)),
        );
        let mut next = v.execution.clone();
        next.verification = Some(VerificationHandoff {
            claim: Some(claim.clone()),
            next_due: due,
            backoff_ms: delay.saturating_mul(2).min(max),
            ..handoff.clone()
        });
        if !doc.connector.completed_without_product && now >= v.spec.deadline && next.quarantined.is_none() {
            next.quarantined = Some(QuarantineRecord {
                at: now,
                reason: "stop_verification_deadline".into(),
            });
        }
        let version = version::next(doc.version)?;
        if !matches!(
            self.shared
                .write(did, version, &doc, &next, &doc.connector)
                .await?,
            Wrote::Applied(_)
        ) {
            return Ok(None);
        }
        // A failure here leaves a durable due time and an already-indexed hint.
        index(&self.shared, pool, did, due).await?;
        // A handed-off obligation does not occupy a normal held-index slot.
        let _ = held_index::remove(&self.shared, pool, did).await;
        let mut view = doc.view;
        view.execution = next;
        let h = StoreHeldDispatch::new(
            self.shared.clone(),
            Holder {
                instance: claim.instance.clone(),
                epoch: claim.epoch,
            },
            view,
            version,
        )
        .for_verification(
            claim,
            PartitionFence {
                owners: self.partitions.clone(),
                claim: proof.clone(),
            },
        );
        Ok(Some(Box::new(h)))
    }
}
