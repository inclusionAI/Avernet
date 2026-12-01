//! Bounded read-only ownership windows; mutations retain their serial CAS path.
use crate::{WorkerRuntime, rank_candidates};
use bcs_dist_model::*;
use bcs_service_api::{
    port::repo::distributed::ownership::*,
    types::dist_runtime::RuntimeError,
};
use std::collections::{BTreeMap, BTreeSet};
use tokio::time::Instant;

impl WorkerRuntime {
    pub(crate) async fn scan_ownership(
        &self,
        failure: &mut Option<RuntimeError>,
    ) -> Result<(), RuntimeError> {
        let candidates = self.candidates().await?;
        let count = self.config.shards.len().min(self.config.max_shards_per_tick);
        let mut liveness = BTreeMap::new();
        let mut visited = BTreeSet::new();
        let mut selected = 0;
        while selected < count {
            // Coordination reads already share the provider connection pool.
            // Bound their overlap independently of log/session scan permits;
            // this does not enlarge that pool or the shared recovery budget.
            let mut window = Vec::with_capacity(2);
            while window.len() < 2 && selected < count {
                if !self.ready_locked(&*self.state()?) {
                    break;
                }
                selected += 1;
                let shard = {
                    let mut s = self.state()?;
                    // Alternate priority hints with the persistent scan so neither
                    // handoffs nor ordinary shards can starve the other.
                    let priority = if s.priority_turn && !s.priority_shards.is_empty() {
                        s.priority_turn = false;
                        s.priority_shards.pop_front()
                    } else {
                        s.priority_turn = true;
                        None
                    };
                    priority.unwrap_or_else(|| {
                        let shard = self.config.shards[s.shard_cursor % self.config.shards.len()];
                        s.shard_cursor = (s.shard_cursor + 1) % self.config.shards.len();
                        shard
                    })
                };
                if visited.insert(shard) {
                    window.push(shard);
                }
            }
            if window.is_empty() {
                break;
            }
            // Inline futures are dropped on cancellation. Only this two-shard
            // window advances before the reads finish; no detached work remains.
            let records = futures::future::join_all(window.iter().map(|&shard| {
                self.bounded(self.owners.current(shard))
            })).await;
            for (shard, result) in window.into_iter().zip(records) {
                if !self.ready_locked(&*self.state()?) {
                    break;
                }
                let current = match result {
                    Ok(current) => current,
                    Err(error) => {
                        failure.get_or_insert(error);
                        continue;
                    }
                };
                if let Some(record) = &current {
                    if record.claim.owner.instance == self.instance {
                        self.state()?.shards.insert(shard, record.claim.clone());
                        if let Some(h) = &record.handoff
                            && let Err(error) = self
                                .bounded(self.owners.clear_handoff(&record.claim, &h.request_id))
                                .await
                        {
                            // Both cursors already advanced: a failure here must
                            // not discard the sibling's ownership observation.
                            failure.get_or_insert(error);
                        }
                        continue;
                    }
                    {
                        let mut state = self.state()?;
                        state.shards.remove(&shard);
                        state.retries.retain(|_, (claim, _)| claim.shard != shard);
                        state.publication_retries.retain(|_, (claim, _)| claim.shard != shard);
                    }
                    // Do not rebalance healthy owners; uncertain liveness is not death.
                    let identity = (
                        &record.claim.owner.instance.node,
                        &record.claim.owner.instance.incarnation,
                    );
                    let key = (identity.0.clone(), identity.1.clone());
                    let live = if let Some(live) = liveness.get(&key) {
                        *live
                    } else {
                        let live = match self
                            .bounded(self.membership.liveness(&record.claim.owner.instance))
                            .await
                        {
                            Ok(live) => live,
                            Err(error) => {
                                failure.get_or_insert(error);
                                // Unknown is never death. Memoize the failed
                                // lookup too, avoiding one retry per shard.
                                Liveness::Unknown
                            }
                        };
                        liveness.insert(key, live);
                        live
                    };
                    if live != Liveness::Dead {
                        self.state()?.candidates_since.remove(&shard);
                        continue;
                    }
                }
                let instances = candidates
                    .iter()
                    .map(|m| m.instance.clone())
                    .collect::<Vec<_>>();
                let ranked = rank_candidates(shard, &instances, self.config.identity);
                let Some(rank) = ranked.iter().position(|i| *i == self.instance) else {
                    continue;
                };
                let since = *self
                    .state()?
                    .candidates_since
                    .entry(shard)
                    .or_insert_with(Instant::now);
                if since.elapsed()
                    < self
                        .config
                        .candidate_backoff
                        .saturating_mul(u32::try_from(rank).unwrap_or(u32::MAX))
                {
                    continue;
                }
                let request = ClaimShard {
                    shard,
                    me: self.instance.clone(),
                    expected_epoch: current.map(|r| r.claim.owner.epoch),
                    request_id: RequestId(format!("claim:{}:{}", self.instance.incarnation, shard.0)),
                };
                {
                    let mut state = self.state()?;
                    if !self.ready_locked(&state) {
                        break;
                    }
                    state
                        .claims
                        .entry(shard)
                        .or_insert((request.clone(), false, Instant::now()));
                }
                if let Err(error) = self.issue_claim(request).await {
                    failure.get_or_insert(error);
                }
            }
        }
        Ok(())
    }
}
