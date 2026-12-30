//! Revision-qualified discovery and bounded retirement hints. Schedule CAS is
//! authority; local candidates are disposable and can never authorize removal.
use super::{StoreInboxProducer, state::Schedule, storage::*};
use bcs_dist_model::*;
use bcs_service_api::port::repo::distributed::{budget::ScanClass, common::StoreError};
use bcs_store_api::zset::{ZAddMode, ZSetEntry};
use std::{collections::BTreeSet, time::Duration};

const CANDIDATES: usize = 128;
pub(super) struct Candidate {
    sid: Sid,
    epoch: u64,
    member: String,
    retired: bool,
}
fn member(sid: &Sid, epoch: u64, deadline: TimestampMillis) -> Result<String, StoreError> {
    serde_json::to_string(&(sid, epoch, deadline)).map_err(|_| invalid("active_member"))
}
fn decode(entry: &ZSetEntry) -> Option<(Sid, u64, TimestampMillis)> {
    serde_json::from_str(&entry.member).ok()
}

impl StoreInboxProducer {
    /// One bounded publication episode, entered only for durable scheduling
    /// state. A lost schedule CAS is an ordinary conflict: reread and confirm
    /// the then-current revision under the same budget, which never restarts.
    /// IO failure returns immediately.
    pub(super) async fn ensure_publication(&self, sid: &Sid) -> Result<(), StoreError> {
        let key = self.inner.layout.schedule(sid)?;
        let mut budget = EqBudget::new();
        loop {
            budget.attempt("active_publication").await?;
            let (version, mut schedule) = budget.io("active_publication", self.schedule(sid)).await?;
            if schedule.retire_before > schedule.activation {
                return Err(invalid("active_watermark"));
            }
            self.certify_retired(sid, &schedule)?;
            if schedule.retire_before == schedule.activation {
                // Also reached after a conflict: the writer that won already
                // confirmed coverage of the revision this caller depends on.
                return Ok(());
            }
            let due = schedule.next_check.ok_or_else(|| invalid("unconfirmed_idle_schedule"))?;
            let entry = ZSetEntry {
                member: member(sid, schedule.activation, schedule.expires_at_ms)?, score: due.0 as f64,
            };
            let publish = async {
                let _permit = self.write_permit().await?;
                self.inner.zset.add(&self.inner.layout.active(crate::layout::KeyLayout::shard_of(sid)?),
                    &[entry], ZAddMode::InsertOnly).await
                    .map_err(|e| crate::error::from_write(&e, "active_publication"))?;
                Ok(())
            };
            budget.io("active_publication", publish).await?;
            let previous = schedule.retire_before;
            schedule.retire_before = schedule.activation;
            if budget.io("active_publication", self.save(&key, version, &schedule, "active_publication")).await? {
                self.stage_predecessors(sid, previous, &schedule)?;
                return Ok(());
            }
            // Another writer replaced the schedule. The member just written
            // cannot alter a newer revision's member and stays below a later
            // `retire_before`; nothing is confirmed until a reread or CAS is.
        }
    }

    pub(super) fn discovery_items(&self, shard: ShardId, entries: &[ZSetEntry]) -> Result<Vec<Sid>, StoreError> {
        let mut seen = BTreeSet::new();
        let mut items = Vec::new();
        for entry in entries {
            let Some((sid, epoch, deadline)) = decode(entry) else { continue };
            if crate::layout::KeyLayout::shard_of(&sid).ok() != Some(shard) { continue; }
            let retired = crate::expiry::elapsed(deadline, self.inner.clock.now());
            self.stage_candidate(Candidate { sid: sid.clone(), epoch, member: entry.member.clone(), retired })?;
            if !retired && seen.insert(sid.clone()) { items.push(sid); }
        }
        Ok(items)
    }

    fn stage_candidate(&self, candidate: Candidate) -> Result<(), StoreError> {
        let mut candidates = self.inner.discovery_candidates.lock().map_err(|_| invalid("active_candidates_poisoned"))?;
        if let Some(old) = candidates.iter_mut().find(|old| old.member == candidate.member) {
            old.retired |= candidate.retired;
        } else {
            if candidates.len() == CANDIDATES { candidates.pop_front(); }
            candidates.push_back(candidate);
        }
        Ok(())
    }

    pub(super) fn certify_retired(&self, sid: &Sid, schedule: &Schedule) -> Result<(), StoreError> {
        let mut candidates = self.inner.discovery_candidates.lock().map_err(|_| invalid("active_candidates_poisoned"))?;
        for candidate in candidates.iter_mut() {
            if &candidate.sid == sid && candidate.epoch < schedule.retire_before {
                candidate.retired = true;
            }
        }
        Ok(())
    }

    pub(super) fn stage_predecessors(&self, sid: &Sid, previous: u64, schedule: &Schedule) -> Result<(), StoreError> {
        for epoch in [previous, schedule.activation.saturating_sub(1)] {
            if epoch > 0 && epoch < schedule.retire_before {
                self.stage_candidate(Candidate { sid: sid.clone(), epoch, member: member(sid, epoch, schedule.expires_at_ms)?, retired: true })?;
            }
        }
        self.certify_retired(sid, schedule)
    }

    pub(super) async fn cleanup_discovery(&self, shard: ShardId) -> Result<u32, StoreError> {
        let mut members: Vec<_> = {
            let candidates = self.inner.discovery_candidates.lock().map_err(|_| invalid("active_candidates_poisoned"))?;
            candidates.iter().filter(|c| c.retired && crate::layout::KeyLayout::shard_of(&c.sid).ok() == Some(shard))
                .map(|c| c.member.clone()).collect()
        };
        if members.is_empty() { return Ok(0); }
        let Some(_scan_io) = self.inner.scan_budget.try_io() else { return Ok(0) };
        let limit = std::num::NonZeroU32::new(members.len() as u32).ok_or_else(|| invalid("active_cleanup_batch"))?;
        let Some(granted) = self.inner.scan_budget.claim_log_page(ScanClass::Repair, limit)? else { return Ok(0) };
        members.truncate(granted.get() as usize);
        let _permit = self.write_permit().await?;
        tokio::time::timeout(Duration::from_millis(500),
            self.inner.zset.remove(&self.inner.layout.active(shard), &members)).await
            .map_err(|_| unknown("active_cleanup"))?
            .map_err(|e| crate::error::from_write(&e, "active_cleanup"))?;
        let removed: BTreeSet<_> = members.iter().collect();
        self.inner.discovery_candidates.lock().map_err(|_| invalid("active_candidates_poisoned"))?
            .retain(|c| !removed.contains(&c.member));
        Ok(members.len() as u32)
    }
}
