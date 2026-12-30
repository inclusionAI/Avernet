//! Bounded concurrent ownership rounds. Every shard keeps its own owner read,
//! HRW backoff and claim CAS. Discovery is shared only within a round.
use crate::{WorkerRuntime, rank_candidates};
use bcs_dist_model::*;
use bcs_service_api::{
    port::repo::distributed::ownership::*,
    types::dist_runtime::RuntimeError,
};
use futures::stream::{FuturesUnordered, StreamExt};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
};
use tokio::{sync::OnceCell, time::Instant};

struct Candidates {
    instances: Vec<Instance>,
    discovery_time: std::time::Duration,
}

/// What the shards of one round share.
#[derive(Default)]
struct Round {
    candidates: OnceCell<Candidates>,
    /// One lookup per owner instance, also when several shards of the same
    /// owner are read at once: later shards wait for the first lookup.
    liveness: Mutex<BTreeMap<(String, String), Arc<OnceCell<Liveness>>>>,
    /// Set once a shard of this round needed a claim.
    acquiring: AtomicBool,
    failure: Mutex<Option<RuntimeError>>,
}

impl Round {
    fn fail(&self, error: RuntimeError) {
        if let Ok(mut failure) = self.failure.lock() {
            failure.get_or_insert(error);
        }
    }
}

impl WorkerRuntime {
    /// Visits `max_shards_per_tick` shards, at most `ownership_concurrency` at
    /// once. While the round keeps finding shards to claim (cold start, a dead
    /// owner) it continues past that count: at most once over the shard list and
    /// only for one `check_interval` excluding the shared discovery, as when
    /// discovery preceded the scan. Healthy ownership skips discovery entirely.
    pub(crate) async fn scan_ownership(
        &self,
        failure: &mut Option<RuntimeError>,
    ) -> Result<(), RuntimeError> {
        let round = Round::default();
        let total = self.config.shards.len();
        let steady = total.min(self.config.max_shards_per_tick);
        let started = Instant::now();
        let mut visited = BTreeSet::new();
        let mut selected = 0;
        // The cursors advance only for shards whose visit starts. Coordination
        // calls share the provider connection pool; `ownership_concurrency`
        // bounds their overlap independently of log/session scan permits and
        // does not enlarge that pool or the shared recovery budget.
        let mut next_shard = || {
            loop {
                let extend = round.acquiring.load(Ordering::Relaxed)
                    && selected < total
                    && round.candidates.get().is_some_and(|view| {
                        started.elapsed().saturating_sub(view.discovery_time) < self.config.check_interval
                    });
                if selected >= steady && !extend {
                    return None;
                }
                let mut s = self.state.lock().ok()?;
                if !self.ready_locked(&s) {
                    return None;
                }
                selected += 1;
                // Alternate priority hints with the persistent scan so neither
                // handoffs nor ordinary shards can starve the other.
                let priority = if s.priority_turn && !s.priority_shards.is_empty() {
                    s.priority_turn = false;
                    s.priority_shards.pop_front()
                } else {
                    s.priority_turn = true;
                    None
                };
                let shard = priority.unwrap_or_else(|| {
                    let shard = self.config.shards[s.shard_cursor % total];
                    s.shard_cursor = (s.shard_cursor + 1) % total;
                    shard
                });
                if visited.insert(shard) {
                    return Some(shard);
                }
            }
        };
        // Healthy visits can exhaust the steady budget while discovery is
        // pending. Recheck extension after each completion instead of closing
        // the stream at the first pause. Cancellation drops all inline visits.
        let mut visits = FuturesUnordered::new();
        loop {
            while visits.len() < self.config.ownership_concurrency {
                let Some(shard) = next_shard() else { break };
                visits.push(self.own_shard(shard, &round));
            }
            let Some(result) = visits.next().await else { break };
            if let Err(error) = result {
                round.fail(error);
            }
        }
        drop(visits);
        drop(self.state()?);
        if let Some(error) = round.failure.into_inner().map_err(|_| crate::runtime::err("worker_state_poisoned"))? {
            failure.get_or_insert(error);
        }
        Ok(())
    }

    async fn own_shard(&self, shard: ShardId, round: &Round) -> Result<(), RuntimeError> {
        let current = self.bounded(self.owners.current(shard)).await?;
        if !self.ready_locked(&*self.state()?) {
            return Ok(());
        }
        if let Some(record) = &current {
            if record.claim.owner.instance == self.instance {
                self.state()?.shards.insert(shard, record.claim.clone());
                if let Some(h) = &record.handoff {
                    self.bounded(self.owners.clear_handoff(&record.claim, &h.request_id)).await?;
                }
                return Ok(());
            }
            {
                let mut state = self.state()?;
                state.shards.remove(&shard);
                state.retries.retain(|_, retry| retry.claim.shard != shard);
            }
            // Do not rebalance healthy owners; uncertain liveness is not death.
            if self.owner_liveness(&record.claim.owner.instance, round).await? != Liveness::Dead {
                self.state()?.candidates_since.remove(&shard);
                return Ok(());
            }
            if !self.ready_locked(&*self.state()?) {
                return Ok(());
            }
        }
        // Cache even an empty or failed listing so concurrent shards cannot
        // restart pagination. A failed tick still recovers already owned work.
        let view = round.candidates.get_or_init(|| async {
            let started = Instant::now();
            let instances = match self.candidates().await {
                Ok(members) => members.into_iter().map(|m| m.instance).collect(),
                Err(error) => {
                    round.fail(error);
                    Vec::new()
                }
            };
            Candidates { instances, discovery_time: started.elapsed() }
        }).await;
        if view.instances.is_empty() || !self.ready_locked(&*self.state()?) {
            return Ok(());
        }
        let ranked = rank_candidates(shard, &view.instances, self.config.identity);
        let Some(rank) = ranked.iter().position(|i| *i == self.instance) else {
            return Ok(());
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
            return Ok(());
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
                return Ok(());
            }
            state
                .claims
                .entry(shard)
                .or_insert((request.clone(), false, Instant::now()));
        }
        round.acquiring.store(true, Ordering::Relaxed);
        self.issue_claim(request).await
    }

    async fn owner_liveness(&self, owner: &Instance, round: &Round) -> Result<Liveness, RuntimeError> {
        let cell = round
            .liveness
            .lock()
            .map_err(|_| crate::runtime::err("worker_state_poisoned"))?
            .entry((owner.node.clone(), owner.incarnation.clone()))
            .or_default()
            .clone();
        Ok(*cell
            .get_or_init(|| async {
                match self.bounded(self.membership.liveness(owner)).await {
                    Ok(live) => live,
                    Err(error) => {
                        round.fail(error);
                        // Unknown is never death. Memoize the failed lookup
                        // too, avoiding one retry per shard.
                        Liveness::Unknown
                    }
                }
            })
            .await)
    }
}
